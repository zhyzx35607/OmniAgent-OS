#!/usr/bin/env python3
"""通过真实工作区应用验证人工输入等待、重启恢复和后续文件生成。"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def request(base: str, path: str, payload: object | None = None) -> tuple[int, dict]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=10) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> tuple[int, dict]:
    status, result = request(base, path, payload)
    if isinstance(result.get("run"), dict):
        return status, result["run"]
    return status, result


def start_app(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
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
    startup_lines: queue.Queue[str | None] = queue.Queue()

    def collect_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            startup_lines.put(line)
        startup_lines.put(None)

    threading.Thread(target=collect_output, daemon=True).start()
    captured: list[str] = []
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        try:
            line = startup_lines.get(timeout=min(0.1, deadline - time.monotonic()))
        except queue.Empty:
            continue
        if line is None:
            break
        captured.append(line)
        match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
        if match:
            return process, f"http://127.0.0.1:{match.group(1)}"

    output = "".join(captured).strip()
    if process.poll() is None:
        output = output or "30 秒内没有收到启动输出"
    else:
        output = output or f"进程以退出码 {process.returncode} 结束"
    if output:
        stop_app(process)
        raise RuntimeError(f"工作区应用未能启动：{output[-1000:]}")
    raise AssertionError("不可达的启动状态")


def stop_app(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for_input(base: str, progress_url: str) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        _, run = json_request(base, progress_url)
        if run.get("status") in {"awaiting_input", "failed"}:
            return run
        time.sleep(0.02)
    raise RuntimeError("工作流没有在 20 秒内进入人工输入等待状态")


def watch_browser(page, browser_errors: list[str]) -> None:
    page.on(
        "console",
        lambda message: browser_errors.append(f"console.error: {message.text}")
        if message.type == "error"
        else None,
    )
    page.on("pageerror", lambda error: browser_errors.append(f"pageerror: {error}"))
    page.on(
        "response",
        lambda response: browser_errors.append(
            f"HTTP {response.status}: {response.url}"
        )
        if response.status >= 500
        else None,
    )


def main() -> int:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "真实浏览器冒烟需要 Playwright 与 Chromium：安装 `.[browser]`，"
            "再运行 `python -m playwright install chromium`。"
        ) from error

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
    with tempfile.TemporaryDirectory(prefix="human-input-smoke-") as temporary:
        data_dir = Path(temporary) / "workspace"
        draft = "项目进展：本周完成用户访谈，整理出三个主要需求。下一步计划继续确认交付范围。"
        text = "补充内容：已完成访谈，并确认下周交付范围。"
        initial_tasks = [
            {"id": "draft", "payload": {"operation": "copy", "input": draft}},
            {
                "id": "final_file",
                "depends_on": ["draft"],
                "payload": {"operation": "write_file", "filename": "最终稿.md"},
            },
        ]
        browser_errors: list[str] = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            watch_browser(page, browser_errors)
            process, base = start_app(data_dir, environment)
            try:
                page.goto(base + "/run-workflows?new=1", wait_until="networkidle")
                expect(page.locator("#editor-view")).to_be_visible()
                page.locator("#editor-name").fill("本地人工修改初稿")
                page.locator("#editor-description").fill("生成初稿、人工修改并输出最终文件。")
                page.locator("#editor-tasks").fill(json.dumps(initial_tasks, ensure_ascii=False, indent=2))
                page.locator("#editor-human-input-after").select_option("draft")
                page.locator("#editor-human-input-add").click()
                page.locator("[data-human-input-prompt]").fill("请先查看上一步生成的初稿，修改后提交最终正文。")
                page.locator("[data-human-input-default]").check()
                inserted_tasks = json.loads(page.locator("#editor-tasks").input_value())
                if [task["id"] for task in inserted_tasks] != ["draft", "human_input_1", "final_file"]:
                    raise RuntimeError(f"编辑器没有插入三步示例：{inserted_tasks}")
                if inserted_tasks[2].get("depends_on") != ["human_input_1"]:
                    raise RuntimeError(f"最终文件步骤没有依赖人工输入：{inserted_tasks[2]}")

                page.locator("#editor-save").click()
                expect(page.locator("#editor-message")).to_contain_text("工作流已创建")
                expect(page.locator("#execute-submit")).to_be_enabled()
                page.locator("#execute-submit").click()
                expect(page).to_have_url(re.compile(r"/run-replay/[a-f0-9]{32}$"))
                run_id = page.url.rsplit("/", 1)[-1]
                expect(page.locator("#human-input-panel")).to_be_visible(timeout=20_000)
                expect(page.locator("#run-status")).to_have_attribute("data-status", "awaiting_input")
                expect(page.locator("#human-input-text")).to_have_value(draft)
                if (data_dir / "workflow-output" / run_id / "最终稿.md").exists():
                    raise RuntimeError("等待人工输入期间不应提前生成最终稿文件")
                _, waiting = json_request(base, f"/api/run-replay/{run_id}")
                states = {step["step_id"]: step["status"] for step in waiting.get("steps", [])}
                if waiting.get("status") != "awaiting_input" or states != {
                    "draft": "succeeded",
                    "human_input_1": "awaiting_input",
                    "final_file": "pending",
                }:
                    raise RuntimeError(f"等待状态或步骤状态不符：{waiting.get('status')}，{states}")
                page.close()
                stop_app(process)

                process, base = start_app(data_dir, environment)
                page = browser.new_page()
                watch_browser(page, browser_errors)
                page.goto(base + "/run-replay", wait_until="networkidle")
                run_card = page.locator("#runs-list .rt-card").filter(has_text=run_id)
                expect(run_card).to_contain_text("状态：等待填写")
                continue_link = run_card.get_by_role("link", name="填写并继续")
                expect(continue_link).to_be_visible()
                continue_link.click()
                expect(page).to_have_url(f"{base}/run-replay/{run_id}")
                expect(page.locator("#human-input-panel")).to_be_visible()
                expect(page.locator("#human-input-text")).to_have_value(draft)
                if (data_dir / "workflow-output" / run_id / "最终稿.md").exists():
                    raise RuntimeError("重启恢复等待后不应提前生成最终稿文件")

                page.locator("#human-input-text").fill(text)
                page.locator("#human-input-submit").click()
                page.wait_for_function(
                    "() => document.querySelector('#run-status')?.dataset.status === 'succeeded'",
                    timeout=20_000,
                )
                expect(page.locator("#human-input-panel")).to_be_hidden()
                _, completed = json_request(base, f"/api/run-replay/{run_id}")
                if completed.get("status") != "succeeded":
                    raise RuntimeError(f"提交正文后工作流没有成功完成：{completed.get('status')}")
                states = {step["step_id"]: step["status"] for step in completed.get("steps", [])}
                expected_states = {
                    "draft": "succeeded",
                    "human_input_1": "succeeded",
                    "final_file": "succeeded",
                }
                if states != expected_states:
                    raise RuntimeError(f"提交后步骤状态不符：{states}")
                completed_input = completed.get("human_input")
                if (
                    not isinstance(completed_input, dict)
                    or completed_input.get("status") != "submitted"
                    or completed_input.get("value", completed_input.get("text")) != text
                ):
                    raise RuntimeError(f"运行详情没有展示已提交的人工输入：{completed_input}")
                steps = {step["step_id"]: step for step in completed.get("steps", [])}
                if steps["human_input_1"].get("output") != text:
                    raise RuntimeError("人工输入步骤的运行记录没有保留提交正文")
                final_output = steps["final_file"].get("output")
                if not isinstance(final_output, dict) or final_output.get("content") != text:
                    raise RuntimeError("最终文件步骤的运行记录没有保留最终正文")
                recorded_steps = page.locator("#run-steps").text_content() or ""
                if text not in recorded_steps:
                    raise RuntimeError("运行详情页面没有展示人工输入正文")
                record_path = data_dir / "run-replay" / f"{run_id}.json"
                record = json.loads(record_path.read_text(encoding="utf-8"))
                submitted_inputs = record.get("human_inputs")
                if (
                    not isinstance(submitted_inputs, list)
                    or len(submitted_inputs) != 1
                    or submitted_inputs[0].get("step_id") != "human_input_1"
                    or submitted_inputs[0].get("text") != text
                ):
                    raise RuntimeError(f"持久化运行记录没有保存人工输入：{submitted_inputs}")
                output = data_dir / "workflow-output" / run_id / "最终稿.md"
                if not output.is_file() or output.read_text(encoding="utf-8") != text:
                    raise RuntimeError("最终稿文件缺失或内容与提交正文不符")

                page.goto(base + "/run-replay", wait_until="networkidle")
                completed_card = page.locator("#runs-list .rt-card").filter(has_text=run_id)
                expect(completed_card).to_contain_text("状态：成功")
                if browser_errors:
                    raise RuntimeError(f"浏览器出现错误：{browser_errors}")
                print(
                    f"通过：真实编辑器创建并运行 {run_id}，应用重启后从运行记录提交正文，"
                    "详情、记录与最终稿.md 均显示修改后内容；浏览器无 console.error、pageerror 或 HTTP 5xx。"
                )
                return 0
            finally:
                if not page.is_closed():
                    page.close()
                stop_app(process)
                browser.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"人工输入工作流冒烟验证失败：{error}") from error
