#!/usr/bin/env python3
"""Exercise resuming a failed saved workflow through the real CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PREPARED_TEXT = "Prepared payload"
FILE_NAME = "report.txt"
COMPLETION_SUFFIX = " [completed]"


def run_cli(
    environment: dict[str, str],
    workspace: Path,
    *arguments: str,
    captured_output: list[str] | None = None,
    input_text: str | None = None,
) -> dict[str, Any]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        input=input_text,
    )
    if result.returncode:
        raise RuntimeError(
            f"CLI failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    if captured_output is not None:
        captured_output.append(result.stdout + result.stderr)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error


def _steps_by_id(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["step_id"]: step for step in run.get("steps", [])}


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(
        prefix="task-resume-smoke-", dir=temporary_root
    ) as temporary:
        workspace = Path(temporary)
        workflow_path = workspace / "workflow.json"
        runs = workspace / "runs"
        artifacts = workspace / "artifacts"
        workflow = {
            "schema_version": 1,
            "id": "task-resume-smoke",
            "tasks": [
                {
                    "id": "prepare",
                    "payload": {"operation": "copy", "input": PREPARED_TEXT},
                },
                {
                    "id": "write_report",
                    "depends_on": ["prepare"],
                    "payload": {"operation": "write_file", "filename": FILE_NAME},
                },
                {
                    "id": "finish",
                    "depends_on": ["write_report"],
                    "payload": {
                        "operation": "append",
                        "suffix": COMPLETION_SUFFIX,
                    },
                },
            ],
        }
        workflow_path.write_text(
            json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        blocker = workspace / "workflow-output"
        blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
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
        record_path = runs / f"{run_id}.json"
        initial_record = json.loads(record_path.read_text(encoding="utf-8"))
        initial = run_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )
        initial_steps = _steps_by_id(initial)
        prepare_ref = initial_record["steps"]["prepare"].get("output_ref")

        if created.get("status") != "failed" or initial.get("status") != "failed":
            raise RuntimeError("The blocked workflow did not persist a failed run")
        if (
            initial_steps.get("prepare", {}).get("status") != "succeeded"
            or not prepare_ref
        ):
            raise RuntimeError("The prepare step did not persist its successful output")
        if initial_steps.get("write_report", {}).get("status") != "failed":
            raise RuntimeError("The blocked write_report step was not recorded as failed")
        if initial_steps.get("finish", {}).get("status") != "skipped":
            raise RuntimeError("The dependent finish step was not skipped after failure")

        blocker.unlink()
        resume_output: list[str] = []
        resumed = run_cli(
            environment,
            workspace,
            "run-replay",
            "resume",
            run_id,
            *stores,
            captured_output=resume_output,
            input_text="yes\n",
        )
        final = run_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )
        final_record = json.loads(record_path.read_text(encoding="utf-8"))
        final_steps = _steps_by_id(final)
        report_path = workspace / "workflow-output" / run_id / FILE_NAME

        if resumed.get("status") != "succeeded" or resumed.get("run_id") != run_id:
            raise RuntimeError(f"Resume did not complete the original run: {resumed!r}")
        if final.get("status") != "succeeded" or final_record.get("status") != "succeeded":
            raise RuntimeError("The resumed status was not persisted as succeeded")
        if final_record["steps"]["prepare"].get("output_ref") != prepare_ref:
            raise RuntimeError("Resume did not preserve the successful prepare artifact")
        initial_outcomes = {
            outcome["task_id"]: outcome
            for outcome in initial_record.get("outcomes", {}).get("outcomes", [])
        }
        final_outcomes = {
            outcome["task_id"]: outcome
            for outcome in final_record.get("outcomes", {}).get("outcomes", [])
        }
        if (
            final_outcomes.get("prepare", {}).get("attempts")
            != initial_outcomes.get("prepare", {}).get("attempts")
        ):
            raise RuntimeError("Resume re-executed the already successful prepare step")
        progress_output = "".join(resume_output)
        if "确认重试上述失败步骤并继续？[y/N]" not in progress_output:
            raise RuntimeError("Resume CLI did not request explicit confirmation")
        for step_id in ("write_report", "finish"):
            progress_line = f"恢复进度：步骤 {step_id}，状态：成功"
            if progress_line not in progress_output:
                raise RuntimeError(
                    f"Resume CLI did not report Chinese success progress for {step_id}"
                )
        final_statuses = [
            final_steps[step_id]["status"]
            for step_id in ("prepare", "write_report", "finish")
        ]
        if final_statuses != ["succeeded", "succeeded", "succeeded"]:
            raise RuntimeError("Resume did not complete every workflow step")
        expected_output = (
            json.dumps(
                {
                    "content": PREPARED_TEXT,
                    "filename": FILE_NAME,
                    "path": str(report_path),
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + COMPLETION_SUFFIX
        )
        if final_steps["finish"].get("output") != expected_output:
            raise RuntimeError(
                f"Unexpected resumed final output: {final_steps['finish'].get('output')!r}"
            )
        if not report_path.is_file() or report_path.read_text(encoding="utf-8") != PREPARED_TEXT:
            raise RuntimeError("The resumed write_report step did not produce its file")

    print(
        "Passed: run-replay resume reused the successful step, completed the failed "
        "workflow, and persisted the result."
    )
    print(f"Run ID: {run_id}")
    print(f"Final output: {expected_output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Task resume smoke failed: {error}") from error
