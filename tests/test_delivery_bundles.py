from __future__ import annotations

import base64
import io
import json
import zipfile

import pytest

from omniagent.delivery_bundles import (
    create_delivery_bundle,
    create_task_artifact_bundle,
    list_delivery_artifacts,
)
from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.cli import main as folder_tasks_main
from omniagent.folder_tasks.manager import FolderTaskManager


@pytest.fixture
def csv_run(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run = manager.start_run(
        "合并 CSV 并生成摘要、图表和表格。",
        attachments=[
            {
                "path": path,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(content).decode("ascii"),
            }
            for path, content in [
                ("north.csv", b"region,amount\nnorth,10\n"),
                ("south.csv", b"region,amount\nsouth,20\n"),
            ]
        ],
        execution="local",
        declared_artifacts=[{
            "path": "not-created.txt",
            "display_name": "未生成的文件",
            "source_step": "optional-output",
        }],
    )
    manager.wait(run["run_id"], timeout=10)
    assert manager.get_run(run["run_id"])["status"] == "completed"
    return manager, run["run_id"]


def test_task_bundle_contains_results_and_all_real_local_csv_artifacts(csv_run):
    manager, run_id = csv_run
    listed = {item["path"]: item for item in list_delivery_artifacts(manager, run_id)}
    assert set(listed) == {"summary.md", "combined.csv", "chart.svg", "chart.png"}

    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert set(archive.namelist()) == {"任务结果.md", "文件清单.md", "manifest.json", *listed}
        file_list = archive.read("文件清单.md").decode("utf-8")
        for path, artifact in listed.items():
            content, _, _ = manager.artifact_content(run_id, artifact["artifact_id"])
            assert archive.read(path) == content
            assert f"`{path}`" in file_list
            assert f"{len(content)} 字节" in file_list
        assert "合并总行数：2" in archive.read("summary.md").decode("utf-8")
        assert "north,10,north.csv" in archive.read("combined.csv").decode("utf-8")
        assert archive.read("chart.png").startswith(b"\x89PNG\r\n\x1a\n")
        assert "not-created.txt" not in file_list
        result = archive.read("任务结果.md").decode("utf-8")
        assert f"运行编号：`{run_id}`" in result
        assert "运行状态：已完成" in result
        assert "合并 CSV 并生成摘要、图表和表格。" in result
        assert "合并总行数：2" in result
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["schema_version"] == 1
        assert manifest["run_id"] == run_id
        assert manifest["status"] == "completed"
        assert manifest["instruction"] == "合并 CSV 并生成摘要、图表和表格。"
        assert "合并总行数：2" in manifest["summary"]
        assert {item["path"]: item for item in manifest["artifacts"]} == listed


def test_cli_exports_task_bundle_and_preserves_selected_export(csv_run, tmp_path, capsys):
    manager, run_id = csv_run
    data_args = ["--data-dir", str(manager.root)]
    assert folder_tasks_main(["artifacts", "list", run_id, *data_args]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert {item["path"] for item in listed} == {
        "summary.md", "combined.csv", "chart.svg", "chart.png",
    }

    output = tmp_path / "exports" / "task-bundle.zip"
    assert folder_tasks_main(["results", "bundle", run_id, str(output), *data_args]) == 0
    console = capsys.readouterr().out
    assert "任务成果归档已导出" in console
    assert "没有可读取的成果" not in console
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == {
            "任务结果.md", "文件清单.md", "manifest.json", *[item["path"] for item in listed],
        }
        assert json.loads(archive.read("manifest.json"))["run_id"] == run_id
        for artifact in listed:
            expected, _, _ = manager.artifact_content(run_id, artifact["artifact_id"])
            assert archive.read(artifact["path"]) == expected

    selected_output = tmp_path / "exports" / "selected-bundle.zip"
    selected = [item for item in listed if item["path"] in {"summary.md", "combined.csv"}]
    selection_args = [
        value for item in selected for value in ["--artifact-id", item["artifact_id"]]
    ]
    assert folder_tasks_main([
        "artifacts", "export", run_id, str(selected_output), *selection_args, *data_args,
    ]) == 0
    assert "成果包已导出" in capsys.readouterr().out
    with zipfile.ZipFile(selected_output) as archive:
        assert set(archive.namelist()) == {
            "交付说明.md", "文件清单.md", "summary.md", "combined.csv",
        }
        for artifact in selected:
            expected, _, _ = manager.artifact_content(run_id, artifact["artifact_id"])
            assert archive.read(artifact["path"]) == expected


def test_zero_byte_artifact_is_listed_and_preserved_in_bundle(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "0" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(run_id, [GeneratedFile("empty.txt", "text/plain", b"")])
    manager = FolderTaskManager(manager.root)

    artifact, = list_delivery_artifacts(manager, run_id)
    assert artifact["path"] == "empty.txt"
    assert artifact["size"] == 0
    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert set(archive.namelist()) == {
            "任务结果.md", "文件清单.md", "manifest.json", "empty.txt",
        }
        assert archive.read("empty.txt") == b""
        assert "`empty.txt` | 文本 | 0 字节" in archive.read("文件清单.md").decode("utf-8")
        assert json.loads(archive.read("manifest.json"))["artifacts"] == [artifact]


def test_cli_bundle_without_artifacts_exports_only_explicit_task_records(tmp_path, capsys):
    manager = FolderTaskManager(tmp_path / "runs")
    run = manager.start_run(
        "合并 CSV",
        attachments=[{
            "path": "only.csv",
            "media_type": "text/csv",
            "content_base64": base64.b64encode(b"region,amount\nnorth,10\n").decode("ascii"),
        }],
        execution="local",
    )
    run_id = run["run_id"]
    manager.wait(run_id, timeout=10)
    assert manager.get_run(run_id)["status"] == "failed"
    assert list_delivery_artifacts(manager, run_id) == []

    with pytest.raises(ValueError, match="至少选择一个成果文件"):
        create_delivery_bundle(manager, run_id, [])

    output = tmp_path / "empty-bundle.zip"
    assert folder_tasks_main([
        "results", "bundle", run_id, str(output), "--data-dir", str(manager.root),
    ]) == 0
    console = capsys.readouterr().out
    assert "任务成果归档已导出" in console
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == {"任务结果.md", "文件清单.md", "manifest.json"}
        result = archive.read("任务结果.md").decode("utf-8")
        assert "运行状态：失败" in result
        assert "## 无产物说明" in result
        assert "不代表已生成可交付成果" in result
        assert "清单为空" in archive.read("文件清单.md").decode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["status"] == "failed"
        assert manifest["instruction"] == "合并 CSV"
        assert manifest["artifacts"] == []


def test_task_bundle_includes_completed_document_results(tmp_path, monkeypatch):
    def run_selected(documents, instruction, *, status_callback, **kwargs):
        return {"documents": {
            document.document_id: {"status": "succeeded", "text": "已保存的文档处理结果"}
            for document in documents
        }}

    monkeypatch.setattr("omniagent.folder_tasks.manager.run_documents", run_selected)
    manager = FolderTaskManager(tmp_path / "runs")
    run = manager.start_run("总结文档", [{"path": "report.md", "content": "Source"}])
    run_id = run["run_id"]
    manager.wait(run_id, timeout=10)

    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        result_path = "results/report.md.result.md"
        assert set(archive.namelist()) == {
            "任务结果.md", "文件清单.md", "manifest.json", result_path,
        }
        assert archive.read(result_path).decode("utf-8") == "已保存的文档处理结果"
        assert result_path in archive.read("任务结果.md").decode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["instruction"] == "总结文档"
        assert manifest["documents"] == [{
            "path": "report.md", "status": "succeeded", "result": result_path, "error": None,
        }]
        assert [item["path"] for item in manifest["artifacts"]] == [result_path]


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
