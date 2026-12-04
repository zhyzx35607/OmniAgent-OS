#!/usr/bin/env python3
"""Exercise file attachments and output downloads through the local web application."""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def request(base: str, path: str, payload: object | None = None) -> tuple[bytes, str]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=20) as response:
            return response.read(), response.headers.get("content-type", "")
    except HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {error.code} from {path}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"could not reach {path}: {error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict:
    body, content_type = request(base, path, payload)
    if "json" not in content_type:
        raise RuntimeError(f"expected JSON from {path}, received {content_type}")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise RuntimeError(f"expected an object from {path}")
    return result


def start_server(data_dir: Path) -> tuple[subprocess.Popen, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        environment.pop(name, None)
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
        raise RuntimeError(f"folder-task app did not start: {line.strip()}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def main() -> int:
    scratch = ROOT / ".test-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="file-task-smoke-", dir=scratch) as temporary:
        work = Path(temporary)
        process, base = start_server(work / "data")
        try:
            files = {
                "north.csv": "date,region,revenue\n2026-01-01,North,12\n2026-01-02,North,8\n",
                "south.csv": "date,region,revenue\n2026-01-03,South,11\n2026-01-04,South,8\n",
            }
            payload = {
                "instruction": "Combine the attached sales files and summarize the totals.",
                "execution": "local",
                "attachments": [
                    {
                        "path": name,
                        "media_type": "text/csv",
                        "content_base64": base64.b64encode(text.encode()).decode("ascii"),
                    }
                    for name, text in files.items()
                ],
            }
            run = json_request(base, "/api/runs", payload)
            run_id = run.get("run_id")
            if not isinstance(run_id, str) or not run_id:
                raise RuntimeError(f"normal task submission did not start a run: {run}")
            if run.get("execution") != "local":
                raise RuntimeError(f"run did not preserve its local execution mode: {run}")
            inputs = run.get("inputs", [])
            if {item.get("path") for item in inputs} != set(files):
                raise RuntimeError(f"the run did not retain both attached input files: {run}")
            if not all("date,region,revenue" in item.get("preview", "") for item in inputs):
                raise RuntimeError(
                    f"input previews do not show the uploaded CSV contents: {inputs}"
                )

            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                run = json_request(base, f"/api/runs/{run_id}")
                if run.get("status") in {"completed", "failed"}:
                    break
                time.sleep(0.2)
            if run.get("status") != "completed":
                raise RuntimeError(f"local file task did not complete: {run}")

            artifacts = run.get("artifacts", [])
            by_name = {item.get("path"): item for item in artifacts}
            if not {"summary.md", "combined.csv"} <= set(by_name):
                raise RuntimeError(f"the run did not produce both requested outputs: {artifacts}")

            summary, _ = request(base, by_name["summary.md"]["preview_url"])
            summary_text = summary.decode("utf-8")
            if "4" not in summary_text or "39" not in summary_text:
                raise RuntimeError(
                    f"summary omitted the combined row count or revenue: {summary_text}"
                )
            summary_download, _ = request(base, by_name["summary.md"]["download_url"])
            if summary_download != summary:
                raise RuntimeError("summary preview differs from its individual download")
            output_csv, _ = request(base, by_name["combined.csv"]["download_url"])
            rows = list(csv.DictReader(io.StringIO(output_csv.decode("utf-8"))))
            if len(rows) != 4 or {row["region"] for row in rows} != {"North", "South"}:
                raise RuntimeError(f"downloaded combined CSV is incorrect: {rows}")

            selected_ids = [item["id"] for item in artifacts]
            archive, content_type = request(
                base,
                f"/api/runs/{run_id}/artifacts.zip",
                {"artifact_ids": selected_ids},
            )
            if content_type != "application/zip":
                raise RuntimeError(
                    f"selected artifact ZIP has the wrong media type: {content_type}"
                )
            with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
                if set(bundle.namelist()) != {"summary.md", "combined.csv"}:
                    raise RuntimeError(f"ZIP includes unexpected files: {bundle.namelist()}")
                if bundle.read("combined.csv") != output_csv:
                    raise RuntimeError("ZIP output differs from the individual artifact download")

            print(
                f"Local CSV task {run_id} read two attached files and produced two "
                "downloadable artifacts."
            )
            print(
                "Model-backed agent execution is optional and was not invoked by this "
                "local smoke run."
            )
            return 0
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"file-task smoke failed: {error}") from error
