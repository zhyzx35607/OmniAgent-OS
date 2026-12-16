#!/usr/bin/env python3
"""Exercise failed-run inspection through the real run-replay CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT_CONTENT = "Generated before the dependent task failed.\n"
FAILURE_STEP = "unavailable_dependency"
MISSING_CAPABILITY = "smoke-only-unavailable-capability"


def run_cli(
    environment: dict[str, str], workspace: Path, *arguments: str
) -> dict[str, Any]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(
            f"CLI failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(
        prefix="failed-task-inspection-", dir=temporary_root
    ) as temporary:
        workspace = Path(temporary)
        workflow_path = workspace / "workflow.json"
        runs = workspace / "runs"
        artifacts = workspace / "artifacts"
        workflow = {
            "schema_version": 1,
            "id": "failed-task-inspection-smoke",
            "tasks": [
                {
                    "id": "write_report",
                    "payload": {
                        "operation": "write_file",
                        "filename": "report.txt",
                        "input": ARTIFACT_CONTENT,
                    },
                },
                {
                    "id": FAILURE_STEP,
                    "depends_on": ["write_report"],
                    "required_capabilities": [MISSING_CAPABILITY],
                    "payload": {"operation": "copy", "input": "unreachable"},
                },
            ],
        }
        workflow_path.write_text(
            json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        created = run_cli(
            environment,
            workspace,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        run_id = created["run_id"]
        shown = run_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )

        expected_error = f"missing capabilities: {MISSING_CAPABILITY}"
        expected_summary = f"步骤 {FAILURE_STEP} 失败：{expected_error}"
        expected_output = workspace / "workflow-output" / run_id / "report.txt"
        checks = {
            "create reported a failed run": created.get("status") == "failed",
            "show reported a failed run": shown.get("status") == "failed",
            "show identified the failed dependency step": shown.get("失败步骤")
            == [{"步骤ID": FAILURE_STEP, "状态": "失败", "错误": expected_error}],
            "show summarized the failure": shown.get("错误摘要") == expected_summary,
            "show returned the generated file path": shown.get("已生成成果路径")
            == [str(expected_output)],
        }
        for description, passed in checks.items():
            if not passed:
                raise RuntimeError(f"Failed-run inspection check failed: {description}\n{shown}")

        write_step = next(
            (step for step in shown.get("steps", []) if step.get("step_id") == "write_report"),
            None,
        )
        if write_step is None or write_step.get("status") != "succeeded":
            raise RuntimeError("The write_file step did not succeed before the dependent failure")

        opened_content = Path(shown["已生成成果路径"][0]).read_text(encoding="utf-8")
        if opened_content != ARTIFACT_CONTENT:
            raise RuntimeError(
                f"Generated file content mismatch: expected {ARTIFACT_CONTENT!r}, "
                f"got {opened_content!r}"
            )

    print(
        "Passed: run-replay create/show recorded a dependent capability failure, "
        "summarized it, and exposed the readable file produced beforehand."
    )
    print(f"Run ID: {run_id}")
    print(f"Failure summary: {expected_summary}")
    print(f"Opened generated file: {expected_output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Failed-task inspection smoke failed: {error}") from error
