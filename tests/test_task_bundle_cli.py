import json
import zipfile

import pytest

from omniagent.cli import main as omniagent_main
from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.manager import FolderTaskManager


@pytest.mark.parametrize(
    ("status", "has_artifact"),
    [("completed", True), ("failed", True), ("failed", False)],
)
def test_central_cli_exports_saved_task_bundle(
    tmp_path, monkeypatch, capsys, status, has_artifact
):
    monkeypatch.chdir(tmp_path)
    manager = FolderTaskManager(tmp_path / "任务数据")
    run_id = "a" * 16
    run_dir = manager.root / "runs" / run_id
    (run_dir / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": status,
        "favorite": False,
        "execution": "local",
        "instruction": "保存已有成果供离线交接。",
        "summary": "只归档现有结果，不重新执行任务。",
        "documents": [],
        "artifacts": [],
    }
    artifact_path = "成果/摘要.md"
    artifact_content = "已保存的成果内容".encode()
    manager._store_file_artifacts(
        run_id,
        [GeneratedFile(artifact_path, "text/markdown", artifact_content)] if has_artifact else [],
    )
    saved_state = (run_dir / "state.json").read_bytes()
    output = tmp_path / "导出目录" / "任务交接包.zip"
    monkeypatch.setattr(
        "sys.argv",
        [
            "omniagent", "folder-tasks", "results", "bundle", run_id, str(output),
            "--data-dir", str(manager.root),
        ],
    )

    with pytest.raises(SystemExit) as result:
        omniagent_main()

    assert result.value.code == 0
    console = capsys.readouterr()
    assert f"任务成果归档已导出：{output}" in console.out
    assert "任务执行成功" not in console.out
    assert console.err == ""
    assert (run_dir / "state.json").read_bytes() == saved_state
    with zipfile.ZipFile(output) as archive:
        assert {"index.html", "任务结果.md", "文件清单.md", "manifest.json"}.issubset(
            archive.namelist()
        )
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["run_id"] == run_id
        assert manifest["status"] == status
        assert manifest["instruction"] == "保存已有成果供离线交接。"
        report = archive.read("任务结果.md").decode("utf-8")
        if status == "failed":
            assert "运行状态：失败" in report
        if has_artifact:
            assert archive.read(artifact_path) == artifact_content
            assert [item["path"] for item in manifest["artifacts"]] == [artifact_path]
        else:
            assert manifest["artifacts"] == []
            assert "不代表已生成可交付成果" in report


def test_central_cli_bundle_reports_unknown_run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run_id = "f" * 16
    output = tmp_path / "missing.zip"
    monkeypatch.setattr(
        "sys.argv",
        [
            "omniagent", "folder-tasks", "results", "bundle", run_id, str(output),
            "--data-dir", str(tmp_path / "runs"),
        ],
    )

    with pytest.raises(SystemExit) as result:
        omniagent_main()

    assert result.value.code == f"未找到运行记录：{run_id}"
    assert not output.exists()
