#!/usr/bin/env python3
"""验证当前 CLI 入口和持久化产物。"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _print_capture(command: list[str], completed: subprocess.CompletedProcess[str]) -> None:
    print(f"命令：{shlex.join(command)}")
    print(f"退出码：{completed.returncode}")
    for label, content in (("标准输出", completed.stdout), ("标准错误", completed.stderr)):
        print(f"--- {label} ---")
        sys.stdout.write(content)
        if content and not content.endswith("\n"):
            sys.stdout.write("\n")


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    temporary_root = temporary_root.resolve()
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(
        prefix="omniagent-current-ci-recovery-", dir=temporary_root
    ) as temporary_directory:
        workspace = Path(temporary_directory)
        trace_path = workspace / "trace.sqlite"
        scheduler_path = workspace / "scheduler.jsonl"
        artifacts_path = workspace / "artifacts"
        prompt = "确认当前 CI 恢复冒烟任务已完成。"
        command = [
            sys.executable,
            "-m",
            "omniagent.cli",
            "run",
            prompt,
            "--trace",
            str(trace_path),
            "--scheduler",
            str(scheduler_path),
            "--artifacts",
            str(artifacts_path),
            "--offline",
        ]
        completed = subprocess.run(
            command,
            cwd=workspace,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        _print_capture(command, completed)
        assert completed.returncode == 0, "CLI 命令执行失败"

        result = json.loads(completed.stdout)
        assert result["status"] == "completed", result
        assert result["provider"] == "mock", result
        assert result["request"] == prompt, result
        references = result["artifacts"]
        assert len(references) == 1, references

        sys.path.insert(0, str(ROOT / "src"))
        from omniagent.submission import open_artifact

        run_id = result["run_id"]
        artifact = open_artifact(
            references[0], artifacts_path, authorized_runs=[run_id]
        )
        expected = json.dumps(
            {"seed": 0, "response": prompt}, sort_keys=True
        ).encode("utf-8")
        assert result["output"].encode("utf-8") == expected, result["output"]
        assert artifact == expected, "持久化产物与 CLI 结果不一致"
        assert trace_path.is_file(), f"trace database was not created: {trace_path}"
        assert scheduler_path.is_file(), f"scheduler log was not created: {scheduler_path}"
        assert artifacts_path.is_dir(), f"artifact store was not created: {artifacts_path}"

        print(f"通过：运行 {run_id} 已完成，持久化产物与实际结果一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
