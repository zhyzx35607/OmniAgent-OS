#!/usr/bin/env python3
"""Run a real local CSV task and verify its Markdown result export."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from omniagent.folder_tasks.manager import FolderTaskManager  # noqa: E402


def wait_for_run(manager: FolderTaskManager, run_id: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        manager.wait(run_id, timeout=0.5)
        run = manager.get_run(run_id)
        if run["status"] in {"completed", "failed", "cancelled"}:
            return run
        time.sleep(0.05)
    raise TimeoutError(f"Run {run_id} did not finish within 30 seconds")


def verify_report(report: str, run: dict, data_dir: Path) -> None:
    run_id = run["run_id"]
    if not report.lstrip().startswith("#"):
        raise RuntimeError("Export is not a Markdown report")
    if run_id not in report:
        raise RuntimeError("Report does not identify the completed run")
    if "completed" not in report.lower() and "成功" not in report:
        raise RuntimeError("Report does not show the successful run status")
    for expected in ("合并总行数", "3", "amount", "35"):
        if expected not in report:
            raise RuntimeError(f"Report is missing the CSV result summary: {expected}")

    artifact_names = {artifact["path"] for artifact in run["artifacts"]}
    for name in ("summary.md", "combined.csv"):
        if name not in artifact_names or name not in report:
            raise RuntimeError(f"Report is missing the saved {name} artifact")

    artifact_dir = data_dir / "runs" / run_id / "artifacts"
    for artifact in run["artifacts"]:
        blob_path = artifact_dir / f"{artifact['id']}.blob"
        if not blob_path.is_file():
            raise RuntimeError(f"Persisted artifact is missing: {blob_path}")
        possible_locations = (str(blob_path.resolve()), blob_path.relative_to(data_dir).as_posix())
        if not any(location in report for location in possible_locations):
            raise RuntimeError(
                f"Report does not include the local storage location for {artifact['path']}"
            )


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(prefix="task-result-export-") as temporary:
        temporary_dir = Path(temporary)
        source_dir = temporary_dir / "csv"
        source_dir.mkdir()
        data_dir = temporary_dir / "data"
        report_path = temporary_dir / "report.md"

        source_files = {
            "part-a.csv": "item,amount\nAlpha,10\nBeta,20\n",
            "part-b.csv": "item,amount\nGamma,5\n",
        }
        attachments = []
        for name, content in source_files.items():
            source_path = source_dir / name
            source_path.write_text(content, encoding="utf-8")
            attachments.append({
                "path": name,
                "content_base64": base64.b64encode(source_path.read_bytes()).decode("ascii"),
            })

        manager = FolderTaskManager(data_dir)
        started = manager.start_run(
            "Combine the attached CSV files.",
            attachments=attachments,
            execution="local",
        )
        run_id = started["run_id"]
        wait_for_run(manager, run_id)

        restored_manager = FolderTaskManager(data_dir)
        run = restored_manager.get_run(run_id)
        if run["status"] != "completed" or run["execution"] != "local":
            raise RuntimeError(f"Local CSV task did not succeed: {run}")
        if not run["documents"] or any(
            document["status"] != "succeeded" for document in run["documents"]
        ):
            raise RuntimeError(f"Local CSV task has unsuccessful documents: {run['documents']}")
        if len(run["inputs"]) < 2:
            raise RuntimeError("The run did not persist both CSV attachments")

        command = [
            sys.executable,
            "-m",
            "omniagent.cli",
            "folder-tasks",
            "results",
            "report",
            run_id,
            str(report_path),
            "--data-dir",
            str(data_dir),
        ]
        exported = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
        )
        if exported.returncode:
            raise RuntimeError(
                f"CLI export failed ({exported.returncode}): {' '.join(command)}\n"
                f"{exported.stderr.strip() or exported.stdout.strip()}"
            )
        if not report_path.is_file():
            raise RuntimeError("CLI did not create the Markdown report")
        try:
            report = report_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise RuntimeError("CLI output is not UTF-8 Markdown; it may still be a ZIP") from error
        verify_report(report, run, data_dir)
        print(f"运行编号：{run_id}")
        print(f"Markdown 报告：{report_path}")

    print("真实本地 CSV 任务、持久化读取与 Markdown 导出验证通过（临时数据已清理）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
