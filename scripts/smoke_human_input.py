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
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    scratch = ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="human-input-smoke-", dir=scratch) as temporary:
        data_dir = Path(temporary) / "workspace"
        definition = {
            "schema_version": 1,
            "id": "human-input-smoke",
            "name": "人工输入冒烟验证",
            "description": "验证等待人工补充内容后继续执行。",
            "source_run_id": "human-input-smoke-source",
            "max_concurrency": 1,
            "tasks": [
                {"id": "draft", "payload": {"operation": "copy", "input": "待补充的初稿。"}},
                {
                    "id": "human_input",
                    "depends_on": ["draft"],
                    "payload": {
                        "type": "human_input",
                        "prompt": "请提交补充后的正文。",
                        "default_from_previous": True,
                    },
                },
                {
                    "id": "final_file",
                    "depends_on": ["human_input"],
                    "payload": {"operation": "write_file", "filename": "最终稿.md"},
                },
            ],
        }
        process, base = start_app(data_dir, environment)
        try:
            status, created = json_request(base, "/api/run-workflows", {"workflow": definition})
            if status != 201 or created.get("workflow", {}).get("id") != definition["id"]:
                raise RuntimeError(f"应用没有创建工作流：{created}")
            status, started = json_request(
                base, f"/api/run-workflows/{definition['id']}/runs", {"values": {}}
            )
            if status != 202 or not started.get("run_id"):
                raise RuntimeError(f"应用没有启动工作流：{started}")
            run_id = started["run_id"]
            progress_url = started["progress_url"]
            waiting = wait_for_input(base, progress_url)
            states = {step["step_id"]: step["status"] for step in waiting.get("steps", [])}
            if waiting.get("status") != "awaiting_input" or states != {
                "draft": "succeeded",
                "human_input": "awaiting_input",
                "final_file": "pending",
            }:
                raise RuntimeError(f"等待状态或步骤状态不符：{waiting.get('status')}，{states}")
            if (data_dir / "workflow-output" / run_id / "最终稿.md").exists():
                raise RuntimeError("等待人工输入期间不应提前生成最终稿文件")
        finally:
            stop_app(process)

        process, base = start_app(data_dir, environment)
        try:
            _, restored = json_request(base, f"/api/run-replay/{run_id}")
            if restored.get("status") != "awaiting_input":
                raise RuntimeError(f"重启后没有恢复等待状态：{restored.get('status')}")
            human_input = restored.get("human_input")
            if (
                not isinstance(human_input, dict)
                or human_input.get("status") != "pending"
                or human_input.get("step_id") != "human_input"
                or human_input.get("default_value") != "待补充的初稿。"
            ):
                raise RuntimeError(f"重启后人工输入表单没有恢复：{human_input}")
            text = "补充内容：已完成访谈，并确认下周交付范围。"
            _, completed = json_request(
                base, f"/api/run-replay/{run_id}/human-input", {"text": text}
            )
            if completed.get("status") != "succeeded":
                raise RuntimeError(f"提交正文后工作流没有成功完成：{completed.get('status')}")
            states = {step["step_id"]: step["status"] for step in completed.get("steps", [])}
            if states != {"draft": "succeeded", "human_input": "succeeded", "final_file": "succeeded"}:
                raise RuntimeError(f"提交后步骤状态不符：{states}")
            output = data_dir / "workflow-output" / run_id / "最终稿.md"
            if not output.is_file() or output.read_text(encoding="utf-8") != text:
                raise RuntimeError("最终稿文件缺失或内容与提交正文不符")
            print(f"通过：应用创建并运行 {run_id}，重启后提交正文并生成最终稿.md。")
            return 0
        finally:
            stop_app(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"人工输入工作流冒烟验证失败：{error}") from error
