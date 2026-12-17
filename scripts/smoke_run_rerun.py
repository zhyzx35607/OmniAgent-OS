#!/usr/bin/env python3
"""Exercise a failed run and its successful rerun through the local CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {
    "schema_version": 1,
    "id": "smoke-run-rerun",
    "objective": "Write a deterministic local output",
    "tasks": [
        {
            "id": "publish",
            "payload": {
                "operation": "write_file",
                "filename": "result.txt",
                "input": "Rerun succeeded without network.",
            },
        }
    ],
}


def run_cli(
    environment: dict[str, str], working_directory: Path, *arguments: str
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=working_directory,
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
    return result


def run_cli_json(
    environment: dict[str, str], working_directory: Path, *arguments: str
) -> dict[str, Any]:
    result = run_cli(environment, working_directory, *arguments)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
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

    with tempfile.TemporaryDirectory(prefix="run-rerun-smoke-", dir=temporary_root) as temp:
        temporary_path = Path(temp)
        workflow_path = temporary_path / "workflow.json"
        workflow_path.write_text(
            json.dumps(WORKFLOW, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        runs = temporary_path / "runs"
        artifacts = temporary_path / "artifacts"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        output_blocker = temporary_path / "workflow-output"
        output_blocker.write_text("block output directory", encoding="utf-8")
        source_summary = run_cli_json(
            environment,
            temporary_path,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        source_id = source_summary["run_id"]
        assert source_summary["status"] == "failed", source_summary
        source_path = runs / f"{source_id}.json"
        assert source_path.is_file(), source_path

        source = run_cli_json(
            environment, temporary_path, "run-replay", "show", source_id, *stores
        )
        assert source["status"] == "failed", source
        assert source["source_run_id"] is None, source
        assert source["steps"][0]["status"] == "failed", source["steps"]

        output_blocker.unlink()
        rerun_result = run_cli(
            environment, temporary_path, "run-replay", "rerun", source_id, *stores
        )

        records = [
            json.loads(path.read_text(encoding="utf-8")) for path in runs.glob("*.json")
        ]
        rerun_record = next(
            record for record in records if record.get("source_run_id") == source_id
        )
        rerun_id = rerun_record["run_id"]
        rerun = run_cli_json(
            environment, temporary_path, "run-replay", "show", rerun_id, *stores
        )

        assert rerun_id != source_id
        assert rerun_record["status"] == rerun["status"] == "succeeded"
        assert rerun_record["source_run_id"] == rerun["source_run_id"] == source_id
        assert rerun["linked_runs"]["source_run_id"] == source_id, rerun["linked_runs"]
        assert source_path.is_file() and (runs / f"{rerun_id}.json").is_file()

        expected_output = temporary_path / "workflow-output" / rerun_id / "result.txt"
        assert rerun["已生成成果路径"] == [str(expected_output)], rerun["已生成成果路径"]
        assert expected_output.is_file(), expected_output
        assert expected_output.read_text(encoding="utf-8") == WORKFLOW["tasks"][0][
            "payload"
        ]["input"]
        assert not (temporary_path / "workflow-output" / source_id).exists()
        assert rerun_result.stdout.strip(), "rerun command returned no result"

    print(
        "Passed: failed run rerun via CLI into a distinct linked record with expected output."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Run rerun smoke failed: {error}") from error
