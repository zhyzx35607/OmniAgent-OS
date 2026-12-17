#!/usr/bin/env python3
"""Exercise retrying a failed workflow step into a linked run."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {
    "schema_version": 1,
    "id": "smoke-retry-failed-step",
    "objective": "Retry only the failed step and retain successful artifacts",
    "tasks": [
        {
            "id": "prepare",
            "payload": {
                "operation": "write_file",
                "filename": "prepared.txt",
                "input": "Prepared once before approval.",
            },
        },
        {
            "id": "review",
            "depends_on": ["prepare"],
            "payload": {
                "type": "approval",
                "prompt": "Approve publishing the prepared result.",
            },
        },
        {
            "id": "publish",
            "depends_on": ["review"],
            "payload": {
                "operation": "write_file",
                "filename": "result.txt",
                "input": "Published after approval.",
            },
        },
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


def request(base: str, path: str, payload: object | None = None) -> tuple[bytes, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.read(), response.headers.get("content-type", "")
    except HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise RuntimeError(f"{path} returned HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Cannot access {path}: {error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict[str, Any]:
    body, content_type = request(base, path, payload)
    if "json" not in content_type:
        raise RuntimeError(f"{path} did not return JSON: {content_type}")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise RuntimeError(f"{path} did not return a JSON object")
    run = value.get("run", value)
    if not isinstance(run, dict):
        raise RuntimeError(f"{path} did not return a run object")
    return run


def start_server(data_dir: Path, working_directory: Path, environment: dict[str, str]):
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
        cwd=working_directory,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        raise RuntimeError(f"Local application failed to start: {line.strip()}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def stop_server(process: subprocess.Popen[str]) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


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
        prefix="retry-failed-step-smoke-", dir=temporary_root
    ) as temporary:
        working_directory = Path(temporary)
        workflow_path = working_directory / "workflow.json"
        workflow_path.write_text(
            json.dumps(WORKFLOW, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        data_dir = working_directory / "workspace"
        runs = data_dir / "run-replay"
        artifacts = data_dir / "run-replay-artifacts"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        created = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        source_id = created.get("run_id")
        if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{32}", source_id):
            raise RuntimeError(f"CLI returned an invalid source run ID: {source_id!r}")
        if created.get("status") != "awaiting_approval":
            raise RuntimeError(f"Source run did not pause for approval: {created!r}")

        source_path = runs / f"{source_id}.json"
        if not source_path.is_file():
            raise RuntimeError(f"Source run record was not saved: {source_path}")
        source_before = json.loads(source_path.read_text(encoding="utf-8"))
        prepared_ref = source_before["steps"]["prepare"].get("output_ref")
        if not prepared_ref:
            raise RuntimeError("Successful prepare step is missing its artifact reference")

        expected_output = working_directory / "workflow-output" / source_id / "result.txt"
        expected_output.parent.mkdir(parents=True, exist_ok=True)
        expected_output.mkdir()

        process, base = start_server(data_dir, working_directory, environment)
        try:
            pending = json_request(base, f"/api/run-replay/{source_id}")
            if pending.get("status") != "awaiting_approval":
                raise RuntimeError(f"Source run is not awaiting approval: {pending!r}")
            approved = json_request(
                base,
                f"/api/run-replay/{source_id}/approval",
                {"decision": "approve", "comment": "Approved for smoke test."},
            )
            if approved.get("status") != "failed":
                raise RuntimeError(f"Blocked publish step did not fail: {approved!r}")
            failed_steps = {step["step_id"]: step for step in approved.get("steps", [])}
            if failed_steps.get("prepare", {}).get("status") != "succeeded":
                raise RuntimeError(f"Prepare step was not preserved: {failed_steps!r}")
            if failed_steps.get("review", {}).get("status") != "succeeded":
                raise RuntimeError(f"Approval step did not complete: {failed_steps!r}")
            if failed_steps.get("publish", {}).get("status") != "failed":
                raise RuntimeError(f"Publish step did not fail: {failed_steps!r}")

            source_before_retry = source_path.read_bytes()
            expected_output.rmdir()
            retried = run_cli_json(
                environment,
                working_directory,
                "run-replay",
                "retry-failed",
                source_id,
                "--yes",
                "--format",
                "json",
                *stores,
            )
            retry_id = retried.get("run_id")
            if not isinstance(retry_id, str) or not re.fullmatch(r"[a-f0-9]{32}", retry_id):
                raise RuntimeError(f"CLI returned an invalid retry run ID: {retry_id!r}")
            if retry_id == source_id:
                raise RuntimeError("Retry reused the source run ID")

            retry_path = runs / f"{retry_id}.json"
            if not retry_path.is_file():
                raise RuntimeError(f"Retry run record was not saved: {retry_path}")
            retry_record = json.loads(retry_path.read_text(encoding="utf-8"))
            if source_path.read_bytes() != source_before_retry:
                raise RuntimeError("Retry modified the original failed run record")
            if retry_record.get("source_run_id") != source_id:
                raise RuntimeError(f"Retry record is not linked to its source: {retry_record!r}")
            if retry_record.get("status") != "succeeded":
                raise RuntimeError(f"Retry run did not succeed: {retry_record.get('status')!r}")
            if retry_record.get("executed_steps") != ["publish"]:
                raise RuntimeError(
                    f"Retry executed unexpected steps: {retry_record.get('executed_steps')!r}"
                )
            if retry_record.get("steps", {}).get("prepare", {}).get("output_ref") != prepared_ref:
                raise RuntimeError("Retry did not reuse the successful prepare artifact")

            retry_output = working_directory / "workflow-output" / retry_id / "result.txt"
            if not retry_output.is_file():
                raise RuntimeError(
                    f"Retry output was not written under its own run ID: {retry_output}"
                )
            if retry_output.read_text(encoding="utf-8") != "Published after approval.":
                raise RuntimeError("Retry output content did not match the workflow")
            if (working_directory / "workflow-output" / source_id / "result.txt").exists():
                raise RuntimeError("Failed source run unexpectedly has a publish output")

            source = run_cli_json(
                environment, working_directory, "run-replay", "show", source_id, *stores
            )
            retry = run_cli_json(
                environment, working_directory, "run-replay", "show", retry_id, *stores
            )
            if source.get("status") != "failed" or retry.get("status") != "succeeded":
                raise RuntimeError("show did not report the expected source and retry statuses")
            if retry.get("linked_runs", {}).get("source_run_id") != source_id:
                raise RuntimeError(
                    f"Retry show is missing its source link: {retry.get('linked_runs')!r}"
                )
            if retry.get("executed_steps") != ["publish"]:
                raise RuntimeError(f"Retry show lists unexpected executed steps: {retry!r}")
            source_steps = {step["step_id"]: step for step in source.get("steps", [])}
            retry_steps = {step["step_id"]: step for step in retry.get("steps", [])}
            if (
                source_steps.get("prepare", {}).get("output_artifact")
                != retry_steps.get("prepare", {}).get("output_artifact")
            ):
                raise RuntimeError("show does not expose the reused prepare artifact reference")
            if retry_steps.get("publish", {}).get("status") != "succeeded":
                raise RuntimeError("show does not report the retried publish step as successful")

            linked_ids = source.get("linked_runs", {}).get("retry_run_ids", [])
            if retry_id not in linked_ids:
                raise RuntimeError(f"Source show is missing the linked retry: {linked_ids!r}")
            history = json.loads(
                run_cli(
                    environment,
                    working_directory,
                    "run-replay",
                    "history",
                    "--runs",
                    str(runs),
                    "--format",
                    "json",
                ).stdout
            )
            history_by_id = {row["run_id"]: row for row in history}
            if history_by_id.get(source_id, {}).get("status") != "failed":
                raise RuntimeError("History does not retain the failed source record")
            if history_by_id.get(retry_id, {}).get("status") != "succeeded":
                raise RuntimeError("History does not include the successful retry record")
            if history_by_id[retry_id].get("source_run_id") != source_id:
                raise RuntimeError("History does not link the retry to its failed source")

            print(
                f"Passed: failed run {source_id} stayed unchanged; retry {retry_id} "
                "reused prepare and succeeded."
            )
            return 0
        finally:
            stop_server(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Retry failed step smoke failed: {error}") from error
