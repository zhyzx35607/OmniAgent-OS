#!/usr/bin/env python3
"""在服务冷启动后从成功运行载入输入、修改并创建新运行。"""

from __future__ import annotations

import json
import os
import re
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "workflow_forms" / "file-summary.json"


def _form_fields() -> list[dict[str, object]]:
    return [
        {
            "variable": "document",
            "label": "待整理内容",
            "kind": "textarea",
            "default": "",
            "required": True,
        },
        {
            "variable": "style",
            "label": "摘要风格",
            "kind": "text",
            "default": "简洁摘要",
            "required": True,
        },
        {
            "variable": "count",
            "label": "要点数量",
            "kind": "number",
            "default": "3",
            "required": True,
        },
        {
            "variable": "title",
            "label": "成果标题",
            "kind": "text",
            "default": "文件摘要",
            "required": True,
        },
    ]


def _request_json(
    url: str, *, method: str = "GET", payload: object | None = None
) -> dict[str, Any]:
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {method} {url}：{error.reason}") from error
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{method} {url} 返回了无效 JSON") from error
    if not isinstance(result, dict):
        raise RuntimeError(f"{method} {url} 未返回 JSON 对象")
    return result


def _start_server(
    data_dir: Path, environment: dict[str, str]
) -> tuple[subprocess.Popen[str], str]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "omniagent.cli",
            "folder-tasks",
            "web",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--data-dir",
            str(data_dir),
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    output: list[str] = []
    deadline = time.monotonic() + 20
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            events = selector.select(timeout=min(0.5, deadline - time.monotonic()))
            if not events:
                continue
            line = process.stdout.readline()
            if not line:
                break
            output.append(line)
            match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
            if match:
                return process, f"http://127.0.0.1:{match.group(1)}"
    finally:
        selector.close()
    _stop_server(process)
    raise RuntimeError("本地工作区未能启动：" + "".join(output))


def _stop_server(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _run_id_from_link(href: str | None) -> str:
    assert href, "运行详情链接缺失"
    run_ids = parse_qs(urlsplit(href).query).get("run_id", [])
    assert run_ids, href
    return run_ids[0]


def _redacted_inputs(inputs: dict[str, str]) -> dict[str, str]:
    return {name: "[已脱敏]" for name in inputs}


def _blur_active_element(page: Any) -> None:
    page.evaluate(
        """() => {
          const active = document.activeElement;
          if (active && typeof active.blur === "function") active.blur();
        }"""
    )


def _capture_response(
    response: Any,
    server_errors: list[str],
    form_run_requests: list[dict[str, Any]],
) -> None:
    if response.status >= 500:
        server_errors.append(f"HTTP {response.status} {response.url}")
    request = response.request
    if request.method != "POST" or urlsplit(response.url).path != (
        "/api/workflow-forms/file-summary/runs"
    ):
        return
    body = json.loads(request.post_data or "{}")
    values = body.get("values", {})
    result = response.json()
    form_run_requests.append(
        {
            "field_names": sorted(values),
            "value_presence": {
                name: value is not None and bool(str(value).strip())
                for name, value in values.items()
            },
            "approved": body.get("approved", False),
            "source_run_id": body.get("source_run_id"),
            "http_status": response.status,
            "returned_run_id": result.get("run_id"),
        }
    )


def _clean_provider_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
    ):
        environment.pop(key, None)
    return environment


