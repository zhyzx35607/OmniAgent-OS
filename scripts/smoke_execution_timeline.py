#!/usr/bin/env python3
"""Verify timeline Markdown export through the real run-replay CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "run-replay" / "workflow.json"
EXPECTED_STEPS = ("research", "draft", "publish")


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        environment.pop(name, None)
    return environment


def _run_cli(arguments: list[str], environment: dict[str, str]) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"CLI command failed ({completed.returncode}): {' '.join(command)}\n"
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    return completed.stdout


def main() -> int:
    environment = _environment()
    with tempfile.TemporaryDirectory(prefix="execution-timeline-smoke-") as temporary:
        directory = Path(temporary)
        runs = directory / "runs"
        artifacts = directory / "artifacts"
        stores = ["--runs", str(runs), "--artifacts", str(artifacts)]
        created = json.loads(
            _run_cli(["run-replay", "create", "--workflow", str(WORKFLOW), *stores], environment)
        )
        run_id = created.get("run_id")
        if created.get("status") != "succeeded" or not isinstance(run_id, str):
            raise RuntimeError("CLI did not create a successful workflow run")

        record_path = runs / f"{run_id}.json"
        original_record = record_path.read_bytes()
        report_path = directory / "timeline.md"
        _run_cli(
            [
                "run-replay",
                "export",
                run_id,
                *stores,
                "--format",
                "timeline-markdown",
                "--output",
                str(report_path),
            ],
            environment,
        )
        report = report_path.read_text(encoding="utf-8")
        if not report.startswith("# 运行时间线审阅报告"):
            raise RuntimeError("timeline export did not write a Markdown review report")
        if run_id not in report or "运行状态：成功（succeeded）" not in report:
            raise RuntimeError("timeline report is missing run identity or status")
        positions = []
        for order, step_id in enumerate(EXPECTED_STEPS, 1):
            row = f"| {order} | {step_id} | 1 | 成功（succeeded） |"
            position = report.find(row)
            if position < 0:
                raise RuntimeError(f"timeline report is missing expected attempt: {step_id}")
            positions.append(position)
        if positions != sorted(positions):
            raise RuntimeError("timeline report does not preserve execution start order")
        if "未记录" in report:
            raise RuntimeError("complete workflow timeline unexpectedly contains missing data")
        if record_path.read_bytes() != original_record:
            raise RuntimeError("timeline export modified the saved run record")

    print("execution timeline smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
