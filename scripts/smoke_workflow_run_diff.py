#!/usr/bin/env python3
"""验证工作流成功与失败运行的参数、步骤差异及失败定位链接。"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / "examples" / "run-replay" / "workflow.json"


def request(base: str, path: str, payload: object | None = None) -> tuple[bytes, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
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


def start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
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
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        output, _ = process.communicate(timeout=10)
        raise RuntimeError(f"本地工作区未能启动：{line}{output}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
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
        if run.get("status") in {"succeeded", "failed"}:
            return run
        time.sleep(0.05)
    raise TimeoutError("工作流未在 30 秒内完成")


def step_by_id(run: dict, step_id: str) -> dict:
    return next(step for step in run["steps"] if step["step_id"] == step_id)


def verify_comparison_in_browser(
    base: str, left_run_id: str, right_run_id: str, temporary_dir: Path
) -> None:
    try:
        from playwright.sync_api import Error, expect, sync_playwright
    except ImportError as error:
        raise RuntimeError(
            "浏览器冒烟需要 Playwright。请运行 `python3 -m pip install -e '.[browser]'`。"
        ) from error

    with sync_playwright() as playwright:
        launch_options = {}
        executable_path = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
        if executable_path:
            launch_options["executable_path"] = executable_path
        try:
            browser = playwright.chromium.launch(**launch_options)
        except Error as error:
            raise RuntimeError(
                "浏览器冒烟需要可用的 Chromium。请设置 PLAYWRIGHT_BROWSERS_PATH "
                "或 PLAYWRIGHT_CHROMIUM_EXECUTABLE；脚本不会下载浏览器。"
            ) from error

        browser_errors: list[str] = []
        try:
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.on(
                "console",
                lambda message: browser_errors.append(f"console.error: {message.text}")
                if message.type == "error"
                else None,
            )
            page.on("pageerror", lambda error: browser_errors.append(f"pageerror: {error}"))
            page.on(
                "response",
                lambda response: browser_errors.append(f"HTTP {response.status}: {response.url}")
                if response.status >= 500
                else None,
            )

            page.goto(f"{base}/run-replay/{left_run_id}")
            expect(page.locator("#run-compare-panel")).to_be_visible()
            run_select = page.locator("#compare-run-select")
            expect(run_select.locator(f'option[value="{right_run_id}"]')).to_have_count(1)
            run_select.select_option(value=right_run_id)
            page.locator("#compare-run-button").click()

            results = page.locator("#compare-results")
            expect(results).to_be_visible()
            expect(page.locator("#compare-summary")).to_contain_text("运行差异成功样例")
            expect(page.locator("#compare-summary")).to_contain_text(right_run_id)
            expect(page.locator("#compare-parameters")).to_contain_text("draft · prefix")
            expect(page.locator("#compare-parameters")).to_contain_text("Launch update: ")
            expect(page.locator("#compare-parameters")).to_contain_text("Revised launch: ")

            markdown_link = page.locator("#compare-report-markdown")
            report_url = markdown_link.evaluate("element => element.href")
            with page.expect_response(
                lambda response: response.url == report_url and response.status == 200
            ) as report_response_info:
                page.locator("#compare-report-preview-button").click()
            expect(page.locator("#compare-report-preview")).to_be_visible()
            report_preview_content = page.locator("#compare-report-preview-content")
            expect(report_preview_content).to_contain_text("## 步骤对比")
            preview_content = report_preview_content.inner_text()
            expected_report_fragments = (
                "## 步骤对比",
                "### `draft` · changed",
                "## 失败步骤",
                "unavailable-publisher",
                f"[打开运行详情](</run-replay/{left_run_id}>)",
                f"[打开运行详情](</run-replay/{right_run_id}>)",
                f"[打开此运行中的步骤](</run-replay/{left_run_id}#run-step-draft>)",
                f"[打开此运行中的步骤](</run-replay/{right_run_id}#run-step-draft>)",
                f"[打开失败步骤](</run-replay/{right_run_id}#run-step-draft>)",
            )
            for expected in expected_report_fragments:
                if expected not in preview_content:
                    raise RuntimeError(f"Markdown 预览缺少预期内容：{expected}")

            with page.expect_download() as download_info:
                markdown_link.click()
            download = download_info.value
            expected_filename = (
                f"workflow-run-comparison-{left_run_id}-{right_run_id}.md"
            )
            if download.suggested_filename != expected_filename:
                raise RuntimeError(
                    f"Markdown 下载文件名不符：{download.suggested_filename}"
                )
            downloaded_report = temporary_dir / expected_filename
            download.save_as(str(downloaded_report))
            report_response = report_response_info.value
            report_headers = report_response.all_headers()
            expected_content_type = "text/markdown; charset=utf-8"
            if report_headers.get("content-type") != expected_content_type:
                raise RuntimeError(
                    "Markdown 下载 Content-Type 不符："
                    + report_headers.get("content-type", "")
                )
            content_disposition = report_headers.get("content-disposition", "")
            expected_content_disposition = (
                f"attachment; filename*=UTF-8''{expected_filename}"
            )
            if content_disposition != expected_content_disposition:
                raise RuntimeError(
                    f"Markdown 下载 Content-Disposition 不符：{content_disposition}"
                )
            report_content = downloaded_report.read_text(encoding="utf-8")
            if not report_content.startswith("# 工作流运行比较报告"):
                raise RuntimeError("Markdown 下载内容没有比较报告标题")
            if report_headers.get("content-length") != str(downloaded_report.stat().st_size):
                raise RuntimeError("Markdown 下载 Content-Length 与文件大小不符")
            for expected in expected_report_fragments:
                if expected not in report_content:
                    raise RuntimeError(f"Markdown 下载缺少预期内容：{expected}")

            draft_step = page.locator("#compare-steps .rt-compare-step").filter(
                has=page.locator("h4", has_text="draft")
            )
            expect(draft_step).to_contain_text("已完成")
            expect(draft_step).to_contain_text("失败")
            expect(draft_step).to_contain_text(
                "Launch update: The launch is scheduled for 18 June."
            )
            expect(draft_step).to_contain_text("unavailable-publisher")

            failure_panel = page.locator("#compare-failures-panel")
            expect(failure_panel).to_be_visible()
            failure_link = failure_panel.locator(".rt-compare-failure-link")
            expect(failure_link).to_have_count(1)
            expected_url = f"{base}/run-replay/{right_run_id}#run-step-draft"
            expect(failure_link).to_have_attribute(
                "href", f"/run-replay/{right_run_id}#run-step-draft"
            )
            failure_link.click()
            expect(page).to_have_url(expected_url)
            expect(page.locator("#run-step-draft")).to_be_visible()
            expect(page.locator("#run-step-draft")).to_contain_text("unavailable-publisher")

            if browser_errors:
                raise RuntimeError("浏览器出现错误：" + "；".join(browser_errors))
        finally:
            browser.close()


def main() -> int:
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

    with tempfile.TemporaryDirectory(prefix="workflow-run-diff-") as temporary:
        process, base = start_server(Path(temporary) / "workspace", environment)
        try:
            source = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
            left_workflow = {
                **source,
                "id": "run-diff-left",
                "name": "运行差异成功样例",
                "source_run_id": "run-diff-smoke-source",
            }
            right_workflow = copy.deepcopy(left_workflow)
            right_workflow.update(
                {
                    "id": "run-diff-right",
                    "name": "运行差异失败样例",
                }
            )
            draft = next(task for task in right_workflow["tasks"] if task["id"] == "draft")
            draft["payload"]["prefix"] = "Revised launch: "
            draft["required_capabilities"] = ["unavailable-publisher"]

            for workflow in (left_workflow, right_workflow):
                saved = json_request(base, "/api/run-workflows", {"workflow": workflow})
                if saved["workflow"]["id"] != workflow["id"]:
                    raise RuntimeError(f"工作流定义未按预期保存：{workflow['id']}")

            started_runs = []
            for workflow in (left_workflow, right_workflow):
                started = json_request(
                    base,
                    f"/api/run-workflows/{workflow['id']}/runs",
                    {"values": {}},
                )
                progress = wait_for_run(base, started["progress_url"])
                detail = json_request(base, started["result_url"])
                if progress.get("status") != detail.get("status"):
                    raise RuntimeError("运行进度与已保存详情的状态不一致")
                started_runs.append((started, detail))

            left_started, left = started_runs[0]
            right_started, right = started_runs[1]
            expected_left = "Launch update: The launch is scheduled for 18 June."
            expected_right_statuses = ["succeeded", "failed", "skipped"]
            if left.get("status") != "succeeded":
                raise RuntimeError(f"左侧基准运行没有成功：{left.get('status')}")
            if right.get("status") != "failed":
                raise RuntimeError(f"右侧变体运行没有失败：{right.get('status')}")
            if [step["status"] for step in right["steps"]] != expected_right_statuses:
                raise RuntimeError(
                    f"失败运行步骤状态不符：{[step['status'] for step in right['steps']]}"
                )
            if step_by_id(left, "draft").get("output") != expected_left:
                raise RuntimeError("成功运行没有保存预期的 draft 输出")
            if "unavailable-publisher" not in (step_by_id(right, "draft").get("error") or ""):
                raise RuntimeError("失败运行没有记录预期的能力缺失错误")

            comparison_path = "/api/run-replay/compare?" + urlencode(
                {
                    "left": left_started["run_id"],
                    "right": right_started["run_id"],
                }
            )
            comparison = json_request(base, comparison_path)["comparison"]
            parameter_difference = next(
                (
                    difference
                    for difference in comparison["parameters"]["differences"]
                    if difference["step_id"] == "draft" and difference["field"] == "prefix"
                ),
                None,
            )
            if parameter_difference is None or parameter_difference["change"] != "changed":
                raise RuntimeError("比较结果没有指出 draft.prefix 参数变化")
            if (
                parameter_difference["left"] != "Launch update: "
                or parameter_difference["right"] != "Revised launch: "
            ):
                raise RuntimeError("比较结果中的 draft.prefix 参数值不符")

            draft_difference = next(
                step for step in comparison["steps"] if step["step_id"] == "draft"
            )
            if draft_difference["change"] != "changed":
                raise RuntimeError("比较结果没有指出 draft 步骤变化")
            if (
                draft_difference["left"]["status"] != "succeeded"
                or draft_difference["right"]["status"] != "failed"
                or draft_difference["left"]["output"] != expected_left
                or draft_difference["right"]["output"] is not None
            ):
                raise RuntimeError("比较结果中的 draft 状态或输出差异不符")

            failures = comparison["failures"]
            if len(failures) != 1:
                raise RuntimeError(f"比较结果失败步骤数量不符：{len(failures)}")
            failure = failures[0]
            expected_detail_url = f"/run-replay/{right_started['run_id']}"
            expected_step_url = f"{expected_detail_url}#run-step-draft"
            if (
                failure["run_id"] != right_started["run_id"]
                or failure["step_id"] != "draft"
                or failure["detail_url"] != expected_detail_url
                or failure["step_url"] != expected_step_url
            ):
                raise RuntimeError(f"失败定位链接不符：{failure}")

            verify_comparison_in_browser(
                base,
                left_started["run_id"],
                right_started["run_id"],
                Path(temporary),
            )

            print("通过：真实浏览器已显示参数、步骤状态与输出差异，并打开 draft 失败步骤详情。")
            return 0
        finally:
            stop_server(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"工作流运行差异冒烟验证失败：{error}") from error
