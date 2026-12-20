#!/usr/bin/env python3
"""在服务重启后从已保存的失败工作流运行恢复并再次执行。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from smoke_task_rerun import (
    _request_json,
    _request_text,
    _run_id_from_link,
    _start_server,
    _stop_server,
)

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
            "default": "2",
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


def _redacted_inputs(inputs: dict[str, str]) -> dict[str, str]:
    document = "[[业务失败]][已脱敏]" if "[[业务失败]]" in inputs["document"] else "[已脱敏]"
    return {
        "document": document,
        "style": "[已脱敏]",
        "count": "[已脱敏]",
        "title": "[已脱敏]",
    }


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

    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix="failed-run-recovery-", dir=temporary_root))
    data_dir = workspace / "workspace"
    environment = _clean_provider_environment()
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
            "document": "[[业务失败]]待修复的项目周报：第一阶段交付已完成。",
            "style": "简洁摘要",
            "count": "2",
            "title": "项目周报",
        }
        corrected_inputs = {
            **original_inputs,
            "document": original_inputs["document"].replace("[[业务失败]]", "", 1),
        }

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
            )
            page = browser.new_page()
            page_errors: list[str] = []
            console_errors: list[str] = []
            server_errors: list[str] = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on(
                "console",
                lambda message: console_errors.append(message.text)
                if message.type == "error"
                else None,
            )
            page.on(
                "response",
                lambda response: server_errors.append(f"HTTP {response.status} {response.url}")
                if response.status >= 500
                else None,
            )
            page.set_default_timeout(10000)

            page.goto(base + "/workflow-forms/file-summary")
            for name, value in original_inputs.items():
                page.locator(f'[name="{name}"]').fill(value)
            page.locator("#submit-form").click()
            page.locator("#approve-form-run").wait_for(state="visible")
            page.locator("#approve-form-run").click()
            page.locator("#run-link").wait_for(state="visible")
            original_id = _run_id_from_link(page.locator("#run-link").get_attribute("href"))

            original = _request_json(base + f"/api/runs/{original_id}")
            assert original["status"] == "failed", original
            assert original["inputs"] == original_inputs, original["inputs"]
            page.goto(f"{base}/folder-tasks?run_id={original_id}")
            expect(page.locator("#run-state span:last-child")).to_have_text("运行失败")
            expect(page.get_by_role("link", name="使用原参数重跑")).to_be_visible()

            _stop_server(server)
            server = None
            server, base = _start_server(data_dir, environment)

            page.goto(f"{base}/folder-tasks?run_id={original_id}")
            page.reload()
            expect(page.locator("#open-run-id")).to_have_value(original_id)
            expect(page.locator("#run-state span:last-child")).to_have_text("运行失败")
            failed_detail_screenshot = workspace / "01-failed-run-after-cold-start.png"
            page.screenshot(path=str(failed_detail_screenshot), full_page=True)
            rerun_link = page.get_by_role("link", name="使用原参数重跑")
            expect(rerun_link).to_be_visible()
            rerun_link.click()
            page.wait_for_url(f"**/workflow-forms/file-summary?source_run_id={original_id}")
            expect(page.locator("#source-run-link")).to_be_visible()
            expect(page.locator("#source-run-link")).to_have_attribute(
                "href", f"/folder-tasks?run_id={original_id}"
            )
            expect(page.locator("#form-message")).to_contain_text(
                "已载入原运行的输入"
            )
            for name, value in original_inputs.items():
                assert page.locator(f'[name="{name}"]').input_value() == value, name

            page.locator('[name="document"]').fill(corrected_inputs["document"])
            page.locator("#submit-form").click()
            page.locator("#approve-form-run").wait_for(state="visible")
            page.locator("#approve-form-run").click()
            page.locator("#run-link").wait_for(state="visible")
            rerun_id = _run_id_from_link(page.locator("#run-link").get_attribute("href"))
            assert rerun_id != original_id, "重跑覆盖了原运行编号"
            expect(page.locator("#source-run-result-link")).to_be_visible()
            expect(page.locator("#source-run-result-link")).to_have_attribute(
                "href", f"/folder-tasks?run_id={original_id}"
            )

            original = _request_json(base + f"/api/runs/{original_id}")
            rerun = _request_json(base + f"/api/runs/{rerun_id}")
            assert original["status"] == "failed", original
            assert original["inputs"] == original_inputs, original["inputs"]
            assert original["replay_run_ids"] == [rerun_id], original
            assert rerun["status"] == "completed", rerun
            assert rerun["workflow_id"] == original["workflow_id"] == "file-summary"
            assert rerun["inputs"] == corrected_inputs, rerun["inputs"]
            assert rerun["source_run_id"] == original_id, rerun
            rerun_output = _request_text(base + rerun["result_url"])
            assert "项目周报" in rerun_output, rerun_output
            assert "[[业务失败]]" not in rerun_output, rerun_output

            listed = _request_json(base + "/api/runs")["runs"]
            listed_by_id = {run["run_id"]: run for run in listed}
            assert listed_by_id[original_id]["status"] == "failed"
            assert listed_by_id[original_id]["inputs"] == original_inputs
            assert listed_by_id[rerun_id]["status"] == "completed"
            assert listed_by_id[rerun_id]["inputs"] == corrected_inputs

            workflow = _request_json(base + "/api/task-recipes/file-summary")
            history_by_id = {
                item["run_id"]: item for item in workflow["history"]
            }
            assert history_by_id[original_id]["status"] == "failed"
            assert history_by_id[original_id]["inputs"] == original_inputs
            assert history_by_id[rerun_id]["status"] == "completed"
            assert history_by_id[rerun_id]["inputs"] == corrected_inputs
            assert history_by_id[rerun_id]["source_run_id"] == original_id

            page.goto(f"{base}/folder-tasks?run_id={rerun_id}")
            expect(page.locator("#run-state span:last-child")).to_have_text("已完成")
            success_detail_screenshot = workspace / "02-successful-rerun-detail.png"
            page.screenshot(path=str(success_detail_screenshot), full_page=True)
            assert not page_errors, f"页面脚本报错：{page_errors}"
            assert not console_errors, f"浏览器控制台报错：{console_errors}"
            assert not server_errors, f"HTTP 5xx 响应：{server_errors}"
            evidence = {
                "workflow_id": original["workflow_id"],
                "failure_trigger": {
                    "marker": "[[业务失败]]",
                    "present_in_original_input": "[[业务失败]]" in original_inputs["document"],
                    "present_in_corrected_input": "[[业务失败]]" in corrected_inputs["document"],
                },
                "original_run": {
                    "run_id": original_id,
                    "status": original["status"],
                    "inputs": _redacted_inputs(original_inputs),
                    "unchanged_after_rerun": original["inputs"] == original_inputs,
                    "replay_run_ids": original["replay_run_ids"],
                },
                "rerun": {
                    "run_id": rerun_id,
                    "status": rerun["status"],
                    "source_run_id": rerun["source_run_id"],
                    "inputs": _redacted_inputs(corrected_inputs),
                    "output_has_corrected_content": "项目周报" in rerun_output,
                    "output_excludes_failure_marker": "[[业务失败]]" not in rerun_output,
                },
                "service_restart": {
                    "stopped_after_failed_run": True,
                    "restarted_with_same_data_dir": True,
                    "failed_detail_reloaded_before_rerun": True,
                },
                "detail_refresh": {
                    "refreshed_after_service_restart": True,
                    "failed_run_id_preserved": True,
                    "failed_status_preserved": True,
                    "rerun_action_available": True,
                },
                "browser_health": {
                    "page_errors": len(page_errors),
                    "console_errors": len(console_errors),
                    "http_5xx_responses": len(server_errors),
                },
                "screenshots": [
                    failed_detail_screenshot.name,
                    success_detail_screenshot.name,
                ],
            }
            evidence_path = workspace / "evidence.json"
            evidence_path.write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print("通过：失败运行重启后仍可载入原输入、修正并独立重跑。")
            print(f"脱敏证据：{evidence_path}")
            print(json.dumps(evidence, ensure_ascii=False, indent=2))
            browser.close()
    finally:
        if server is not None:
            _stop_server(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
