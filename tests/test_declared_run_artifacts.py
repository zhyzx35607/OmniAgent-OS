import base64
import json

import pytest

from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.manager import FolderTaskManager


def test_local_run_registers_declared_files_and_keeps_missing_files(tmp_path):
    manager = FolderTaskManager(tmp_path)
    declarations = [
        {"path": "combined.csv", "display_name": "合并报表", "source_step": "merge"},
        {"path": "未生成.pdf", "display_name": "待交付文档", "source_step": "report"},
    ]
    run = manager.start_run(
        "合并两份报表",
        attachments=[
            {
                "path": f"数据{index}.csv",
                "content_base64": base64.b64encode(content).decode("ascii"),
            }
            for index, content in enumerate([b"name,value\na,2\n", b"name,value\nb,3\n"])
        ],
        execution="local",
        declared_artifacts=declarations,
    )
    run_id = run["run_id"]
    manager.wait(run_id)
    completed = manager.get_run(run_id)
    assert completed["status"] == "completed"
    artifact, missing = completed["declared_artifacts"]
    content, name, _ = manager.artifact_content(run_id, artifact["artifact_id"])
    assert name == "combined.csv"
    assert artifact["display_name"] == "合并报表"
    assert artifact["source_step"] == "merge"
    assert artifact["status"] == "completed"
    assert artifact["size"] == len(content)
    assert (tmp_path / "runs" / run_id / "workspace" / name).read_bytes() == content
    assert content.decode().splitlines() == [
        "name,value,source_file", "a,2,数据0.csv", "b,3,数据1.csv",
    ]
    assert missing["status"] == "missing"
    assert missing["artifact_id"] is None and missing["size"] is None
    persisted = json.loads((tmp_path / "runs" / run_id / "state.json").read_text())
    assert persisted["declared_artifacts"] == completed["declared_artifacts"]
    assert FolderTaskManager(tmp_path).get_run(run_id)["declared_artifacts"] == (
        completed["declared_artifacts"]
    )


def test_declared_artifact_paths_must_stay_inside_run_workspace(tmp_path):
    manager = FolderTaskManager(tmp_path)
    for path in ["../report.csv", "/report.csv", "C:\\report.csv", "."]:
        with pytest.raises(ValueError):
            manager.start_run("生成报表", declared_artifacts=[{
                "path": path, "display_name": "报表", "source_step": "report",
            }])
    assert manager.list_runs() == []


def test_declared_file_cannot_escape_workspace_through_symlink(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "a" * 16
    run_dir = tmp_path / "runs" / run_id
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "workspace").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (run_dir / "workspace" / "exports").symlink_to(outside, target_is_directory=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "artifacts": [],
        "declared_artifacts": manager._declared_artifacts([{
            "path": "exports/report.csv", "display_name": "报表", "source_step": "report",
        }]),
    }
    with pytest.raises(ValueError):
        manager._store_file_artifacts(
            run_id, [GeneratedFile("exports/report.csv", "text/csv", b"value\n3\n")],
        )
    assert not (outside / "report.csv").exists()
    assert manager._runs[run_id]["declared_artifacts"][0]["status"] == "missing"
