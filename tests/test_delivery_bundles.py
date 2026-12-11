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
