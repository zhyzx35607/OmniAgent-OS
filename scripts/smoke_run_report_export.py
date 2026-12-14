#!/usr/bin/env python3
"""通过真实网页创建并运行示例，再从运行详情下载报告。"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from smoke_workflow_run_diff import ROOT, WORKFLOW_PATH, start_server, stop_server

OUTPUTS = {
    "research": "The launch is scheduled for 18 June.",
    "draft": "Launch update: The launch is scheduled for 18 June.",
    "publish": "Launch update: The launch is scheduled for 18 June. [ready]",
}


def verify_markdown(report: str, objective: str, run_id: str) -> None:
    assert report.startswith("# 工作流运行报告"), "缺少报告标题"
    assert run_id in report, "报告不属于本次运行"
    goal = report.split("\n## 任务目标\n", 1)[1].split("\n## ", 1)[0]
    assert objective in goal, "报告缺少任务目标"
    for index, (step_id, output) in enumerate(OUTPUTS.items(), 1):
        section = report.split(f"### 第 {index} 步：{step_id}\n", 1)[1]
        section = section.split("\n### ", 1)[0].split("\n## ", 1)[0]
        assert "- 状态：成功" in section, f"阶段 {step_id} 未成功"
        result = section.split("<details><summary>输出</summary>", 1)[1]
        assert json.dumps(output) in result.split("</details>", 1)[0], (
            f"报告缺少阶段 {step_id} 的实际输出"
        )
    final_result = report.split("\n## 最终结果\n", 1)[1]
    assert json.dumps(OUTPUTS["publish"]) in final_result, "报告缺少最终结果"


def verify_in_browser(base: str, temporary_dir: Path) -> None:
    try:
        from playwright.sync_api import Error, expect, sync_playwright
    except ImportError as error:
        raise RuntimeError("请先运行 `python3 -m pip install -e '.[browser]'`。") from error

    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
        try:
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {})
            )
        except Error as error:
            raise RuntimeError(
                "需要 Chromium：运行 `python3 -m playwright install chromium`，"
                "或设置 PLAYWRIGHT_BROWSERS_PATH / PLAYWRIGHT_CHROMIUM_EXECUTABLE。"
            ) from error

        browser_errors: list[str] = []
        try:
            page = browser.new_page(accept_downloads=True)
            page.set_default_timeout(10000)
            page.on("pageerror", lambda error: browser_errors.append(str(error)))
            page.goto(f"{base}/run-workflows?new=1")
            page.locator("#editor-name").fill("本地发布简报报告冒烟")
            page.locator("#editor-description").fill(workflow["objective"])
            page.locator("#editor-concurrency").fill(str(workflow["max_concurrency"]))
            page.locator("#editor-tasks").fill(json.dumps(workflow["tasks"]))
            page.locator("#editor-save").click()
            expect(page.locator("#execute-submit")).to_be_enabled()
            page.locator("#execute-submit").click()
            page.wait_for_url(re.compile(r"/run-replay/[a-f0-9]{32}$"))
            expect(page.locator("#run-status")).to_have_attribute(
                "data-status", "succeeded", timeout=30000
            )
            run_id = page.url.rsplit("/", 1)[1]
            page.locator("#run-report-preview-button").click()
            expect(page.locator("#run-report-preview-content")).to_contain_text(
                OUTPUTS["publish"]
            )
            preview = page.locator("#run-report-preview-content").inner_text()

            for extension in ("md", "html"):
                link = page.locator(f"#run-report-{'markdown' if extension == 'md' else 'html'}")
                path = f"/api/run-replay/{run_id}/report.{extension}"
                expect(link).to_have_attribute("href", path)
                with page.expect_download() as download_event:
                    link.click()
                download = download_event.value
                assert download.failure() is None, f"{extension} 报告下载失败"
                assert download.suggested_filename == f"workflow-run-{run_id}.{extension}"
                destination = temporary_dir / download.suggested_filename
                download.save_as(destination)
                report = destination.read_text(encoding="utf-8")
                if extension == "md":
                    verify_markdown(report, workflow["objective"], run_id)
                    assert report == preview, "Markdown 预览与下载内容不一致"
                else:
                    assert report.startswith("<!doctype html>"), "HTML 报告格式不正确"
                    assert workflow["objective"] in report and OUTPUTS["publish"] in report
            assert not browser_errors, f"浏览器脚本错误：{browser_errors}"
            print(f"运行详情：/run-replay/{run_id}")
            print(f"Markdown 导出：/api/run-replay/{run_id}/report.md")
        finally:
            browser.close()


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)

    with tempfile.TemporaryDirectory(prefix="run-report-export-") as temporary:
        temporary_dir = Path(temporary)
        process, base = start_server(temporary_dir / "workspace", environment)
        try:
            verify_in_browser(base, temporary_dir)
        finally:
            stop_server(process)
    print("真实网页运行、Markdown 预览与 Markdown/HTML 下载验证通过（临时数据已清理）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
