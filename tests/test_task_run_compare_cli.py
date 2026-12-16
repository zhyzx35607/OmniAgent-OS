from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager

ROOT = Path(__file__).resolve().parents[1]
INSTRUCTION = "合并两份报表，保留来源文件并生成摘要。"


def _invoke(*arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), environment.get("PYTHONPATH", "")]
    )
    return subprocess.run(
        [sys.executable, "-m", "omniagent.cli", "compare", *arguments],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _save_local_run(manager: FolderTaskManager, first_csv: str) -> str:
    run = manager.start_run(
        INSTRUCTION,
        attachments=[
            {
                "path": path,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            }
            for path, content in (
                ("报表一.csv", first_csv),
                ("报表二.csv", "名称,说明\n乙,固定内容\n"),
            )
        ],
        execution="local",
    )
    run_id = run["run_id"]
    manager.wait(run_id, timeout=5)
    assert manager.get_run(run_id)["status"] == "completed"
    return run_id


def _snapshot_runs(data_dir: Path) -> dict[str, tuple[bytes, int]]:
    return {
        path.relative_to(data_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted((data_dir / "runs").rglob("*"))
        if path.is_file()
    }


def test_compare_help_uses_simplified_chinese() -> None:
    result = _invoke("--help")

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "用法：" in result.stdout
    assert "位置参数" in result.stdout
    assert "选项" in result.stdout
    assert "显示此帮助信息并退出" in result.stdout
    assert "左侧运行" in result.stdout
    assert "右侧运行" in result.stdout
    assert "运行数据目录" in result.stdout
    for option in ("--data-dir", "--html", "--notes", "--prefer"):
        assert option in result.stdout
    assert "show this help message and exit" not in result.stdout
    assert "positional arguments:" not in result.stdout
    assert "options:" not in result.stdout


def test_compare_saved_local_runs_shows_chinese_differences_without_rewriting_history(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "运行数据"
    manager = FolderTaskManager(data_dir)
    left_id = _save_local_run(manager, "名称,说明\n甲,旧内容\n")
    right_id = _save_local_run(manager, "名称,说明\n甲,新内容\n丙,新增内容\n")
    saved_runs = _snapshot_runs(data_dir)

    result = _invoke(left_id, right_id, "--data-dir", str(data_dir))

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    output = json.loads(result.stdout)
    assert output["left_run_id"] == left_id
    assert output["right_run_id"] == right_id
    assert output["运行状态"] == {
        "左侧": {"运行 ID": left_id, "状态": "已完成"},
        "右侧": {"运行 ID": right_id, "状态": "已完成"},
    }
    summary = output["摘要对比"]
    assert summary["状态"] == "内容已变化"
    assert "合并总行数：2" in summary["左侧摘要"]
    assert "合并总行数：3" in summary["右侧摘要"]
    assert "-合并总行数：2" in summary["差异"]
    assert "+合并总行数：3" in summary["差异"]
    artifacts = {artifact["path"]: artifact for artifact in output["artifacts"]}
    combined = artifacts["combined.csv"]
    assert combined["状态说明"] == "内容已变化"
    assert combined["产物类型"] == "文本"
    assert combined["左侧"] == combined["右侧"] == "产物存在"
    assert "-甲,旧内容,报表一.csv" in combined["文本差异"]
    assert "+甲,新内容,报表一.csv" in combined["文本差异"]
    assert artifacts["summary.md"]["状态说明"] == "内容已变化"

    report_file = tmp_path / "导出" / "运行比较.html"
    notes = "新版增加一条记录，保留旧版供复核。"
    annotated = _invoke(
        "--data-dir",
        str(data_dir),
        left_id,
        right_id,
        "--notes",
        notes,
        "--prefer",
        "right",
        "--html",
        str(report_file),
    )

    assert annotated.returncode == 0, annotated.stderr
    annotated_output = json.loads(annotated.stdout)
    assert annotated_output["comparison_id"] == output["comparison_id"]
    assert annotated_output["notes"] == notes
    assert annotated_output["preferred_run_id"] == right_id
    assert Path(annotated_output["html_file"]) == report_file.resolve()
    assert report_file.is_file()
    assert "旧内容" in report_file.read_text(encoding="utf-8")
    assert "新内容" in report_file.read_text(encoding="utf-8")
    assert _snapshot_runs(data_dir) == saved_runs


@pytest.mark.parametrize("missing_side", ["left", "right"])
def test_compare_missing_saved_run_has_actionable_chinese_error(
    tmp_path: Path, missing_side: str
) -> None:
    data_dir = tmp_path / "运行数据"
    manager = FolderTaskManager(data_dir)
    existing_id = _save_local_run(manager, "名称,说明\n甲,原始内容\n")
    missing_id = "0" * 16
    run_ids = (missing_id, existing_id) if missing_side == "left" else (existing_id, missing_id)
    saved_runs = _snapshot_runs(data_dir)

    result = _invoke(*run_ids, "--data-dir", str(data_dir))

    assert result.returncode == 2
    assert result.stdout == ""
    assert "比较失败" in result.stderr
    assert "找不到运行记录" in result.stderr
    assert missing_id in result.stderr
    assert "运行 ID" in result.stderr
    assert "数据目录" in result.stderr
    assert "Traceback" not in result.stderr
    assert "KeyError" not in result.stderr
    assert _snapshot_runs(data_dir) == saved_runs
