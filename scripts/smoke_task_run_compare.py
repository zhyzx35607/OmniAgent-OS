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
from unittest.mock import patch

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
    with (
        tempfile.TemporaryDirectory(prefix="task-run-compare-") as temporary,
        patch.dict(os.environ, {
            "TMPDIR": temporary,
            "XDG_CACHE_HOME": str(Path(temporary) / "cache"),
        }),
        patch.object(tempfile, "tempdir", temporary),
    ):
        from omniagent.folder_tasks.manager import FolderTaskManager

        temporary_dir = Path(temporary)
        data_dir = temporary_dir / "data"
        environment = os.environ.copy()
        environment.update({
            "PYTHONPATH": os.pathsep.join(
                part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
            ),
            "PYTHONDONTWRITEBYTECODE": "1",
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
        inputs = {item["path"]: item for item in output["input_diffs"]}
        for name, status in (("part-a.csv", "changed"), ("part-b.csv", "unchanged")):
            item = inputs[name]
            if item["status"] != status or item["kind"] != "text":
                raise RuntimeError(f"CLI did not compare the real text input {name}")
            for side, source_dir in (("left", "left-csv"), ("right", "right-csv")):
                expected = (temporary_dir / source_dir / name).read_text(encoding="utf-8")
                if item[side]["text"] != expected:
                    raise RuntimeError(f"CLI input differs from the original {side} {name}")
        input_diff = inputs["part-a.csv"]["diff"]
        if "-Beta,20\n" not in input_diff or "+Beta,40\n" not in input_diff:
            raise RuntimeError("CLI input diff does not contain the actual changed CSV row")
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

        readable = compare_cli(data_dir, environment, left_id, right_id, "--format", "text")
        if readable.returncode:
            raise RuntimeError(f"Text comparison failed: {readable.stderr}")
        input_text = readable.stdout.partition("输入对比（按路径匹配，以左侧为基准）：")[2]
        input_text = input_text.partition("产物对比（按路径匹配，以左侧为基准）：")[0]
        for item in inputs.values():
            for side in ("left", "right"):
                if item[side]["text"].rstrip("\n") not in input_text:
                    raise RuntimeError("Readable CLI did not show the actual input text")
        if input_diff.rstrip("\n") not in input_text:
            raise RuntimeError("Readable CLI did not show the actual input diff")

        empty_ids = []
        for _ in range(2):
            started = manager.start_run(
                "Combine the attached CSV files.",
                attachments=[{
                    "path": "single.csv",
                    "content_base64": base64.b64encode(b"item,amount\nAlpha,10\n").decode("ascii"),
                }],
                execution="local",
            )
            manager.wait(started["run_id"], timeout=30)
            empty_run = manager.get_run(started["run_id"])
            if empty_run["status"] != "failed" or empty_run["artifacts"]:
                raise RuntimeError(
                    "A single CSV did not create a real failed run without artifacts"
                )
            empty_ids.append(empty_run["run_id"])
        empty = successful_output(compare_cli(data_dir, environment, *empty_ids))
        if (
            empty["left_status"] != "failed"
            or empty["right_status"] != "failed"
            or empty["left_summary"] != ""
            or empty["right_summary"] != ""
            or empty["summary_status"] != "unchanged"
            or empty["summary_diff"]
            or empty["artifacts"]
        ):
            raise RuntimeError("CLI did not preserve the real empty results of failed runs")
        empty_text = compare_cli(data_dir, environment, *empty_ids, "--format", "text")
        if (
            empty_text.returncode
            or "左侧状态：失败 | 右侧状态：失败" not in empty_text.stdout
            or empty_text.stdout.count("（无摘要）") != 2
            or "左右运行都没有记录产物。" not in empty_text.stdout
        ):
            raise RuntimeError("CLI did not explain empty results in Chinese")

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
        print(f"空结果运行：{'、'.join(empty_ids)}")
    if temporary_dir.exists():
        raise RuntimeError(f"Smoke data was not cleaned up: {temporary_dir}")
    print("真实输入、状态、摘要与文本产物、空结果、历史只读及中文缺失提示验证通过（临时数据已清理）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
