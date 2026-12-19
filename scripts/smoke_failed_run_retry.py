#!/usr/bin/env python3
"""Exercise retrying a failed saved workflow run through the local web API."""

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
import uuid
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {
    "schema_version": 1,
    "id": "smoke-failed-run-retry",
    "name": "失败运行重试冒烟工作流",
    "description": "验证失败的工作流运行可以通过 API 创建关联的成功重试。",
    "source_run_id": "failed-run-retry-smoke-source",
    "max_concurrency": 1,
    "tasks": [
        {
            "id": "prepare",
            "payload": {"operation": "copy", "input": "Placeholder content"},
        },
        {
            "id": "publish",
            "depends_on": ["prepare"],
            "payload": {
                "operation": "write_file",
                "filename": "result.txt",
            },
        }
    ],
    "input_fields": [
        {
            "task_id": "prepare",
            "name": "content",
            "label": "内容",
            "description": "本次运行要发布的内容。",
            "kind": "text",
            "required": True,
        }
    ],
}


def request(
    base: str, path: str, payload: object | None = None
) -> tuple[int, bytes, Any]:
    body = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else None
    )
    message = Request(
        base + path,
        data=body,
        headers={
            "Accept": "application/json, text/markdown",
            "Content-Type": "application/json",
        },
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.status, response.read(), response.headers
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} returned HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Cannot access {path}: {error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict[str, Any]:
    _, body, headers = request(base, path, payload)
    content_type = headers.get("Content-Type", "")
    if "json" not in content_type:
        raise RuntimeError(f"{path} did not return JSON: {content_type}")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise RuntimeError(f"{path} did not return a JSON object: {value!r}")
    return value


def start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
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
    output_lines: queue.Queue[str | None] = queue.Queue()

    def collect_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output_lines.put(line)
        output_lines.put(None)

    threading.Thread(target=collect_output, daemon=True).start()
    captured: list[str] = []
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and process.poll() is None:
        try:
            line = output_lines.get(timeout=min(0.1, deadline - time.monotonic()))
        except queue.Empty:
            continue
        if line is None:
            break
        captured.append(line)
        match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
        if match:
            return process, f"http://127.0.0.1:{match.group(1)}"

    detail = "".join(captured).strip()
    if process.poll() is None and not detail:
        detail = "No startup output received within 10 seconds"
    elif not detail:
        detail = f"Process exited with status {process.returncode}"
    stop_server(process)
    raise RuntimeError(f"Local web application failed to start: {detail[-1000:]}")


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for_run(base: str, progress_url: str, expected_status: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        progress = json_request(base, progress_url)
        run = progress.get("run")
        if not isinstance(run, dict):
            raise RuntimeError(f"{progress_url} did not return a wrapped run: {progress!r}")
        if run.get("status") != "running":
            if run.get("status") != expected_status:
                raise RuntimeError(
                    f"Workflow run status was {run.get('status')!r}, "
                    f"expected {expected_status!r}: {run!r}"
                )
            return run
        time.sleep(0.05)
    raise TimeoutError(f"Workflow did not reach {expected_status!r} within 30 seconds")


def steps_by_id(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    steps = run.get("steps")
    if not isinstance(steps, list):
        raise RuntimeError(f"Workflow run has no step list: {run!r}")
    result = {
        step.get("step_id"): step
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("step_id"), str)
    }
    if set(result) != {"prepare", "publish"}:
        raise RuntimeError(f"Workflow run steps were unexpected: {sorted(result)}")
    return result


def workflow_tasks_by_id(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    workflow = run.get("workflow")
    tasks = workflow.get("tasks") if isinstance(workflow, dict) else None
    if not isinstance(tasks, list):
        raise RuntimeError(f"Workflow run has no saved task definitions: {run!r}")
    result = {
        task.get("id"): task
        for task in tasks
        if isinstance(task, dict) and isinstance(task.get("id"), str)
    }
    if set(result) != {"prepare", "publish"}:
        raise RuntimeError(f"Workflow run tasks were unexpected: {sorted(result)}")
    return result


def validate_workflow(saved_workflow: object) -> dict[str, Any]:
    if not isinstance(saved_workflow, dict):
        raise RuntimeError(f"Workflow API did not return a workflow object: {saved_workflow!r}")
    if saved_workflow.get("id") != WORKFLOW["id"]:
        raise RuntimeError(f"Workflow API returned the wrong workflow: {saved_workflow!r}")
    for field in ("name", "description", "source_run_id"):
        if not isinstance(saved_workflow.get(field), str) or not saved_workflow[field].strip():
            raise RuntimeError(f"Workflow field {field!r} is missing: {saved_workflow!r}")
    max_concurrency = saved_workflow.get("max_concurrency")
    if (
        isinstance(max_concurrency, bool)
        or not isinstance(max_concurrency, int)
        or max_concurrency < 1
    ):
        raise RuntimeError(f"Workflow max_concurrency is invalid: {saved_workflow!r}")
    if not isinstance(saved_workflow.get("input_fields"), list):
        raise RuntimeError(f"Workflow input_fields is invalid: {saved_workflow!r}")

    tasks = saved_workflow.get("tasks")
    if not isinstance(tasks, list) or len(tasks) != 2:
        raise RuntimeError(f"Workflow did not contain exactly two tasks: {saved_workflow!r}")
    task_by_id = {
        task.get("id"): task for task in tasks if isinstance(task, dict)
    }
    if set(task_by_id) != {"prepare", "publish"}:
        raise RuntimeError(f"Workflow tasks were unexpected: {saved_workflow!r}")
    prepare = task_by_id["prepare"]
    publish = task_by_id["publish"]
    prepare_payload = prepare.get("payload")
    if not isinstance(prepare_payload, dict) or prepare_payload.get("operation") != "copy":
        raise RuntimeError(f"Prepare task was not a copy operation: {saved_workflow!r}")
    payload = publish.get("payload")
    if not isinstance(payload, dict) or payload.get("operation") != "write_file":
        raise RuntimeError(f"Publish task was not a write_file operation: {saved_workflow!r}")
    if publish.get("depends_on") != ["prepare"]:
        raise RuntimeError(f"Publish task did not depend on prepare: {saved_workflow!r}")
    fields = saved_workflow["input_fields"]
    if (
        len(fields) != 1
        or not isinstance(fields[0], dict)
        or fields[0].get("task_id") != "prepare"
        or fields[0].get("required") is not True
    ):
        raise RuntimeError(f"Workflow prepare input field was unexpected: {saved_workflow!r}")
    return saved_workflow


def validate_run_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise RuntimeError(f"{label} was not a lowercase 32-character hex ID: {value!r}")
    return value


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)

    with tempfile.TemporaryDirectory(
        prefix="failed-run-retry-smoke-", dir=temporary_root
    ) as temporary:
        data_dir = Path(temporary)
        process, base = start_server(data_dir, environment)
        try:
            created = json_request(base, "/api/run-workflows", {"workflow": WORKFLOW})
            if set(created) != {"workflow"}:
                raise RuntimeError(f"Workflow API returned an unexpected object: {created!r}")
            saved_workflow = validate_workflow(created.get("workflow"))

            output_blocker = data_dir / "workflow-output"
            output_blocker.write_text("block output directory", encoding="utf-8")
            marker = f"failed-run-retry-input-{uuid.uuid4().hex}"
            started = json_request(
                base,
                f"/api/run-workflows/{WORKFLOW['id']}/runs",
                {"values": {"prepare": marker}},
            )
            source_id = validate_run_id(started.get("run_id"), "source run ID")
            progress_url = started.get("progress_url")
            if not isinstance(progress_url, str) or not progress_url:
                raise RuntimeError(f"Workflow start API returned no progress URL: {started!r}")
            failed_progress = wait_for_run(base, progress_url, "failed")

            source_before = json_request(base, f"/api/run-replay/{source_id}")
            if source_before.get("run_id") != source_id:
                raise RuntimeError(f"Source detail returned the wrong run: {source_before!r}")
            if (
                source_before.get("kind") != "original"
                or source_before.get("source_run_id") is not None
            ):
                raise RuntimeError(f"Unexpected source provenance: {source_before!r}")
            if source_before.get("status") != "failed" or failed_progress.get("status") != "failed":
                raise RuntimeError(f"Source run did not fail: {source_before!r}")
            source_steps = steps_by_id(source_before)
            if source_steps["prepare"].get("status") != "succeeded":
                raise RuntimeError(f"Source prepare step did not succeed: {source_before!r}")
            if source_steps["publish"].get("status") != "failed":
                raise RuntimeError(f"Source publish step did not fail: {source_before!r}")
            if source_steps["prepare"].get("output") != marker:
                raise RuntimeError(f"Source prepare step omitted its input: {source_before!r}")

            source_path = data_dir / "run-replay" / f"{source_id}.json"
            if not source_path.is_file():
                raise RuntimeError(f"Source run record was not saved: {source_path}")
            source_bytes_before_retry = source_path.read_bytes()
            source_record_before_retry = json.loads(source_bytes_before_retry)
            if source_record_before_retry.get("input_overrides") != {"prepare": marker}:
                raise RuntimeError(
                    "Source run did not persist the submitted workflow input override"
                )

            preview_response = json_request(
                base, f"/api/run-replay/{source_id}/retry-failed-preview"
            )
            preview = preview_response.get("preview")
            if not isinstance(preview, dict):
                raise RuntimeError(f"Retry preview API returned no preview: {preview_response!r}")
            if preview.get("execute_steps") != ["publish"]:
                raise RuntimeError(f"Retry preview planned unexpected execution: {preview!r}")
            if preview.get("reuse_steps") != ["prepare"]:
                raise RuntimeError(f"Retry preview planned unexpected reuse: {preview!r}")
            if source_path.read_bytes() != source_bytes_before_retry:
                raise RuntimeError("Retry preview modified the original source run record")

            output_blocker.unlink()
            retry_response = json_request(
                base,
                f"/api/run-replay/{source_id}/retry-failed",
                {},
            )
            retry = retry_response.get("run")
            if not isinstance(retry, dict):
                raise RuntimeError(f"Retry API did not return a wrapped run: {retry_response!r}")
            retry_id = validate_run_id(retry.get("run_id"), "retry run ID")
            if retry_id == source_id:
                raise RuntimeError("Retry reused the source run ID")
            if retry.get("source_run_id") != source_id:
                raise RuntimeError(f"Retry run is not linked to its source: {retry!r}")
            if retry.get("kind") != "retry" or retry.get("status") != "succeeded":
                raise RuntimeError(f"Unexpected retry run: {retry!r}")
            if retry.get("executed_steps") != ["publish"]:
                raise RuntimeError(f"Retry did not execute only publish: {retry!r}")
            if retry.get("reused_steps") != ["prepare"]:
                raise RuntimeError(f"Retry did not reuse only prepare: {retry!r}")
            if retry.get("executed_steps") != preview["execute_steps"]:
                raise RuntimeError(f"Retry execution differed from its preview: {retry!r}")
            if retry.get("reused_steps") != preview["reuse_steps"]:
                raise RuntimeError(f"Retry reuse differed from its preview: {retry!r}")

            source_after = json_request(base, f"/api/run-replay/{source_id}")
            retry_detail = json_request(base, f"/api/run-replay/{retry_id}")
            if source_path.read_bytes() != source_bytes_before_retry:
                raise RuntimeError("Retry modified the original source run record")
            if source_after.get("status") != "failed":
                raise RuntimeError(f"Source run changed after retry: {source_after!r}")
            if source_after.get("linked_runs", {}).get("retry_run_ids") != [retry_id]:
                raise RuntimeError(f"Source run does not link to the retry: {source_after!r}")
            if retry_detail.get("source_run_id") != source_id:
                raise RuntimeError(f"Retry detail is missing its source link: {retry_detail!r}")
            if retry_detail.get("kind") != "retry" or retry_detail.get("status") != "succeeded":
                raise RuntimeError(f"Retry detail has an unexpected status: {retry_detail!r}")
            if retry_detail.get("executed_steps") != ["publish"]:
                raise RuntimeError(f"Retry detail executed unexpected steps: {retry_detail!r}")
            if retry_detail.get("reused_steps") != ["prepare"]:
                raise RuntimeError(f"Retry detail reused unexpected steps: {retry_detail!r}")
            retry_steps = steps_by_id(retry_detail)
            if retry_steps["prepare"].get("status") != "succeeded":
                raise RuntimeError(
                    f"Retry did not preserve the successful prepare step: {retry_detail!r}"
                )
            if retry_steps["prepare"].get("output") != marker:
                raise RuntimeError(f"Retry did not reuse the submitted input: {retry_detail!r}")
            if retry_steps["publish"].get("status") != "succeeded":
                raise RuntimeError(f"Retry publish step did not succeed: {retry_detail!r}")
            if retry_detail.get("linked_runs", {}).get("source_run_id") != source_id:
                raise RuntimeError(f"Retry detail does not link to its source: {retry_detail!r}")

            source_tasks = workflow_tasks_by_id(source_before)
            retry_tasks = workflow_tasks_by_id(retry_detail)
            if source_tasks != retry_tasks:
                raise RuntimeError("Retry workflow parameters differed from the source run")
            if source_tasks["prepare"].get("payload", {}).get("input") != marker:
                raise RuntimeError("Saved workflow parameters omitted the submitted input")
            retry_record = json.loads(
                (data_dir / "run-replay" / f"{retry_id}.json").read_bytes()
            )
            if retry_record.get("workflow", {}).get("tasks") != source_record_before_retry.get(
                "workflow", {}
            ).get("tasks"):
                raise RuntimeError("Retry record changed the effective source task parameters")

            expected_content = marker
            output_path = data_dir / "workflow-output" / retry_id / "result.txt"
            if not output_path.is_file():
                raise RuntimeError(f"Retry output file was not created: {output_path}")
            if output_path.read_text(encoding="utf-8") != expected_content:
                raise RuntimeError("Retry output content differed from the workflow")
            if retry_steps["publish"].get("output", {}).get("content") != expected_content:
                raise RuntimeError(
                    f"Retry detail omitted the expected output: {retry_steps['publish']!r}"
                )

            workflows = json_request(base, "/api/run-workflows")
            workflow_rows = workflows.get("workflows")
            if not isinstance(workflow_rows, list) or not any(
                row == saved_workflow for row in workflow_rows if isinstance(row, dict)
            ):
                raise RuntimeError(f"Workflow listing omitted the saved workflow: {workflows!r}")

            runs = json_request(base, "/api/run-workflows/runs")
            run_rows = runs.get("runs")
            if not isinstance(run_rows, list):
                raise RuntimeError(f"Run listing did not return a list: {runs!r}")
            listed_ids = {
                row.get("run_id") for row in run_rows if isinstance(row, dict)
            }
            if not {source_id, retry_id}.issubset(listed_ids):
                raise RuntimeError(f"Run listing omitted the source or retry: {runs!r}")

            retry_path = data_dir / "run-replay" / f"{retry_id}.json"
            artifacts_dir = data_dir / "run-replay-artifacts"
            if not retry_path.is_file():
                raise RuntimeError(f"Retry run record was not saved: {retry_path}")
            if not artifacts_dir.is_dir() or not any(artifacts_dir.iterdir()):
                raise RuntimeError(f"Run replay artifacts were not saved: {artifacts_dir}")

            print(
                f"Passed: failed source {source_id} stayed unchanged; "
                f"retry {retry_id} succeeded through the web API."
            )
            return 0
        finally:
            stop_server(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Failed run retry smoke failed: {error}") from error
