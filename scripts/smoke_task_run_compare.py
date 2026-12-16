#!/usr/bin/env python3
"""Compare two real local CSV runs without modifying their saved history."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def local_run(manager, source_dir: Path, amount: int) -> tuple[dict, dict[str, bytes]]:
    source_dir.mkdir()
    attachments = []
    for name, content in {
        "part-a.csv": f"item,amount\nAlpha,10\nBeta,{amount}\n",
        "part-b.csv": "item,amount\nGamma,5\n",
    }.items():
        source = source_dir / name
        source.write_text(content, encoding="utf-8")
        attachments.append({
            "path": name,
            "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
        })
    started = manager.start_run(
        "Combine the attached CSV files.", attachments=attachments, execution="local"
    )
    manager.wait(started["run_id"], timeout=30)
    run = manager.get_run(started["run_id"])
    if run["status"] != "completed" or run["execution"] != "local":
        raise RuntimeError(f"Local CSV run did not complete successfully: {run}")
    artifacts = {
        artifact["path"]: manager.artifact_content(run["run_id"], artifact["id"])[0]
        for artifact in run["artifacts"]
    }
    for name in ("summary.md", "combined.csv"):
        if not artifacts.get(name):
            raise RuntimeError(f"The local run did not create {name}")
    return run, artifacts


def snapshot_runs(data_dir: Path) -> dict[str, bytes]:
    return {
        path.relative_to(data_dir).as_posix(): path.read_bytes()
        for path in (data_dir / "runs").rglob("*")
        if path.is_file()
    }


def compare_cli(
    data_dir: Path, environment: dict[str, str], *run_ids: str
) -> subprocess.CompletedProcess[str]:
    before = snapshot_runs(data_dir)
    result = subprocess.run(
        [
            sys.executable, "-m", "omniagent", "compare", *run_ids,
            "--data-dir", str(data_dir),
        ],
        cwd=data_dir.parent,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if snapshot_runs(data_dir) != before:
        raise RuntimeError("Comparison modified saved run state, inputs, or artifact bytes")
    if "Traceback" in result.stdout + result.stderr:
        raise RuntimeError(f"Comparison exposed a traceback: {result.stderr}")
    return result


def successful_output(result: subprocess.CompletedProcess[str]) -> dict:
    if result.returncode:
        raise RuntimeError(f"Comparison failed ({result.returncode}): {result.stderr}")
    return json.loads(result.stdout)


def main() -> int:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "src"))
    from omniagent.folder_tasks.manager import FolderTaskManager

    with tempfile.TemporaryDirectory(prefix="task-run-compare-") as temporary:
        temporary_dir = Path(temporary)
        data_dir = temporary_dir / "data"
        environment = os.environ.copy()
        environment.update({
            "PYTHONPATH": os.pathsep.join(
                part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
            ),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": str(temporary_dir),
            "XDG_CACHE_HOME": str(temporary_dir / "cache"),
        })
        manager = FolderTaskManager(data_dir)
        left, left_artifacts = local_run(manager, temporary_dir / "left-csv", 20)
        right, right_artifacts = local_run(manager, temporary_dir / "right-csv", 40)
        for name in ("summary.md", "combined.csv"):
            if left_artifacts[name] == right_artifacts[name]:
                raise RuntimeError(f"Real local runs did not produce different {name} content")

        left_id, right_id = left["run_id"], right["run_id"]
        output = successful_output(compare_cli(data_dir, environment, left_id, right_id))
        for side, run_id in (("左侧", left_id), ("右侧", right_id)):
            state = output["运行状态"][side]
            if state["运行 ID"] != run_id or state["状态"] != "已完成":
                raise RuntimeError(f"CLI did not identify the completed {side} run: {state}")
        summary = output["摘要对比"]
        if summary["状态"] != "内容已变化":
            raise RuntimeError("CLI did not report the genuine summary change")
        for side, artifacts in (("左侧", left_artifacts), ("右侧", right_artifacts)):
            if artifacts["summary.md"].decode("utf-8") not in summary[f"{side}摘要"]:
                raise RuntimeError(f"CLI summary does not contain the saved {side} result")
        if "-" not in summary["差异"] or "+" not in summary["差异"]:
            raise RuntimeError("CLI did not show a summary diff")
        artifacts = {artifact["path"]: artifact for artifact in output["artifacts"]}
        for name in ("summary.md", "combined.csv"):
            if artifacts[name]["status"] != "changed" or artifacts[name]["kind"] != "text":
                raise RuntimeError(f"CLI did not report changed text artifact {name}")
        csv_diff = artifacts["combined.csv"]["文本差异"]
        if "-Beta,20," not in csv_diff or "+Beta,40," not in csv_diff:
            raise RuntimeError("CLI text diff does not contain the actual changed CSV row")

        missing_id = "missing-smoke-run"
        missing_run = compare_cli(data_dir, environment, left_id, missing_id)
        if (
            missing_run.returncode == 0
            or "找不到运行记录" not in missing_run.stderr
            or missing_id not in missing_run.stderr
        ):
            raise RuntimeError(f"Missing run has no useful Chinese error: {missing_run.stderr}")
        missing_argument = compare_cli(data_dir, environment, left_id)
        if missing_argument.returncode == 0 or "缺少" not in missing_argument.stderr:
            raise RuntimeError("Missing run ID argument has no Chinese diagnostic")

        missing_artifact = next(
            artifact for artifact in right["artifacts"] if artifact["path"] == "combined.csv"
        )
        blob = data_dir / "runs" / right_id / "artifacts" / f"{missing_artifact['id']}.blob"
        blob.unlink()
        incomplete = successful_output(compare_cli(data_dir, environment, left_id, right_id))
        missing = next(
            artifact for artifact in incomplete["artifacts"] if artifact["path"] == "combined.csv"
        )
        if missing["status"] != "missing" or "产物文件缺失" not in missing["右侧"]:
            raise RuntimeError(f"Missing artifact has no Chinese diagnostic: {missing}")

        print(f"左侧运行：{left_id}\n右侧运行：{right_id}")
    print("真实本地运行对比、摘要与文本差异、历史只读及中文缺失提示验证通过（临时数据已清理）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