def main() -> int:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "真实浏览器冒烟需要预先准备 Playwright 与 Chromium；"
            "脚本不会自动安装或下载浏览器。已有 Chromium 可通过 "
            "PLAYWRIGHT_CHROMIUM_EXECUTABLE 指定路径。"
        ) from error

    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser().resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="reuse-run-inputs-", dir=temporary_root))
    data_dir = workspace / "workspace"
    environment = _clean_provider_environment()
    environment["TMPDIR"] = str(temporary_root)
    print(f"持久工作区：{workspace}", flush=True)

    subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.cli",
            "recipe",
            "import",
            str(WORKFLOW),
            "--store",
            str(data_dir / "task-recipes"),
        ],
        cwd=ROOT,
        env=environment,
        check=True,
        stdout=subprocess.DEVNULL,
    )

    server = None
    try:
        server, base = _start_server(data_dir, environment)
        _request_json(
            base + "/api/workflow-forms/file-summary",
            method="PUT",
            payload={"fields": _form_fields()},
        )

        original_inputs = {
            "document": "项目周报：首轮测试已完成，下周开始第二阶段。",
            "style": "简洁摘要",
            "count": "3",
            "title": "项目周报",
        }
        updated_inputs = {**original_inputs, "count": "5"}

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
            )
            try:
                page = browser.new_page()
                page_errors: list[str] = []
                console_errors: list[str] = []
                server_errors: list[str] = []
                form_run_requests: list[dict[str, Any]] = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on(
                    "console",
                    lambda message: console_errors.append(message.text)
                    if message.type == "error"
                    else None,
                )
                page.on(
                    "response",
                    lambda response: _capture_response(
                        response, server_errors, form_run_requests
                    ),
                )
                page.set_default_timeout(10000)
                page.add_init_script(
                    """(() => {
                      HTMLFormElement.prototype.reportValidity = () => true;
                      HTMLInputElement.prototype.reportValidity = () => true;
                      HTMLTextAreaElement.prototype.reportValidity = () => true;
                      HTMLSelectElement.prototype.reportValidity = () => true;
                    })();"""
                )

                page.goto(base + "/workflow-forms/file-summary")
                page.locator("#submit-form").click()
                expect(page.locator("#form-message")).to_have_text(
                    "请检查“待整理内容”字段。"
                )
                assert not form_run_requests, "缺失必填项仍发送了运行请求"
                for name, value in original_inputs.items():
                    page.locator(f'[name="{name}"]').fill(value)
                page.locator("#submit-form").click()
                page.locator("#approve-form-run").wait_for(state="visible")
                page.locator("#approve-form-run").click()
                page.locator("#run-link").wait_for(state="visible")
                original_id = _run_id_from_link(
                    page.locator("#run-link").get_attribute("href")
                )

                original = _request_json(base + f"/api/runs/{original_id}")
                assert original["status"] == "completed", original
                assert original["inputs"] == original_inputs, original["inputs"]
                assert original["workflow_id"] == "file-summary", original

                _stop_server(server)
                server = None
                server, base = _start_server(data_dir, environment)

                page.goto(f"{base}/folder-tasks?run_id={original_id}")
                page.reload()
                expect(page.locator("#open-run-id")).to_have_value(original_id)
                expect(page.locator("#run-state span:last-child")).to_have_text("已完成")
                original_screenshot = workspace / "01-original-run-after-cold-start.png"
                _blur_active_element(page)
                page.screenshot(path=str(original_screenshot), full_page=True)

                page.get_by_role("link", name="使用原参数重跑").click()
                page.wait_for_url(
                    f"**/workflow-forms/file-summary?source_run_id={original_id}"
                )
                expect(page.locator("#source-run-link")).to_be_visible()
                expect(page.locator("#form-message")).to_contain_text(
                    "已载入原运行的输入"
                )
                for name, value in original_inputs.items():
                    assert page.locator(f'[name="{name}"]').input_value() == value, name
                loaded_form_screenshot = workspace / "02-reused-input-form.png"
                _blur_active_element(page)
                page.screenshot(path=str(loaded_form_screenshot), full_page=True)

                page.locator('[name="count"]').fill(updated_inputs["count"])
                page.locator("#submit-form").click()
                page.locator("#approve-form-run").wait_for(state="visible")
                page.locator("#approve-form-run").click()
                page.locator("#run-link").wait_for(state="visible")
                updated_id = _run_id_from_link(
                    page.locator("#run-link").get_attribute("href")
                )
                assert updated_id != original_id, "复用输入覆盖了原运行编号"
                expect(page.locator("#source-run-result-link")).to_be_visible()
                assert len(form_run_requests) == 4, form_run_requests
                assert [item["approved"] for item in form_run_requests] == [
                    False,
                    True,
                    False,
                    True,
                ], form_run_requests
                assert [item["http_status"] for item in form_run_requests] == [
                    202,
                    201,
                    202,
                    201,
                ], form_run_requests
                for item in form_run_requests:
                    assert item["field_names"] == sorted(original_inputs), item
                    assert all(item["value_presence"].values()), item
                assert form_run_requests[0]["returned_run_id"] is None
                assert form_run_requests[1]["returned_run_id"] == original_id
                assert form_run_requests[2]["source_run_id"] == original_id
                assert form_run_requests[3]["source_run_id"] == original_id
                assert form_run_requests[2]["returned_run_id"] is None
                assert form_run_requests[3]["returned_run_id"] == updated_id

                original = _request_json(base + f"/api/runs/{original_id}")
                updated = _request_json(base + f"/api/runs/{updated_id}")
                assert original["status"] == "completed", original
                assert original["inputs"] == original_inputs, original["inputs"]
                assert original["workflow_id"] == "file-summary", original
                assert updated["status"] == "completed", updated
                assert updated["workflow_id"] == original["workflow_id"], updated
                assert updated["inputs"] == updated_inputs, updated["inputs"]
                assert updated["source_run_id"] == original_id, updated
                assert updated_id in original["replay_run_ids"], original

                listed = _request_json(base + "/api/runs")["runs"]
                listed_by_id = {run["run_id"]: run for run in listed}
                assert listed_by_id[original_id]["inputs"] == original_inputs
                assert listed_by_id[updated_id]["inputs"] == updated_inputs

                recipe = _request_json(base + "/api/task-recipes/file-summary")
                history_by_id = {item["run_id"]: item for item in recipe["history"]}
                assert history_by_id[original_id]["status"] == "completed"
                assert history_by_id[original_id]["inputs"] == original_inputs
                assert history_by_id[updated_id]["status"] == "completed"
                assert history_by_id[updated_id]["inputs"] == updated_inputs
                assert history_by_id[updated_id]["source_run_id"] == original_id

                from omniagent.trace import EventLedger

                trace = EventLedger(data_dir / "task-recipe-traces.sqlite")
                trace_evidence = {}
                for run_id in (original_id, updated_id):
                    events = trace.events(run_id)
                    kinds = [event.kind for event in events]
                    assert kinds == [
                        "run.submitted",
                        "llm.completed",
                        "run.completed",
                    ], (run_id, kinds)
                    completed = events[-1]
                    assert completed.payload["status"] == "completed"
                    trace_evidence[run_id] = {
                        "event_kinds": kinds,
                        "status": completed.payload["status"],
                    }

                page.goto(f"{base}/folder-tasks?run_id={updated_id}")
                expect(page.locator("#run-state span:last-child")).to_have_text("已完成")
                updated_screenshot = workspace / "03-updated-run-detail.png"
                _blur_active_element(page)
                page.screenshot(path=str(updated_screenshot), full_page=True)

                from omniagent.workflow_forms import WorkflowFormStore

                WorkflowFormStore(data_dir / "workflow-forms").delete("file-summary")
                page.goto(base + "/workflow-forms/file-summary")
                expect(page.locator("#form-message")).to_contain_text(
                    "此工作流尚未配置可用的填写表单，请先配置表单后再试。"
                )

                assert not page_errors, f"页面脚本报错：{page_errors}"
                assert not console_errors, f"浏览器控制台报错：{console_errors}"
                assert not server_errors, f"HTTP 5xx 响应：{server_errors}"
                for screenshot in (
                    original_screenshot,
                    loaded_form_screenshot,
                    updated_screenshot,
                ):
                    assert screenshot.is_file() and screenshot.stat().st_size > 0, screenshot

                evidence = {
                    "workflow_id": original["workflow_id"],
                    "original_run": {
                        "run_id": original_id,
                        "status": original["status"],
                        "inputs": _redacted_inputs(original_inputs),
                        "unchanged_after_reuse": original["inputs"] == original_inputs,
                        "replay_run_ids": original["replay_run_ids"],
                    },
                    "reused_run": {
                        "run_id": updated_id,
                        "status": updated["status"],
                        "source_run_id": updated["source_run_id"],
                        "inputs": _redacted_inputs(updated_inputs),
                    },
                    "form_run_requests": form_run_requests,
                    "recipe_history": [
                        {
                            "run_id": run_id,
                            "status": history_by_id[run_id]["status"],
                            "input_fields": sorted(history_by_id[run_id]["inputs"]),
                            "source_run_id": history_by_id[run_id].get("source_run_id"),
                        }
                        for run_id in (original_id, updated_id)
                    ],
                    "trace_events": trace_evidence,
                    "form_validation": {
                        "missing_required_message": "请检查“待整理内容”字段。",
                        "missing_required_request_sent": False,
                        "unavailable_form_message": (
                            "此工作流尚未配置可用的填写表单，请先配置表单后再试。"
                        ),
                    },
                    "service_restart": {
                        "stopped_after_original_run": True,
                        "restarted_with_same_data_dir": True,
                        "original_run_reloaded_before_reuse": True,
                    },
                    "browser_health": {
                        "page_errors": len(page_errors),
                        "console_errors": len(console_errors),
                        "http_5xx_responses": len(server_errors),
                    },
                    "screenshots": [
                        original_screenshot.name,
                        loaded_form_screenshot.name,
                        updated_screenshot.name,
                    ],
                }
                evidence_path = workspace / "evidence.json"
                evidence_path.write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                assert evidence_path.is_file() and evidence_path.stat().st_size > 0
                print("通过：冷启动后可载入成功运行输入、修改并创建独立关联运行。")
                print(f"脱敏证据：{evidence_path}")
                print(json.dumps(evidence, ensure_ascii=False, indent=2))
            finally:
                browser.close()
    finally:
        if server is not None:
            _stop_server(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
