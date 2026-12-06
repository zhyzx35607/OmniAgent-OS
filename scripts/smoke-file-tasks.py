#!/usr/bin/env python3
"""Exercise file attachments and output downloads through the local web application."""

from __future__ import annotations

import argparse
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


def start_server(
    data_dir: Path, *, allow_model_credentials: bool = False
) -> tuple[subprocess.Popen, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    if not allow_model_credentials:
        for name in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
            "OMNIAGENT_API_KEY",
        ):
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


def agent_example_smoke() -> int:
    provider = os.environ.get("OMNIAGENT_PROVIDER", "openai-responses").strip().lower()
    credential_names = {
        "openai-responses": "OPENAI_API_KEY",
        "openai-chat": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    credential_name = credential_names.get(provider)
    if not credential_name:
        raise RuntimeError(
            "unsupported OMNIAGENT_PROVIDER; choose openai-responses, openai-chat, "
            "anthropic, or gemini"
        )
    if not (os.environ.get("OMNIAGENT_API_KEY") or os.environ.get(credential_name)):
        raise RuntimeError(
            f"agent example requires OMNIAGENT_API_KEY or {credential_name}; "
            "the default local smoke does not need model credentials"
        )

    example_dir = ROOT / "examples" / "task_attachments"
    source_files = [example_dir / "activity-brief.md", example_dir / "signups.csv"]
    instruction_path = example_dir / "instruction.md"
    original_bytes = {path.name: path.read_bytes() for path in source_files}
    instruction = instruction_path.read_text(encoding="utf-8")

    scratch = ROOT / ".test-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="file-task-agent-smoke-", dir=scratch) as temporary:
        work = Path(temporary)
        source_copies = work / "selected-files"
        source_copies.mkdir()
        for source in source_files:
            (source_copies / source.name).write_bytes(original_bytes[source.name])

        process, base = start_server(work / "data", allow_model_credentials=True)
        run_id = ""
        try:
            page, content_type = request(base, "/folder-tasks")
            launch_labels = ("添加文件", "任务指令", "本次运行附件")
            if "html" not in content_type or not all(
                label.encode() in page for label in launch_labels
            ):
                raise RuntimeError("the task page did not expose its launch and attachment views")
            app_script, script_type = request(base, "/folder-tasks/assets/app.js")
            if (
                "javascript" not in script_type
                or b"async function startAttachmentRun()" not in app_script
            ):
                raise RuntimeError(
                    "the task launch script is missing its attachment submit handler"
                )

            payload = {
                "instruction": instruction,
                "execution": "agent",
                "attachments": [
                    {
                        "path": source.name,
                        "media_type": "text/csv" if source.suffix == ".csv" else "text/markdown",
                        "content_base64": base64.b64encode(
                            (source_copies / source.name).read_bytes()
                        ).decode("ascii"),
                    }
                    for source in source_files
                ],
            }
            run = json_request(base, "/api/runs", payload)
            run_id = run.get("run_id", "")
            if not isinstance(run_id, str) or not run_id:
                raise RuntimeError("the task launch endpoint did not create a run")
            if run.get("execution") != "agent":
                raise RuntimeError("the launched example did not use agent execution")

            expected_paths = set(original_bytes)
            inputs = run.get("inputs", [])
            if {item.get("path") for item in inputs} != expected_paths:
                raise RuntimeError("the run did not retain both original example attachments")
            for item in inputs:
                if item.get("preview") is None:
                    raise RuntimeError(f"the run has no text preview for {item.get('path')}")

            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                run = json_request(base, f"/api/runs/{run_id}")
                if run.get("status") in {"completed", "failed"}:
                    break
                time.sleep(0.5)
            if run.get("status") != "completed":
                task_errors = [
                    item.get("error")
                    for item in run.get("documents", [])
                    if item.get("error")
                ]
                raise RuntimeError(
                    "the example agent task did not complete successfully: "
                    f"{json.dumps(task_errors, ensure_ascii=False)}"
                )

            inputs = run.get("inputs", [])
            artifacts = run.get("artifacts", [])
            by_input = {item.get("path"): item for item in inputs}
            by_artifact = {item.get("path"): item for item in artifacts}
            if set(by_input) != expected_paths:
                raise RuntimeError("run details did not keep the original attachments")
            if expected_paths.intersection(by_artifact):
                raise RuntimeError("the run mixed source attachments with generated artifacts")
            if not {"活动执行单.md", "分场报名清单.csv"} <= set(by_artifact):
                raise RuntimeError("the agent did not produce the two requested output files")
            artifact_contents: dict[str, bytes] = {}

            for name, original in original_bytes.items():
                source_copy = source_copies / name
                source_copy.write_bytes(original + b"\nsource changed after task submission\n")

            # Re-read run details after changing the selected source files. The UI links must
            # still serve the byte-for-byte copies stored under this run.
            run = json_request(base, f"/api/runs/{run_id}")
            by_input = {item.get("path"): item for item in run.get("inputs", [])}
            for name, original in original_bytes.items():
                item = by_input[name]
                preview, _ = request(base, item["preview_url"])
                download, _ = request(base, item["download_url"])
                if preview != original or download != original:
                    raise RuntimeError(f"run details no longer serve the original {name} snapshot")

            for name in ("活动执行单.md", "分场报名清单.csv"):
                artifact = by_artifact[name]
                preview, _ = request(base, artifact["preview_url"])
                download, _ = request(base, artifact["download_url"])
                if not preview or preview != download:
                    raise RuntimeError(f"generated artifact preview/download failed for {name}")
                artifact_contents[name] = preview

            plan = artifact_contents["活动执行单.md"].decode("utf-8")
            compact_plan = re.sub(r"\s+", "", plan)
            event_details = (
                "青禾社区共创室",
                "2027年4月24日",
                "上午场",
                "下午场",
                "09:30",
                "13:30",
            )
            if not all(detail in compact_plan for detail in event_details):
                raise RuntimeError("the activity sheet did not reflect the attached event details")

            source_rows = list(
                csv.DictReader(io.StringIO(original_bytes["signups.csv"].decode("utf-8")))
            )
            output_rows = list(
                csv.DictReader(
                    io.StringIO(artifact_contents["分场报名清单.csv"].decode("utf-8"))
                )
            )
            required_columns = {"报名编号", "兴趣方向", "报名人数"}
            output_columns = set(output_rows[0]) if output_rows else set()
            session_column = next(
                (name for name in ("场次", "偏好时段") if name in output_columns),
                None,
            )
            if not required_columns <= output_columns or session_column is None:
                raise RuntimeError("the grouped signup CSV omitted a required original column")
            source_by_id = {row["报名编号"]: row for row in source_rows}
            output_by_id = {row["报名编号"]: row for row in output_rows}
            if set(output_by_id) != set(source_by_id):
                raise RuntimeError("the grouped signup CSV did not retain every attachment row")
            for signup_id, source_row in source_by_id.items():
                if any(
                    output_by_id[signup_id][column] != source_row[column]
                    for column in required_columns
                ) or output_by_id[signup_id][session_column] != source_row["偏好时段"]:
                    raise RuntimeError(f"the grouped signup CSV changed source row {signup_id}")

            print(
                f"Agent task {run_id} used both original attachments; input snapshots and "
                "separate output previews/downloads remain available after the source "
                "copies changed."
            )
            return 0
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--agent-example",
        action="store_true",
        help="opt in to an external-model run using examples/task_attachments",
    )
    args = parser.parse_args(argv)
    if args.agent_example:
        return agent_example_smoke()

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
            if not {"summary.md", "combined.csv", "chart.svg"} <= set(by_name):
                raise RuntimeError(f"the run did not produce the requested outputs: {artifacts}")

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
            chart, _ = request(base, by_name["chart.svg"]["preview_url"])
            chart_download, _ = request(base, by_name["chart.svg"]["download_url"])
            if not chart.startswith(b"<svg") or chart != chart_download:
                raise RuntimeError("chart preview differs from its individual download")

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
                if set(bundle.namelist()) != {"summary.md", "combined.csv", "chart.svg"}:
                    raise RuntimeError(f"ZIP includes unexpected files: {bundle.namelist()}")
                if bundle.read("combined.csv") != output_csv:
                    raise RuntimeError("ZIP output differs from the individual artifact download")
                if bundle.read("chart.svg") != chart_download:
                    raise RuntimeError("ZIP chart differs from the individual artifact download")

            print(
                f"Local CSV task {run_id} read two attached files and produced two "
                "downloadable data files and a chart."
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
        message = str(error)
        for name in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
            "OMNIAGENT_API_KEY",
        ):
            secret = os.environ.get(name)
            if secret:
                message = message.replace(secret, "[REDACTED]")
        raise SystemExit(f"file-task smoke failed: {message}") from None
