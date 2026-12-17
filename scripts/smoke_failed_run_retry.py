#!/usr/bin/env python3
"""Exercise retrying a failed saved workflow run through the local CLI."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {
    "schema_version": 1,
    "id": "smoke-failed-run-retry",
    "objective": "Write a deterministic local output",
    "tasks": [
        {
            "id": "publish",
            "payload": {
                "operation": "write_file",
                "filename": "result.txt",
                "input": "Retry completed from the saved workflow input.",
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
        timeout=60,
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
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"CLI did not return a JSON object: {value!r}")
    return value


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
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

    with tempfile.TemporaryDirectory(
        prefix="failed-run-retry-smoke-", dir=temporary_root
    ) as temporary:
        working_directory = Path(temporary)
        workflow_path = working_directory / "workflow.json"
        workflow_path.write_text(
            json.dumps(WORKFLOW, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        runs = working_directory / "runs"
        artifacts = working_directory / "artifacts"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        output_blocker = working_directory / "workflow-output"
        output_blocker.write_text("block output directory", encoding="utf-8")
        source_summary = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        source_id = source_summary.get("run_id")
        if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{32}", source_id):
            raise RuntimeError(f"CLI returned an invalid source run ID: {source_id!r}")
        if source_summary.get("status") != "failed":
            raise RuntimeError(f"Output blocker did not fail the source run: {source_summary!r}")

        source_path = runs / f"{source_id}.json"
        if not source_path.is_file():
            raise RuntimeError(f"Source run record was not saved: {source_path}")
        source_bytes_before_retry = source_path.read_bytes()
        source_record = json.loads(source_bytes_before_retry)
        if source_record.get("kind") != "original" or source_record.get("source_run_id"):
            raise RuntimeError(f"Unexpected source run provenance: {source_record!r}")
        if source_record.get("status") != "failed":
            raise RuntimeError(f"Source record is not failed: {source_record!r}")
        failed_step = source_record.get("steps", {}).get("publish", {})
        if failed_step.get("status") != "failed":
            raise RuntimeError(f"Publish step did not fail: {failed_step!r}")

        source_before = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "show",
            source_id,
            *stores,
        )
        if source_before.get("status") != "failed":
            raise RuntimeError(f"CLI did not show the failed source run: {source_before!r}")
        if source_before.get("steps", [{}])[0].get("status") != "failed":
            raise RuntimeError(f"CLI did not show the failed publish step: {source_before!r}")

        output_blocker.unlink()
        retry_result = run_cli(
            environment,
            working_directory,
            "run-replay",
            "retry-failed",
            source_id,
            "--yes",
            *stores,
        )
        retry_id_match = re.search(r"新运行 ID：([a-f0-9]{32})", retry_result.stdout)
        if retry_id_match is None:
            raise RuntimeError(
                f"Retry command did not report a new run ID: {retry_result.stdout!r}"
            )
        retry_id = retry_id_match.group(1)
        if not isinstance(retry_id, str) or not re.fullmatch(r"[a-f0-9]{32}", retry_id):
            raise RuntimeError(f"CLI returned an invalid retry run ID: {retry_id!r}")
        if retry_id == source_id:
            raise RuntimeError("Retry reused the source run ID")
        if f"源运行 ID：{source_id}" not in retry_result.stdout:
            raise RuntimeError(
                f"Retry result did not identify its source run: {retry_result.stdout!r}"
            )
        if "新运行状态：成功（succeeded）" not in retry_result.stdout:
            raise RuntimeError(f"Retry run did not succeed: {retry_result.stdout!r}")

        retry_path = runs / f"{retry_id}.json"
        if not retry_path.is_file():
            raise RuntimeError(f"Retry run record was not saved: {retry_path}")
        retry_record = json.loads(retry_path.read_text(encoding="utf-8"))
        if retry_record.get("source_run_id") != source_id:
            raise RuntimeError(f"Retry run is not linked to its source: {retry_record!r}")
        if retry_record.get("kind") != "retry" or retry_record.get("status") != "succeeded":
            raise RuntimeError(f"Unexpected retry record: {retry_record!r}")
        if retry_record.get("executed_steps") != ["publish"]:
            raise RuntimeError(f"Retry did not execute the failed step: {retry_record!r}")

        source_after = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "show",
            source_id,
            *stores,
        )
        retry = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "show",
            retry_id,
            *stores,
        )
        if source_path.read_bytes() != source_bytes_before_retry:
            raise RuntimeError("Retry modified the source run record")
        if source_after.get("status") != "failed":
            raise RuntimeError(f"Source run changed after retry: {source_after!r}")
        if source_after.get("linked_runs", {}).get("retry_run_ids") != [retry_id]:
            raise RuntimeError(f"Source run does not link to the retry: {source_after!r}")
        if retry.get("status") != "succeeded":
            raise RuntimeError(f"CLI did not show the successful retry: {retry!r}")
        if retry.get("source_run_id") != source_id:
            raise RuntimeError(f"CLI did not show the retry source: {retry!r}")
        retry_steps = {step["step_id"]: step for step in retry.get("steps", [])}
        publish = retry_steps.get("publish", {})
        if publish.get("status") != "succeeded":
            raise RuntimeError(f"Publish did not succeed in the retry: {publish!r}")

        output_path = working_directory / "workflow-output" / retry_id / "result.txt"
        if not output_path.is_file():
            raise RuntimeError(f"Retry output file was not created: {output_path}")
        expected_content = WORKFLOW["tasks"][0]["payload"]["input"]
        actual_content = output_path.read_text(encoding="utf-8")
        if actual_content != expected_content:
            raise RuntimeError(f"Retry output content differed: {actual_content!r}")
        if publish.get("output", {}).get("content") != expected_content:
            raise RuntimeError(f"CLI did not show the expected retry output: {publish!r}")
        if not retry.get("linked_runs", {}).get("source_run_id") == source_id:
            raise RuntimeError(f"Retry detail does not link to its source: {retry!r}")

        source_error = source_before["steps"][0].get("error", "")
        print(
            f"Source run {source_id}: status=failed, publish=failed, error={source_error}"
        )
        print(
            f"Retry run {retry_id}: status=succeeded, publish=succeeded, "
            f"output={output_path}, content={actual_content!r}"
        )

    print("Passed: retry-failed preserved the failed source and created a linked successful run.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Failed run retry smoke failed: {error}") from error
