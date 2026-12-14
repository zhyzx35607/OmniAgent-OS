#!/usr/bin/env python3
"""Smoke-test saved workflow run report previews and downloads."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / "examples" / "run-replay" / "workflow.json"
OBJECTIVE = "Verify the saved launch report includes its objective and final result."
FINAL_OUTPUT = "Launch update: The launch is scheduled for 18 June. [ready]"


def get(base: str, path: str) -> tuple[bytes, object]:
    try:
        request = Request(base + path, headers={"Accept": "text/html, text/*"})
        with urlopen(request, timeout=10) as response:
            return response.read(), response.headers
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} returned HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Could not access {path}: {error.reason}") from error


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
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        output, _ = process.communicate(timeout=10)
        raise RuntimeError(f"Local workspace failed to start: {line}{output}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def create_run(workflow_path: Path, data_dir: Path, environment: dict[str, str]) -> str:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.cli",
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            "--runs",
            str(data_dir / "run-replay"),
            "--artifacts",
            str(data_dir / "run-replay-artifacts"),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"Run creation failed ({completed.returncode}):\n"
            f"{completed.stdout}{completed.stderr}"
        )
    try:
        run = json.loads(completed.stdout)
        run_id = run["run_id"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(
            f"Run creation returned unexpected output: {completed.stdout}"
        ) from error
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise RuntimeError(f"Run creation returned an invalid run ID: {run_id!r}")
    if run.get("status") != "succeeded":
        raise RuntimeError(f"Smoke workflow did not succeed: {run.get('status')!r}")
    return run_id


def verify_preview_page(base: str, run_id: str) -> None:
    page, headers = get(base, f"/run-replay/{run_id}")
    markup = page.decode("utf-8")
    if headers.get("Content-Type") != "text/html; charset=utf-8":
        raise RuntimeError(
            "Run detail returned unexpected Content-Type: "
            f"{headers.get('Content-Type')}"
        )
    for fragment in (
        'id="run-report-preview-button"',
        'aria-controls="run-report-preview"',
        'id="run-report-preview"',
        'id="run-report-preview-content"',
        'id="run-report-markdown"',
        'id="run-report-html"',
    ):
        if fragment not in markup:
            raise RuntimeError(f"Run detail page is missing report preview markup: {fragment}")


def verify_reports(base: str, run_id: str) -> None:
    for extension, content_type in (
        ("md", "text/markdown; charset=utf-8"),
        ("html", "text/html; charset=utf-8"),
    ):
        path = f"/api/run-replay/{run_id}/report.{extension}"
        body, headers = get(base, path)
        filename = f"workflow-run-{run_id}.{extension}"
        if headers.get("Content-Type") != content_type:
            raise RuntimeError(
                f"{path} returned unexpected Content-Type: {headers.get('Content-Type')}"
            )
        expected_disposition = f"attachment; filename*=UTF-8''{filename}"
        if headers.get("Content-Disposition") != expected_disposition:
            raise RuntimeError(
                f"{path} returned unexpected Content-Disposition: "
                f"{headers.get('Content-Disposition')}"
            )
        if headers.get("Content-Length") != str(len(body)):
            raise RuntimeError(f"{path} returned an incorrect Content-Length")
        report = body.decode("utf-8")
        if extension == "md" and not report.startswith("# 工作流运行报告"):
            raise RuntimeError("Markdown report is missing its title")
        if extension == "html" and not report.startswith("<!doctype html>"):
            raise RuntimeError("HTML report is missing its document type")
        expected_content = (
            OBJECTIVE,
            "第 1 步：research",
            "第 2 步：draft",
            "第 3 步：publish",
            "The launch is scheduled for 18 June.",
            FINAL_OUTPUT,
        )
        for expected in expected_content:
            if expected not in report:
                raise RuntimeError(f"{path} is missing expected report content: {expected}")


def main() -> int:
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

    with tempfile.TemporaryDirectory(prefix="run-report-") as temporary:
        temporary_dir = Path(temporary)
        data_dir = temporary_dir / "workspace"
        data_dir.mkdir()
        workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
        workflow["objective"] = OBJECTIVE
        workflow_path = temporary_dir / "workflow.json"
        workflow_path.write_text(
            json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        run_id = create_run(workflow_path, data_dir, environment)
        process, base = start_server(data_dir, environment)
        try:
            verify_preview_page(base, run_id)
            verify_reports(base, run_id)
        finally:
            stop_server(process)

    print("Run report preview and Markdown/HTML downloads passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
