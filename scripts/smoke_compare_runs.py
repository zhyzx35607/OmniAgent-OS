#!/usr/bin/env python3
"""用真实工作流与浏览器验证两次成功运行的目标、最终结果及步骤差异。"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from smoke_workflow_run_diff import (
    ROOT,
    WORKFLOW_PATH,
    json_request,
    start_server,
    step_by_id,
    stop_server,
    wait_for_run,
)


def make_workflows() -> tuple[dict, dict, dict]:
    source = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    left = {
        **source,
        "id": "compare-runs-team",
        "name": "团队发布简报",
        "description": "Write a concise launch update for the sales team.",
        "source_run_id": "compare-runs-smoke-source",
    }
    right = copy.deepcopy(left)
    right.update(
        {
            "id": "compare-runs-customer",
            "name": "客户发布公告",
            "description": "Write an upbeat launch announcement for customers.",
        }
    )
    for task in right["tasks"]:
        if task["id"] == "research":
            task["payload"]["input"] = "The launch is scheduled for 25 June."
        elif task["id"] == "draft":
            task["payload"]["prefix"] = "Customer announcement: "
    third = copy.deepcopy(right)
    third.update(
        {
            "id": "compare-runs-partner",
            "name": "合作伙伴发布公告",
            "description": "Write a precise launch update for partners.",
        }
    )
    for task in third["tasks"]:
        if task["id"] == "research":
            task["payload"]["input"] = "The launch is scheduled for 30 June."
        elif task["id"] == "draft":
            task["payload"]["prefix"] = "Partner announcement: "
    return left, right, third


def run_workflow(base: str, workflow: dict) -> dict:
    saved = json_request(base, "/api/run-workflows", {"workflow": workflow})
    if saved["workflow"]["id"] != workflow["id"]:
        raise RuntimeError(f"工作流定义未按预期保存：{workflow['id']}")
    started = json_request(base, f"/api/run-workflows/{workflow['id']}/runs", {"values": {}})
    progress = wait_for_run(base, started["progress_url"])
    run = json_request(base, started["result_url"])
    if progress.get("status") != "succeeded" or run.get("status") != "succeeded":
        raise RuntimeError(f"工作流 {workflow['id']} 未成功：{run}")
    return run


def expected_outputs(workflow: dict) -> dict[str, str]:
    payloads = {task["id"]: task["payload"] for task in workflow["tasks"]}
    research = payloads["research"]["input"]
    draft = payloads["draft"]["prefix"] + research
    return {"research": research, "draft": draft, "publish": draft + payloads["publish"]["suffix"]}


def verify_comparison(base: str, workflows: tuple[dict, dict], runs: tuple[dict, dict]) -> None:
    left, right = runs
    path = "/api/run-replay/compare?" + urlencode(
        {"left": left["run_id"], "right": right["run_id"]}
    )
    comparison = json_request(base, path)["comparison"]
    goals = [workflow["description"] for workflow in workflows]
    outputs = [expected_outputs(workflow) for workflow in workflows]
    expected_objective = {"left": goals[0], "right": goals[1], "changed": True}
    if comparison.get("objective") != expected_objective:
        raise RuntimeError(f"目标比较不符：{comparison.get('objective')}")
    expected_result = {
        side: {"status": "succeeded", "outputs": {"publish": output["publish"]}}
        for side, output in zip(("left", "right"), outputs, strict=True)
    }
    if comparison.get("final_result") != {**expected_result, "changed": True}:
        raise RuntimeError(f"最终结果比较不符：{comparison.get('final_result')}")
    for step_id in outputs[0]:
        step = step_by_id(comparison, step_id)
        if step["change"] != "changed" or "output" not in step["differences"]:
            raise RuntimeError(f"未识别 {step_id} 的输出变化：{step}")
        for index, side in enumerate(("left", "right")):
            if (
                step[side]["status"] != "succeeded"
                or step[side]["output"] != outputs[index][step_id]
                or step_by_id(runs[index], step_id)["output"] != outputs[index][step_id]
            ):
                raise RuntimeError(f"{side} 的 {step_id} 状态或持久化输出不符")
    differences = {
        (difference["step_id"], difference["field"]): difference
        for difference in comparison["parameters"]["differences"]
    }
    for step_id, field in (("research", "input"), ("draft", "prefix")):
        difference = differences.get((step_id, field), {})
        payloads = [
            next(task for task in workflow["tasks"] if task["id"] == step_id)["payload"]
            for workflow in workflows
        ]
        if (
            difference.get("change") != "changed"
            or difference.get("left") != payloads[0][field]
            or difference.get("right") != payloads[1][field]
        ):
            raise RuntimeError(f"参数 {step_id}.{field} 的比较不符：{difference}")
    if comparison["failures"] or comparison["summary"]["status"] != "changed":
        raise RuntimeError("两次成功运行应显示差异且没有失败步骤")


def verify_in_browser(base: str, workflows: tuple[dict, ...], runs: tuple[dict, ...]) -> None:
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

        browser_errors: list[str] = []
        try:
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.on("pageerror", lambda error: browser_errors.append(f"pageerror: {error}"))
            page.on(
                "console",
                lambda message: browser_errors.append(f"console.error: {message.text}")
                if message.type == "error"
                else None,
            )
            page.on(
                "response",
                lambda response: browser_errors.append(f"HTTP {response.status}: {response.url}")
                if response.status >= 500
                else None,
            )
            page.goto(f"{base}/run-replay/{runs[0]['run_id']}")
            expect(page.locator("#run-compare-panel")).to_be_visible()
            page.locator("#compare-run-select").select_option(runs[1]["run_id"])
            page.locator("#compare-run-button").click()
            expect(page.locator("#compare-results")).to_be_visible()
            objective = page.locator("#compare-objective")
            result = page.locator("#compare-final-result")
            expect(objective).to_be_visible()
            expect(result).to_be_visible()
            for index, workflow in enumerate(workflows[:2]):
                outputs = expected_outputs(workflow)
                expect(objective.locator(".rt-compare-side").nth(index)).to_contain_text(
                    workflow["description"]
                )
                result_side = result.locator(".rt-compare-side").nth(index)
                expect(result_side).to_contain_text("publish")
                expect(result_side).to_contain_text(outputs["publish"])
                for step_id, output in outputs.items():
                    card = page.locator("#compare-steps .rt-compare-step").filter(
                        has=page.get_by_role("heading", name=step_id, exact=True)
                    )
                    expect(card.locator(".rt-compare-change")).to_have_text("changed")
                    expect(card.locator(".rt-compare-output").nth(index)).to_contain_text(output)
            parameters = page.locator("#compare-parameters")
            for label in ("research · input", "draft · prefix", "Customer announcement:"):
                expect(parameters).to_contain_text(label)
            expect(page.locator("#compare-failures-panel")).to_be_hidden()
            page.wait_for_load_state("networkidle")

            # Hold the real response for the first comparison while a newer
            # comparison is allowed to render. Releasing it afterwards must
            # not replace the newer result or its report link.
            race_script = f"""
                (() => {{
                    const delayedRightRunId = {json.dumps(runs[1]["run_id"])};
                    const originalFetch = window.fetch.bind(window);
                    const state = window.__compareRace = {{
                        enabled: false,
                        bPending: false,
                        bReleased: false,
                        releaseB: null,
                    }};
                    window.fetch = async (input, init) => {{
                        const requestUrl = typeof input === "string" ? input : input?.url;
                        const url = new URL(requestUrl, window.location.href);
                        const delayed = state.enabled
                            && url.pathname === "/api/run-replay/compare"
                            && url.searchParams.get("right") === delayedRightRunId;
                        const response = await originalFetch(input, init);
                        if (!delayed) return response;
                        state.bPending = true;
                        await new Promise((resolve) => {{ state.releaseB = resolve; }});
                        state.bReleased = true;
                        return response;
                    }};
                }})();
            """
            page.add_init_script(race_script)
            # Init scripts run on future navigations, so install the same
            # state on this already loaded document before starting the race.
            page.evaluate(race_script)
            page.evaluate("window.__compareRace.enabled = true")
            page.locator("#compare-run-select").select_option(runs[1]["run_id"])
            page.locator("#compare-run-button").click()
            page.wait_for_function("window.__compareRace.bPending === true")

            page.locator("#compare-run-select").select_option(runs[2]["run_id"])
            page.locator("#compare-run-button").click()
            expect(page.locator("#compare-results")).to_be_visible()

            latest_outputs = expected_outputs(workflows[2])
            latest_report_href = (
                "/api/run-replay/compare/report.md?"
                f"left={runs[0]['run_id']}&right={runs[2]['run_id']}"
            )

            def assert_latest_result() -> None:
                expect(objective.locator(".rt-compare-side").nth(0)).to_contain_text(
                    workflows[0]["description"]
                )
                expect(objective.locator(".rt-compare-side").nth(1)).to_contain_text(
                    workflows[2]["description"]
                )
                latest_result_side = result.locator(".rt-compare-side").nth(1)
                expect(latest_result_side).to_contain_text("publish")
                expect(latest_result_side).to_contain_text(latest_outputs["publish"])
                expect(page.locator("#compare-report-markdown")).to_have_attribute(
                    "href", latest_report_href
                )

            assert_latest_result()
            page.evaluate("window.__compareRace.releaseB()")
            page.wait_for_function("window.__compareRace.bReleased === true")
            page.wait_for_timeout(50)
            assert_latest_result()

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
    with tempfile.TemporaryDirectory(prefix="compare-runs-") as temporary:
        process, base = start_server(Path(temporary) / "workspace", environment)
        try:
            workflows = make_workflows()
            runs = tuple(run_workflow(base, workflow) for workflow in workflows)
            verify_comparison(base, workflows[:2], runs[:2])
            verify_in_browser(base, workflows, runs)
            print(
                "通过：三次真实成功运行已验证目标、最终输出、参数和步骤差异；"
                "延迟比较不会覆盖较新的结果；控制台与 5xx 错误为零。"
            )
            return 0
        finally:
            stop_server(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"运行比较冒烟验证失败：{error}") from error
