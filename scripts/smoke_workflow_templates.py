#!/usr/bin/env python3
"""验证模板库导入、创建工作流副本并运行的完整流程。"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "examples" / "batch_workflow_runs" / "local-text-template.json"


def request(
    base: str, path: str, payload: object | None = None
) -> tuple[bytes, str]:
    body = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else None
    )
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.read(), response.headers.get("content-type", "")
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict:
    body, content_type = request(base, path, payload)
    if "json" not in content_type:
        raise RuntimeError(f"{path} 未返回 JSON：{content_type}")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise RuntimeError(f"{path} 未返回 JSON 对象")
    return result


@contextmanager
def server(data_dir: Path, environment: dict[str, str]) -> Iterator[str]:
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
    try:
        assert process.stdout is not None
        line = process.stdout.readline()
        match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
        if not match:
            raise RuntimeError(f"本地工作区未能启动：{line}")
        yield f"http://127.0.0.1:{match.group(1)}"
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def wait_for_run(base: str, progress_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run = json_request(base, progress_url)["run"]
        if run.get("status") != "running":
            return run
        time.sleep(0.05)
    raise TimeoutError("模板工作流未在 30 秒内完成")


def smoke_browser(
    data_dir: Path, environment: dict[str, str], template_id: str, succeeded_id: str
) -> None:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise RuntimeError(
            "--browser 需要 Playwright 和 Chromium，请先安装 '.[browser]' 和 Chromium。"
        ) from error

    document = "浏览器冒烟：保留这份原始正文。"
    corrected = "续跑时修正后的正文。"
    output_dir = data_dir / "workflow-output"
    errors: list[str] = []

    def on_console(message) -> None:
        if message.type == "error":
            errors.append(f"console.error: {message.text}")

    def on_response(response) -> None:
        if response.status >= 500:
            errors.append(f"HTTP {response.status}: {response.url}")

    def current_run_id() -> str:
        subtitle = page.locator("#run-subtitle").inner_text()
        match = re.search(r"运行编号：([a-f0-9]{32})", subtitle)
        if not match:
            raise RuntimeError(f"运行详情没有有效的运行编号：{subtitle}")
        return match.group(1)

    def check_success(expected_run_id: str) -> None:
        expect(page.locator("#run-status")).to_have_attribute(
            "data-status", "succeeded", timeout=30000
        )
        expect(page.locator("#resume-panel")).to_be_hidden()
        expect(page.locator('#run-steps .rt-step[data-status="succeeded"]')).to_have_count(3)
        expect(page.locator("#run-steps .rt-step-live-output pre")).to_have_text(
            [document, corrected, re.compile(f"整理结果：.*{re.escape(corrected)}")]
        )
        if (
            (output_dir / expected_run_id / "result.txt").read_text(encoding="utf-8")
            != corrected
        ):
            raise RuntimeError("续跑写入的文件与修正后的输入不一致")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.on("console", on_console)
            page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
            page.on("response", on_response)
            with server(data_dir, environment) as base:
                page.goto(f"{base}/workflow-templates")
                export_path = f"/api/workflow-templates/{template_id}/export"
                template = page.locator(
                    f'#templates-list article:has(a[href="{export_path}"])'
                )
                template.get_by_role("button", name="创建工作流副本").click()
                page.wait_for_url("**/run-workflows/*")
                editor = page.locator("#editor-tasks")
                expect(editor).to_have_value(re.compile("prepare"))
                prepare, result = json.loads(editor.input_value())
                publish = {
                    "id": "publish",
                    "depends_on": ["prepare"],
                    "payload": {"operation": "write_file", "filename": "result.txt"},
                }
                result["depends_on"] = ["publish"]
                editor.fill(json.dumps([prepare, publish, result], ensure_ascii=False))
                page.locator("#editor-save").click()
                expect(page.locator("#editor-message")).to_contain_text("工作流已保存")
                page.locator('#execute-fields [data-task-id="prepare"]').fill(document)
                output_dir.touch(exist_ok=False)
                page.locator("#execute-submit").click()
                page.wait_for_url("**/run-replay/*")
                run_id = urlsplit(page.url).path.rsplit("/", 1)[-1]
                expect(page.locator("#run-status")).to_have_attribute(
                    "data-status", "failed", timeout=30000
                )
                expect(page.locator('#run-steps .rt-step[data-status="failed"]')).to_have_count(
                    1, timeout=30000
                )
                output_dir.unlink()

                page.get_by_role("link", name="返回运行记录").click()
                run_ids = page.locator("#runs-list .rt-run-id")
                expect(run_ids).to_have_count(2)
                status = page.locator("#runs-status-filter")
                status.select_option("succeeded")
                expect(run_ids).to_have_text([succeeded_id])
                status.select_option("failed")
                expect(run_ids).to_have_text([run_id])
                detail = page.locator(f'#runs-list a[href^="/run-replay/{run_id}"]')
                detail.click()
                failed = page.locator('#run-steps .rt-step[data-status="failed"]')
                expect(failed.locator(".rt-step-heading strong")).to_have_text("publish")
                expect(failed.locator(".rt-step-error")).to_have_text(re.compile("失败原因：.+"))
                expect(page.locator("#resume-step")).to_have_value("publish")
                page.locator("#resume-input-override").fill(
                    json.dumps(corrected, ensure_ascii=False)
                )
                with page.expect_response(
                    lambda response: response.request.method == "POST"
                    and urlsplit(response.url).path
                    == f"/api/run-replay/{run_id}/resume",
                    timeout=30000,
                ) as resume_response:
                    page.locator("#resume-submit").click()
                response = resume_response.value
                if not response.ok:
                    raise RuntimeError(
                        f"续跑 API 返回 HTTP {response.status}：{response.url}"
                    )
                resumed = response.json().get("run")
                if not isinstance(resumed, dict):
                    raise RuntimeError("续跑 API 没有返回运行记录")
                resumed_id = resumed.get("run_id")
                if not isinstance(resumed_id, str) or not re.fullmatch(
                    r"[a-f0-9]{32}", resumed_id
                ):
                    raise RuntimeError(f"续跑 API 返回无效运行编号：{resumed_id!r}")
                if resumed_id == run_id:
                    raise RuntimeError("续跑没有创建独立运行记录，原失败记录可能已被覆盖")
                page.goto(f"{base}/run-replay/{resumed_id}")
                if current_run_id() != resumed_id:
                    raise RuntimeError("续跑详情页没有打开 API 返回的新运行记录")
                check_success(resumed_id)
                page.reload()
                check_success(resumed_id)
                page.get_by_role("link", name="返回运行记录").click()
                expect(run_ids).to_have_count(3)
                recorded_ids = run_ids.all_text_contents()
                if not {succeeded_id, run_id, resumed_id}.issubset(recorded_ids):
                    raise RuntimeError(f"运行记录没有保留原失败记录和续跑记录：{recorded_ids}")
                status.select_option("failed")
                expect(run_ids).to_have_text([run_id])
                status.select_option("succeeded")
                expect(run_ids).to_contain_text(resumed_id)
                page.locator(f'#runs-list a[href^="/run-replay/{resumed_id}"]').click()
                check_success(resumed_id)
                page.goto("about:blank")

            with server(data_dir, environment) as base:
                page.goto(f"{base}/run-replay")
                run_ids = page.locator("#runs-list .rt-run-id")
                expect(run_ids).to_have_count(3)
                recorded_ids = run_ids.all_text_contents()
                if not {succeeded_id, run_id, resumed_id}.issubset(recorded_ids):
                    raise RuntimeError(
                        f"服务重启后未保留成功、失败和续跑记录：{recorded_ids}"
                    )
                status = page.locator("#runs-status-filter")
                status.select_option("failed")
                expect(run_ids).to_have_text([run_id])
                page.locator(f'#runs-list a[href^="/run-replay/{run_id}"]').click()
                expect(page.locator("#run-status")).to_have_attribute(
                    "data-status", "failed"
                )
                page.get_by_role("link", name="返回运行记录").click()
                status = page.locator("#runs-status-filter")
                status.select_option("succeeded")
                expect(page.locator("#runs-status-filter")).to_have_value("succeeded")
                page.locator(f'#runs-list a[href^="/run-replay/{resumed_id}"]').click()
                check_success(resumed_id)
                page.reload()
                check_success(resumed_id)
        finally:
            browser.close()
    if errors:
        raise RuntimeError("浏览器错误：\n" + "\n".join(errors))
    print("浏览器已验证创建副本、运行记录筛选、失败详情、修正输入续跑及刷新和重启后的结果。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="另用 Playwright 验证浏览器续跑流程")
    args = parser.parse_args()
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)

    with tempfile.TemporaryDirectory(prefix="workflow-templates-") as temporary:
        data_dir = Path(temporary) / "workspace"
        with server(data_dir, environment) as base:
            page, content_type = request(base, "/workflow-templates")
            if "text/html" not in content_type or "模板库" not in page.decode("utf-8"):
                raise RuntimeError("工作流模板库页面没有正确加载")

            source = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
            existing = json_request(base, "/api/workflow-templates")["templates"]
            if not any(template["id"] == source["id"] for template in existing):
                raise RuntimeError("内置本地文本模板没有出现在模板库中")

            imported = json_request(
                base, "/api/workflow-templates/import", {"template": source}
            )["template"]
            if imported["id"] == source["id"]:
                raise RuntimeError("导入已有模板时没有创建独立模板编号")
            listed = json_request(base, "/api/workflow-templates")["templates"]
            if not any(template["id"] == imported["id"] for template in listed):
                raise RuntimeError("导入的模板没有出现在模板库中")

            copied = json_request(
                base,
                f"/api/workflow-templates/{imported['id']}/workflows",
                {},
            )["workflow"]
            if copied["id"] == imported["workflow"]["id"]:
                raise RuntimeError("从模板创建的工作流没有使用独立编号")

            document = "模板库 smoke 输入：第一步保留正文，第二步添加整理标记。"
            started = json_request(
                base,
                f"/api/run-workflows/{copied['id']}/runs",
                {"values": {"prepare": document}},
            )
            run = wait_for_run(base, started["progress_url"])
            if run.get("status") != "succeeded":
                raise RuntimeError(f"模板工作流没有成功完成：{run.get('status')}")
            final_step = next(
                step for step in run["steps"] if step["step_id"] == "result"
            )
            expected = f"整理结果：{document}"
            if final_step.get("output") != expected:
                raise RuntimeError(
                    f"模板工作流输出不符：{final_step.get('output')!r}，预期 {expected!r}"
                )

            print("模板已导入并创建独立副本；副本运行成功且输出与输入一致。")
        if args.browser:
            smoke_browser(data_dir, environment, imported["id"], run["run_id"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"工作流模板冒烟验证失败：{error}") from error
