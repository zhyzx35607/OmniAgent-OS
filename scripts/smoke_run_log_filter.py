#!/usr/bin/env python3
"""通过真实工作区应用验证运行日志筛选和错误上下文复制。"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEFORE_STEP = "before"
ERROR_STEP = "blocked"
AFTER_STEP = "after"
UNIQUE_KEYWORD = "run-log-filter-smoke-cedar-928"
MISSING_CAPABILITY = "smoke-only-unavailable-capability"
EXPECTED_ERROR = f"missing capabilities: {MISSING_CAPABILITY}"
COPY_FEEDBACK = "已复制错误步骤及原始日志中的前后相邻步骤。"


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["TMPDIR"] = str(_temporary_root().resolve())
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        environment.pop(key, None)
    return environment


def _temporary_root() -> Path:
    return Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()


def _run_cli(arguments: list[str], environment: dict[str, str], cwd: Path) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令失败（退出码 {completed.returncode}）：{shlex.join(command)}\n"
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    return completed.stdout


def _create_run(environment: dict[str, str], data_dir: Path, temporary_dir: Path) -> str:
    workflow = {
        "schema_version": 1,
        "id": "run-log-filter-smoke",
        "name": "运行日志筛选冒烟",
        "max_concurrency": 1,
        "tasks": [
            {
                "id": BEFORE_STEP,
                "payload": {"operation": "copy", "input": UNIQUE_KEYWORD},
            },
            {
                "id": ERROR_STEP,
                "depends_on": [BEFORE_STEP],
                "required_capabilities": [MISSING_CAPABILITY],
                "payload": {"operation": "copy", "input": "unreachable"},
            },
            {
                "id": AFTER_STEP,
                "depends_on": [ERROR_STEP],
                "payload": {
                    "operation": "copy",
                    "input": "after the failure",
                    "condition": {"task": ERROR_STEP, "state": "failed"},
                },
            },
        ],
    }
    workflow_path = temporary_dir / "workflow.json"
    workflow_path.write_text(
        json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    output = _run_cli(
        [
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            "--runs",
            str(data_dir / "run-replay"),
            "--artifacts",
            str(data_dir / "run-replay-artifacts"),
        ],
        environment,
        temporary_dir,
    )
    try:
        result = json.loads(output)
        run_id = result["run_id"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(f"CLI 创建运行时未返回预期 JSON：{output!r}") from error
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise RuntimeError(f"CLI 返回了无效的运行 ID：{run_id!r}")
    if result.get("status") != "failed":
        raise RuntimeError(f"冒烟工作流应因 {ERROR_STEP} 失败：{result.get('status')!r}")
    return run_id


def _start_app(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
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
        encoding="utf-8",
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
    _stop_app(process)
    raise RuntimeError(f"工作区应用未能启动：{output[-1000:]}")


def _stop_app(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _track_browser_errors(page, errors: list[str]) -> None:
    page.on(
        "console",
        lambda message: errors.append(f"console.error: {message.text}")
        if message.type == "error"
        else None,
    )
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))
    page.on(
        "response",
        lambda response: errors.append(f"HTTP {response.status}: {response.url}")
        if response.status >= 500
        else None,
    )


def _verify_page(page, context, base: str, run_id: str) -> None:
    page.set_default_timeout(10000)
    page.goto(f"{base}/run-replay/{run_id}", wait_until="domcontentloaded")
    page.locator("#run-logs-results .rt-run-log").first.wait_for()
    initial_steps = [
        card.inner_text()
        for card in page.locator("#run-logs-results .rt-run-log").all()
    ]
    if len(initial_steps) != 3 or any(
        step_id not in card
        for step_id, card in zip(
            (BEFORE_STEP, ERROR_STEP, AFTER_STEP), initial_steps, strict=True
        )
    ):
        raise AssertionError("详情页步骤日志没有保留原始时间顺序")

    page.locator("#run-log-level-filter").select_option("error")
    page.locator("#run-logs-submit").click()
    error_cards = page.locator('#run-logs-results .rt-run-log[data-level="error"]')
    error_cards.first.wait_for()
    if error_cards.count() != 1 or ERROR_STEP not in error_cards.first.inner_text():
        raise AssertionError("错误级别筛选未只显示预期的失败步骤")
    if page.locator("#run-logs-results .rt-run-log").count() != 1:
        raise AssertionError("错误级别筛选返回了额外步骤")

    page.locator("#run-log-level-filter").select_option("all")
    page.locator("#run-log-keyword-filter").fill(EXPECTED_ERROR)
    page.locator("#run-logs-submit").click()
    keyword_card = page.locator("#run-logs-results .rt-run-log").filter(
        has_text=EXPECTED_ERROR
    )
    keyword_card.wait_for()
    keyword_cards = page.locator("#run-logs-results .rt-run-log")
    if keyword_cards.count() != 1 or ERROR_STEP not in keyword_cards.first.inner_text():
        raise AssertionError("唯一关键词没有匹配到预期步骤")

    page.locator("#run-log-keyword-filter").fill("no-such-smoke-keyword-159")
    page.locator("#run-logs-submit").click()
    page.locator("#run-logs-empty").wait_for(state="visible")
    if "没有找到符合当前筛选条件的步骤日志" not in page.locator(
        "#run-logs-empty"
    ).inner_text():
        raise AssertionError("零结果筛选没有展示对应空状态")

    page.locator("#run-log-keyword-filter").fill("")
    page.locator("#run-logs-submit").click()
    error_card = page.locator('#run-logs-results .rt-run-log[data-level="error"]')
    error_card.wait_for()
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    error_card.get_by_role("button", name="复制错误及前后文").click()
    feedback = error_card.get_by_role("status")
    feedback.filter(has_text=COPY_FEEDBACK).wait_for()
    copied_text = page.evaluate("() => navigator.clipboard.readText()")
    for step_id in (BEFORE_STEP, ERROR_STEP, AFTER_STEP):
        if f"step_id：{step_id}" not in copied_text:
            raise AssertionError(f"复制的上下文缺少步骤 {step_id}")
    if f'error："{EXPECTED_ERROR}"' not in copied_text:
        raise AssertionError(f"复制的上下文缺少失败步骤的错误详情：{copied_text!r}")


def main() -> int:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "浏览器冒烟需要 Playwright。请运行 `python3 -m pip install -e '.[browser]'`，"
            "并将 PLAYWRIGHT_BROWSERS_PATH 指向已有的 Chromium。"
        ) from error

    temporary_root = _temporary_root()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()
    browser_errors: list[str] = []
    process = None
    with tempfile.TemporaryDirectory(
        prefix="run-log-filter-smoke-", dir=temporary_root
    ) as temporary:
        temporary_dir = Path(temporary)
        data_dir = temporary_dir / "workspace"
        data_dir.mkdir()
        run_id = _create_run(environment, data_dir, temporary_dir)

        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Error as error:
                raise RuntimeError(
                    "浏览器冒烟需要已安装的 Chromium。请确认 PLAYWRIGHT_BROWSERS_PATH "
                    "指向可用浏览器缓存；脚本不会下载浏览器。"
                ) from error
            context = browser.new_context()
            page = context.new_page()
            _track_browser_errors(page, browser_errors)
            try:
                process, base = _start_app(data_dir, environment)
                _verify_page(page, context, base, run_id)
            finally:
                try:
                    page.goto("about:blank")
                except Error:
                    pass
                if process is not None:
                    _stop_app(process)
                browser.close()

    if browser_errors:
        raise AssertionError("浏览器运行期间报告错误：\n" + "\n".join(browser_errors))
    print(
        "核验通过：错误级别筛选、唯一关键词、零结果空状态，"
        "以及错误步骤与前后相邻步骤的剪贴板上下文。"
    )
    print(f"临时运行记录已清理（目录位于 {temporary_root} 下）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
