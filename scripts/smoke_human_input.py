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
    deadline = time.monotonic() + 10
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
        output = output or "10 秒内没有收到启动输出"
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


def main() -> int:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "浏览器冒烟需要 Playwright。请运行 `python3 -m pip install -e '.[browser]'`，"
            "并将 PLAYWRIGHT_BROWSERS_PATH 指向已有的 Chromium。"
        ) from error

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment["TMPDIR"] = str(temporary_root.resolve())
    with tempfile.TemporaryDirectory(
        prefix="human-input-smoke-", dir=temporary_root
    ) as temporary:
        data_dir = Path(temporary) / "workspace"
        template_path = ROOT / "examples" / "human_input" / "local-human-input-template.json"
        template = json.loads(template_path.read_text(encoding="utf-8"))
        definition = template["workflow"]
        definition["tasks"] = [
            task for task in definition["tasks"] if task.get("id") != "human_input"
        ]
        final_task = next(task for task in definition["tasks"] if task.get("id") == "final_file")
        final_task["depends_on"] = ["draft"]
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Error as error:
                raise RuntimeError(
                    "浏览器冒烟需要已安装的 Chromium。请确认 PLAYWRIGHT_BROWSERS_PATH "
                    "指向可用浏览器缓存；脚本不会下载浏览器。"
                ) from error

            browser_errors: list[str] = []

            def track_browser_errors(page) -> None:
                page.on("console", lambda message: browser_errors.append(
                    f"console.error: {message.text}"
                ) if message.type == "error" else None)
                page.on("pageerror", lambda error: browser_errors.append(f"pageerror: {error}"))
                page.on("response", lambda response: browser_errors.append(
                    f"HTTP {response.status}: {response.url}"
                ) if response.status >= 500 else None)

            try:
                page = browser.new_page()
                page.set_default_timeout(10000)
                track_browser_errors(page)
                process, base = start_app(data_dir, environment)
                try:
                    status, created = json_request(
                        base, "/api/run-workflows", {"workflow": definition}
                    )
                    if status != 201 or created.get("workflow", {}).get("id") != definition["id"]:
                        raise RuntimeError(f"应用没有创建工作流：{created}")

                    page.goto(f"{base}/run-workflows/{definition['id']}")
                    page.locator("#editor-human-input-after").select_option("draft")
                    page.locator("#editor-human-input-add").click()
                    tasks = json.loads(page.locator("#editor-tasks").input_value())
                    human_input_tasks = [
                        task
                        for task in tasks
                        if task.get("payload", {}).get("type") == "human_input"
                    ]
                    if len(human_input_tasks) != 1:
                        raise RuntimeError(f"编辑器没有插入唯一人工输入步骤：{tasks}")
                    human_input_step_id = human_input_tasks[0].get("id")
                    if not human_input_step_id:
                        raise RuntimeError("编辑器插入的人工输入步骤没有编号")
                    if [task.get("id") for task in tasks] != [
                        "draft",
                        human_input_step_id,
                        "final_file",
                    ] or tasks[-1].get("depends_on") != [human_input_step_id]:
                        raise RuntimeError(f"编辑器插入后的步骤顺序或依赖关系不符：{tasks}")

                    page.locator("#editor-save").click()
                    page.locator("#editor-message").filter(has_text="工作流已保存。").wait_for()
                    page.locator("#execute-submit").click()
                    page.wait_for_url("**/run-replay/*")
                    run_id = page.url.rstrip("/").rsplit("/", 1)[-1]

                    progress_url = f"/api/run-workflows/runs/{run_id}/progress"
                    waiting = wait_for_input(base, progress_url)
                    states = {
                        step["step_id"]: step["status"] for step in waiting.get("steps", [])
                    }
                    if waiting.get("status") != "awaiting_input" or states != {
                        "draft": "succeeded",
                        human_input_step_id: "awaiting_input",
                        "final_file": "pending",
                    }:
                        raise RuntimeError(
                            f"等待状态或步骤状态不符：{waiting.get('status')}，{states}"
                        )
                    if (data_dir / "workflow-output" / run_id / "最终稿.md").exists():
                        raise RuntimeError("等待人工输入期间不应提前生成最终稿文件")
                    _, runs = json_request(base, "/api/run-workflows/runs")
                    summary = next(
                        (item for item in runs.get("runs", []) if item.get("run_id") == run_id),
                        None,
                    )
                    if not isinstance(summary, dict) or summary.get("status") != "awaiting_input":
                        raise RuntimeError(f"运行列表没有显示待填写运行：{summary}")
                finally:
                    page.goto("about:blank")
                    stop_app(process)

                process, base = start_app(data_dir, environment)
                try:
                    _, restored = json_request(base, f"/api/run-replay/{run_id}")
                    if restored.get("status") != "awaiting_input":
                        raise RuntimeError(f"重启后没有恢复等待状态：{restored.get('status')}")
                    human_input = restored.get("human_input")
                    expected_default_text = (
                        "项目进展：本周完成用户访谈，整理出三个主要需求。"
                        "下一步计划继续确认交付范围。"
                    )
                    if (
                        not isinstance(human_input, dict)
                        or human_input.get("status") != "pending"
                        or human_input.get("step_id") != human_input_step_id
                        or human_input.get("default_text", human_input.get("default_value"))
                        != expected_default_text
                    ):
                        raise RuntimeError(f"重启后人工输入表单没有恢复：{human_input}")

                    page.goto(f"{base}/run-replay/{run_id}")
                    page.locator("#human-input-panel").wait_for(state="visible")
                    input_field = page.locator("#human-input-text")
                    if input_field.input_value() != human_input["default_text"]:
                        raise RuntimeError("重启后详情页没有显示上一步输出作为默认正文")
                    text = "补充内容：已完成访谈，并确认下周交付范围。"
                    input_field.fill(text)
                    page.locator("#human-input-submit").click()
                    page.locator("#run-status").filter(has_text="已完成").wait_for()
                    page.locator("#human-input-panel").wait_for(state="hidden")
                    recorded_text = page.locator("#run-steps").get_by_text(text, exact=True)
                    recorded_text.first.wait_for()
                    if recorded_text.count() != 2:
                        raise RuntimeError("运行详情没有同时展示人工输入和最终文件正文")

                    _, completed = json_request(base, f"/api/run-replay/{run_id}")
                    if completed.get("status") != "succeeded":
                        raise RuntimeError(
                            f"提交正文后工作流没有成功完成：{completed.get('status')}"
                        )
                    states = {
                        step["step_id"]: step["status"] for step in completed.get("steps", [])
                    }
                    expected_states = {
                        "draft": "succeeded",
                        human_input_step_id: "succeeded",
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
                    if steps[human_input_step_id].get("output") != text:
                        raise RuntimeError("人工输入步骤的运行记录没有保留提交正文")
                    final_output = steps["final_file"].get("output")
                    if not isinstance(final_output, dict) or final_output.get("content") != text:
                        raise RuntimeError("最终文件步骤的运行记录没有保留最终正文")
                    record_path = data_dir / "run-replay" / f"{run_id}.json"
                    record = json.loads(record_path.read_text(encoding="utf-8"))
                    submitted_inputs = record.get("human_inputs")
                    if (
                        not isinstance(submitted_inputs, list)
                        or len(submitted_inputs) != 1
                        or submitted_inputs[0].get("step_id") != human_input_step_id
                        or submitted_inputs[0].get("text") != text
                    ):
                        raise RuntimeError(f"持久化运行记录没有保存人工输入：{submitted_inputs}")
                    output = data_dir / "workflow-output" / run_id / "最终稿.md"
                    if not output.is_file() or output.read_text(encoding="utf-8") != text:
                        raise RuntimeError("最终稿文件缺失或内容与提交正文不符")
                    if browser_errors:
                        raise RuntimeError(
                            "浏览器出现错误：" + "；".join(browser_errors)
                        )
                    print(
                        f"通过：编辑器创建并运行 {run_id}，重启后从详情页提交正文；"
                        "运行记录完整且最终稿.md 内容匹配（无前端异常或 HTTP 5xx）。"
                    )
                    return 0
                finally:
                    stop_app(process)
            finally:
                browser.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"人工输入工作流冒烟验证失败：{error}") from error
