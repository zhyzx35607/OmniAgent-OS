#!/usr/bin/env python3
"""启动真实工作区并验证两次运行可在浏览器中对比。"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from smoke_workflow_run_diff import (
    ROOT,
    WORKFLOW_PATH,
    json_request,
    start_server,
    stop_server,
    wait_for_run,
)


def make_workflows() -> tuple[dict, dict]:
    source = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    left = {
        **source,
        "id": "compare-runs-original",
        "name": "首次发布简报",
        "source_run_id": "compare-runs-smoke-source",
    }
    right = copy.deepcopy(left)
    right.update(
        {
            "id": "compare-runs-revised",
            "name": "修订发布简报",
            "objective": "根据调整后的发布日期，生成修订版发布简报。",
        }
    )
    for task in right["tasks"]:
        if task["id"] == "research":
            task["payload"]["input"] = "The launch moves to 25 June."
        elif task["id"] == "draft":
            task["payload"]["prefix"] = "Revised launch: "
    return left, right


def run_workflow(base: str, workflow: dict) -> dict:
    json_request(base, "/api/run-workflows", {"workflow": workflow})
    started = json_request(base, f"/api/run-workflows/{workflow['id']}/runs", {"values": {}})
    progress = wait_for_run(base, started["progress_url"])
    run = json_request(base, started["result_url"])
    if progress.get("status") != "succeeded" or run.get("status") != "succeeded":
        raise RuntimeError(f"工作流 {workflow['id']} 未成功：{run}")
    return run


def expected_final_output(workflow: dict) -> str:
    payloads = {task["id"]: task["payload"] for task in workflow["tasks"]}
    return (
        payloads["draft"]["prefix"]
        + payloads["research"]["input"]
        + payloads["publish"]["suffix"]
    )


def verify_comparison(base: str, workflows: tuple[dict, dict], runs: tuple[dict, dict]) -> None:
    path = "/api/run-replay/compare?" + urlencode(
        {"left": runs[0]["run_id"], "right": runs[1]["run_id"]}
    )
    comparison = json_request(base, path)["comparison"]
    steps = {step["step_id"]: step for step in comparison["steps"]}
    if set(steps) != {"research", "draft", "publish"}:
        raise RuntimeError(f"比较结果缺少预期阶段：{sorted(steps)}")
    for step in steps.values():
        if any(side["duration"] is None for side in (step["left"], step["right"])):
            raise RuntimeError(f"阶段缺少耗时：{step['step_id']}")
    for side, workflow in zip(("left", "right"), workflows, strict=True):
        expected = expected_final_output(workflow)
        if comparison["final_result"][side]["outputs"].get("publish") != expected:
            raise RuntimeError(f"{side} 运行的最终输出不符")


def verify_in_browser(
    base: str, workflows: tuple[dict, dict], runs: tuple[dict, dict], workspace: Path
) -> None:
    try:
        from playwright.sync_api import Error, expect, sync_playwright
    except ImportError as error:
        raise RuntimeError(
            "请先运行 `python -m pip install -e '.[browser]'` 安装 Playwright。"
        ) from error

    with sync_playwright() as playwright:
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
        try:
            browser = playwright.chromium.launch(
                **({"executable_path": executable} if executable else {})
            )
        except Error as error:
            raise RuntimeError(
                "需要可用的 Chromium；请设置 PLAYWRIGHT_BROWSERS_PATH 或 "
                "PLAYWRIGHT_CHROMIUM_EXECUTABLE。脚本不会下载或跳过浏览器。"
            ) from error
        try:
            page = browser.new_page()
            page.set_default_timeout(10000)
            browser_errors = []
            page.on("pageerror", lambda error: browser_errors.append(str(error)))
            page.goto(f"{base}/run-replay")
            page.locator(f'a[href="/run-replay/{runs[0]["run_id"]}"]').click()
            expect(page.locator("#run-compare-panel")).to_be_visible()
            expect(page.locator("#run-compare-panel")).to_contain_text(
                "当前打开的运行会显示在左侧"
            )
            page.get_by_label("选择另一条运行").select_option(runs[1]["run_id"])
            page.locator("#compare-run-button").click()
            expect(page.locator("#compare-results")).to_be_visible()
            cards = page.locator("#compare-steps .rt-compare-step")
            expect(cards).to_have_count(3)
            for step_id in ("research", "draft", "publish"):
                card = cards.filter(has=page.get_by_role("heading", name=step_id, exact=True))
                expect(card.locator(".rt-compare-duration pre")).to_have_text(
                    [re.compile(r"^\d+(?:\.\d+)?(?:e[+-]?\d+)?$")] * 2
                )
            result = page.locator("#compare-final-result")
            for index, workflow in enumerate(workflows):
                expect(result.locator(".rt-compare-side").nth(index)).to_contain_text(
                    expected_final_output(workflow)
                )
            record_path = workspace / "run-replay" / f"{runs[1]['run_id']}.json"
            record = json.loads(record_path.read_text(encoding="utf-8"))
            record["steps"].pop("research")
            for key in ("duration", "duration_seconds", "duration_ms"):
                record["steps"]["draft"].pop(key, None)
            record["steps"]["publish"].pop("output_ref")
            record_path.write_text(json.dumps(record), encoding="utf-8")
            page.locator("#compare-run-button").click()
            for step_id, message in (
                ("research", "此运行中没有对应阶段。"),
                ("draft", "暂无耗时记录"),
            ):
                card = cards.filter(has=page.get_by_role("heading", name=step_id, exact=True))
                expect(card.locator(".rt-compare-side").nth(1)).to_contain_text(message)
            expect(result.locator('[data-side="right"]')).to_contain_text("未生成最终结果")
            expect(
                result.locator('[data-side="right"] .rt-compare-terminal-output')
            ).to_have_count(0)
            expect(result.locator('[data-side="left"]')).to_contain_text(
                expected_final_output(workflows[0])
            )
            if browser_errors:
                raise RuntimeError(f"浏览器脚本报错：{browser_errors}")
        finally:
            browser.close()


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    with tempfile.TemporaryDirectory(prefix="compare-runs-") as temporary:
        workspace = Path(temporary) / "workspace"
        process, base = start_server(workspace, environment)
        try:
            workflows = make_workflows()
            runs = tuple(run_workflow(base, workflow) for workflow in workflows)
            verify_comparison(base, workflows, runs)
            verify_in_browser(base, workflows, runs, workspace)
            print("通过：两次真实运行可比较阶段、耗时和最终输出，缺失数据的中文提示正确。")
            return 0
        finally:
            stop_server(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"运行比较冒烟验证失败：{error}") from error
