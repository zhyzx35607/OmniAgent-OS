#!/usr/bin/env python3
"""通过正式 CLI 完成并检查一次多代理任务交接。"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OPERATION_ID = "handoff-smoke-1"
TASK_ID = "job-1"


def _resolve_cli(path: str | None) -> tuple[tuple[str, ...], str]:
    """Choose the installed entry point, with a source-tree fallback."""

    executable = shutil.which("omniagent-handoff", path=path)
    if executable is not None:
        return (executable,), f"已找到已安装的 omniagent-handoff 入口：{executable}"
    module_command = (sys.executable, "-m", "omniagent.handoff_journal.cli")
    return module_command, f"未找到 omniagent-handoff，回退到源码模块：{shlex.join(module_command)}"


def _require(condition: bool, details: object) -> None:
    """Raise an active check even when Python runs with optimization enabled."""

    if not condition:
        raise AssertionError(details)


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    cli_prefix, cli_description = _resolve_cli(environment.get("PATH", ""))
    print(cli_description)

    with tempfile.TemporaryDirectory(prefix="omniagent-handoff-") as temporary:
        journal = Path(temporary) / "handoffs.jsonl"

        def cli(*arguments: str) -> dict[str, object]:
            command = [
                *cli_prefix,
                "--journal",
                str(journal),
                *arguments,
            ]
            completed = subprocess.run(
                command,
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
                check=False,
            )
            display_command = shlex.join(command).replace(
                str(journal), "$TMPDIR/handoffs.jsonl"
            )
            print(f"$ {display_command}")
            _require(completed.returncode == 0, completed.stderr or completed.stdout)
            result = json.loads(completed.stdout)
            _require(result["operation"] == arguments[0], result)
            if arguments[0] != "inspect":
                _require(result["status"] == "ok", result)
            return result

        prepared = cli(
            "prepare",
            "--operation-id",
            OPERATION_ID,
            "--task-id",
            TASK_ID,
            "--from-agent",
            "agent-a",
            "--to-agent",
            "agent-b",
            "--expected-owner",
            "agent-a",
            "--manifest",
            '{"goal":"完成并验证报告"}',
        )
        prepared_state = prepared["state"]
        _require(prepared_state["owners"] == {TASK_ID: "agent-a"}, prepared_state)
        _require(set(prepared_state["pending"]) == {TASK_ID}, prepared_state)
        print("PASS：准备后所有者仍为 agent-a，交接待处理。")

        accepted = cli(
            "accept",
            "--operation-id",
            OPERATION_ID,
            "--task-id",
            TASK_ID,
            "--agent-id",
            "agent-b",
        )
        accepted_state = accepted["state"]
        _require(accepted_state["owners"] == {TASK_ID: "agent-a"}, accepted_state)
        _require(accepted_state["accepted"] == [OPERATION_ID], accepted_state)
        print("PASS：接收方已确认，提交前所有者仍为 agent-a。")

        committed = cli(
            "commit", "--operation-id", OPERATION_ID, "--task-id", TASK_ID
        )
        committed_state = committed["state"]
        _require(committed_state["owners"] == {TASK_ID: "agent-b"}, committed_state)
        _require(committed_state["pending"] == {}, committed_state)
        print("PASS：提交后所有者变为 agent-b，待处理交接已清除。")

        inspected = cli("inspect")
        inspected_state = inspected["state"]
        _require(inspected_state["owners"] == {TASK_ID: "agent-b"}, inspected_state)
        _require(inspected_state["pending"] == {}, inspected_state)
        _require(inspected_state["sequence"] == 3, inspected_state)
        print("PASS：新 CLI 进程重放日志后仍观察到已提交所有权。")

    print("任务交接冒烟通过。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"任务交接冒烟失败：{error}") from error
