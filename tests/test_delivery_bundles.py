from __future__ import annotations

import io
import zipfile

import pytest

from omniagent.delivery_bundles import create_delivery_bundle, list_delivery_artifacts
from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.manager import FolderTaskManager


def test_bundle_contains_only_selected_registered_files_with_chinese_docs(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "a" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "execution": "local",
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(run_id, [
        GeneratedFile("报告/总结.md", "text/markdown", "可交付的结论".encode()),
        GeneratedFile("图片/流程.png", "image/png", b"PNG bytes"),
    ])
    # An unregistered blob must not be discovered or copied into the bundle.
    (manager.root / "runs" / run_id / "artifacts" / "unregistered.txt").write_text("secret")

    listed = list_delivery_artifacts(manager, run_id)
    report = next(item for item in listed if item["path"] == "报告/总结.md")
    packet = create_delivery_bundle(
        manager, run_id, [report["artifact_id"]], package_name="周会材料",
        note="请同事先阅读结论，再讨论后续安排。",
    )

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert set(archive.namelist()) == {"交付说明.md", "文件清单.md", "报告/总结.md"}
        assert archive.read("报告/总结.md").decode() == "可交付的结论"
        assert "周会材料" in archive.read("交付说明.md").decode()
        assert "请同事先阅读结论" in archive.read("交付说明.md").decode()
        assert "报告/总结.md" in archive.read("文件清单.md").decode()


def test_bundle_delivery_note_includes_task_summary(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "e" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "execution": "local",
        "created_at": 1_700_000_000,
        "completed_at": 1_700_000_060,
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(run_id, [
        GeneratedFile("结果.md", "text/markdown", "处理结果".encode()),
    ])
    artifact = list_delivery_artifacts(manager, run_id)[0]

    packet = create_delivery_bundle(manager, run_id, [artifact["artifact_id"]])

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        note = archive.read("交付说明.md").decode()
        assert "## 任务摘要" in note
        assert f"运行编号：`{run_id}`" in note
        assert "运行状态：已完成" in note
        assert "执行方式：本地执行" in note
        assert "本包成果：1 个已登记且可读取的文件" in note


def test_failed_run_can_export_registered_artifact(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "f" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "failed",
        "execution": "agent",
        "documents": [{
            "id": "failed-document",
            "path": "input.txt",
            "status": "failed",
            "error": {"type": "processing_error", "message": "failed"},
            "clarification_ids": [],
        }],
        "artifacts": [],
    }
    content = b"Saved before the run failed"
    manager._store_file_artifacts(run_id, [
        GeneratedFile("partial.txt", "text/plain", content),
    ])
    listed = list_delivery_artifacts(manager, run_id)
    assert len(listed) == 1

    packet = create_delivery_bundle(manager, run_id, [listed[0]["artifact_id"]])

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert archive.read("partial.txt") == content
        note = archive.read("交付说明.md").decode()
        assert "运行状态：失败" in note
        assert "本包仍包含运行过程中已生成并登记的成果" in note


def test_bundle_rejects_file_directory_conflicts_with_selected_and_reserved_paths(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "b" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}
    manager._store_file_artifacts(run_id, [
        GeneratedFile("报告", "text/plain", b"file"),
        GeneratedFile("报告/图片.png", "image/png", b"image"),
        GeneratedFile("交付说明.md/附加.txt", "text/plain", b"reserved path"),
    ])
    artifacts = {item["path"]: item for item in list_delivery_artifacts(manager, run_id)}

    with pytest.raises(ValueError, match="文件/目录路径冲突"):
        create_delivery_bundle(
            manager, run_id,
            [artifacts["报告"]["artifact_id"], artifacts["报告/图片.png"]["artifact_id"]],
        )
    with pytest.raises(ValueError, match="文件/目录路径冲突"):
        create_delivery_bundle(manager, run_id, [artifacts["交付说明.md/附加.txt"]["artifact_id"]])


@pytest.mark.parametrize("path", ["报告.md\0附件.txt", "报告/换\n行.md"])
def test_bundle_does_not_publish_paths_that_zip_or_windows_would_reinterpret(tmp_path, path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "c" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}
    manager._store_file_artifacts(run_id, [GeneratedFile(path, "text/plain", b"content")])
    artifact_id = manager.get_run(run_id)["artifacts"][0]["id"]

    assert list_delivery_artifacts(manager, run_id) == []
    with pytest.raises(KeyError, match="不属于本次运行"):
        create_delivery_bundle(manager, run_id, [artifact_id])


@pytest.mark.parametrize("path", ["C:/报告.md", "C:报告.md"])
def test_file_artifact_store_rejects_windows_drive_paths(tmp_path, path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "d" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}

    with pytest.raises(ValueError, match="generated artifact path is invalid"):
        manager._store_file_artifacts(
            run_id, [GeneratedFile(path, "text/plain", b"content")],
        )

    assert manager.get_run(run_id)["artifacts"] == []
