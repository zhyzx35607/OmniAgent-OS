import base64
import io
import json
import os
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_output_gallery import ArtifactViewer
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore, submit_recipe
from omniagent.trace import EventLedger


def test_local_csv_run_detail_exposes_artifacts_for_preview_and_download(tmp_path):
    root = Path(__file__).resolve().parents[1]
    fixture_dir = root / "examples" / "delivery_bundles" / "image"
    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("GalleryHandler", (FolderTaskHandler,), {
        "manager": manager,
        "log_message": lambda *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        attachments = [
            {
                "path": path.name,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
            }
            for path in sorted(fixture_dir.glob("*.csv"))
        ]
        request = Request(
            f"{base_url}/api/runs",
            data=json.dumps({
                "instruction": "合并 CSV 并生成摘要、图表和表格。",
                "attachments": attachments,
                "execution": "local",
                "declared_artifacts": [
                    {
                        "path": "combined.csv",
                        "display_name": "汇总 CSV",
                        "source_step": "csv-summary",
                        "source_step_name": "CSV 本地汇总",
                    },
                    {
                        "path": "not-created.png",
                        "display_name": "待生成图表",
                        "source_step": "chart",
                        "source_step_name": "生成图表",
                    },
                ],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=30) as response:
            assert response.status == 201
            run_id = json.load(response)["run_id"]
        manager.wait(run_id, timeout=30)

        with urlopen(f"{base_url}/api/runs/{run_id}", timeout=30) as response:
            detail = json.load(response)
        assert detail["status"] == "completed", detail
        assert detail["run_id"] == run_id
        artifacts = {item["path"]: item for item in detail["artifacts"]}
        assert set(artifacts) == {
            "summary.md", "chart.svg", "chart.png", "combined.csv", "not-created.png"
        }
        assert {
            item["kind"] for item in artifacts.values() if item["status"] == "completed"
        } == {"markdown", "image", "csv"}
        assert artifacts["combined.csv"]["source_step"] == "csv-summary"
        assert artifacts["combined.csv"]["source_step_name"] == "CSV 本地汇总"
        assert artifacts["combined.csv"]["display_name"] == "汇总 CSV"
        assert artifacts["summary.md"]["source_step"] == "CSV 本地汇总"
        missing = artifacts["not-created.png"]
        assert missing["status"] == "missing"
        assert missing["source_step"] == "chart"
        assert missing["source_step_name"] == "生成图表"
        assert missing["display_name"] == "待生成图表"
        assert missing["artifact_id"] is None
        assert "preview_url" not in missing and "download_url" not in missing

        for artifact in artifacts.values():
            if artifact["status"] == "missing":
                continue
            assert artifact["status"] == "completed"
            assert artifact["id"] == artifact["artifact_id"]
            expected, _, media_type = manager.artifact_content(
                run_id, artifact["artifact_id"]
            )
            with urlopen(base_url + artifact["preview_url"], timeout=5) as response:
                assert response.headers["Content-Type"].startswith(media_type)
                assert response.headers["Content-Disposition"].startswith("inline;")
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                assert "sandbox" in response.headers["Content-Security-Policy"]
                assert response.read() == expected
            with urlopen(base_url + artifact["download_url"], timeout=5) as response:
                assert response.headers["Content-Disposition"].startswith("attachment;")
                assert response.read() == expected
        png = artifacts["chart.png"]
        png_content, _, png_media_type = manager.artifact_content(run_id, png["artifact_id"])
        assert png_media_type == "image/png"
        assert png_content.startswith(b"\x89PNG\r\n\x1a\n")

        combined = artifacts["combined.csv"]
        blob = manager._run_dir(run_id) / "artifacts" / f"{combined['artifact_id']}.blob"
        blob.rename(tmp_path / "moved-combined.blob")
        assert (manager._run_dir(run_id) / "workspace" / "combined.csv").is_file()
        with urlopen(f"{base_url}/api/runs/{run_id}", timeout=5) as response:
            updated = json.load(response)["artifacts"]
        missing_combined, = [item for item in updated if item["path"] == "combined.csv"]
        assert missing_combined["status"] == "missing"
        assert missing_combined["missing_reason"] == "文件已移走或无法读取"
        for field in ("artifact_id", "kind", "size", "generated_at", "display_name", "source_step"):
            assert missing_combined[field] == combined[field]
        assert "preview_url" not in missing_combined and "download_url" not in missing_combined
        never_generated, = [item for item in updated if item["path"] == "not-created.png"]
        assert "missing_reason" not in never_generated
        with urlopen(f"{base_url}/api/runs/{run_id}/artifacts.zip", timeout=5) as response:
            with zipfile.ZipFile(io.BytesIO(response.read())) as archive:
                assert "combined.csv" not in archive.namelist()
                assert archive.read("chart.png") == png_content
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_task_recipe_run_detail_exposes_text_artifact_preview_and_download(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("GalleryHandler", (FolderTaskHandler,), {
        "manager": manager,
        "log_message": lambda *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        store = TaskRecipeStore(manager.root / "task-recipes")
        recipe = TaskRecipe.create(
            name="生成说明",
            instruction_template="整理以下内容：{{document}}",
            fields=[RecipeField("document", "文本")],
        )
        store.save(recipe)
        result = submit_recipe(
            recipe,
            {"document": "真实工作流产物。"},
            trace_path=manager.root / "task-recipe-traces.sqlite",
            scheduler_path=manager.root / "task-recipe-scheduler.sqlite",
            artifacts_path=manager.root / "task-recipe-artifacts",
            approved=True,
            offline=True,
        )
        store.record_run(recipe.id, result)

        with urlopen(f"{base_url}/api/runs/{result['run_id']}", timeout=30) as response:
            detail = json.load(response)
        assert detail["status"] == "completed"
        assert detail["run_id"] == result["run_id"]
        artifact, = detail["artifacts"]
        assert artifact["name"] == "result.txt"
        assert artifact["kind"] == "text"
        assert artifact["source_step"] == "模型生成"
        expected = result["output"].encode("utf-8")

        with urlopen(base_url + artifact["preview_url"], timeout=5) as response:
            assert response.headers["Content-Disposition"].startswith("inline;")
            assert response.read() == expected
        with urlopen(base_url + artifact["download_url"], timeout=5) as response:
            assert response.headers["Content-Disposition"].startswith("attachment;")
            assert response.read() == expected

        bundle_request = Request(
            f"{base_url}/api/runs/{result['run_id']}/delivery-bundle",
            data=json.dumps({"artifact_ids": [artifact["artifact_id"]]}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(bundle_request, timeout=5) as response:
            with zipfile.ZipFile(io.BytesIO(response.read())) as bundle:
                assert bundle.read("result.txt") == expected

        viewer = ArtifactViewer(manager)
        (_, reference), = viewer._recipe_artifacts(result["run_id"])
        artifact_store = FileArtifactStore(manager.root / "task-recipe-artifacts")
        artifact_store._path(reference["digest"]).rename(tmp_path / "moved-recipe.blob")
        assert viewer.list_artifacts(result["run_id"]) == []
        missing, = viewer.list_artifacts(result["run_id"], include_missing=True)
        assert missing["status"] == "missing"
        assert missing["missing_reason"] == "文件已移走或无法读取"
        for field in ("artifact_id", "path", "kind", "size", "generated_at", "source_step"):
            assert missing[field] == artifact[field]
        with pytest.raises(ValueError, match="没有可交付"):
            viewer.export_run(result["run_id"])

        with urlopen(f"{base_url}/api/runs/{result['run_id']}", timeout=5) as response:
            missing_detail, = json.load(response)["artifacts"]
        assert missing_detail["status"] == "missing"
        assert "preview_url" not in missing_detail and "download_url" not in missing_detail
        for action in ("preview", "download"):
            with pytest.raises(HTTPError) as failure:
                urlopen(base_url + artifact[f"{action}_url"], timeout=5)
            assert failure.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_persisted_plain_text_artifact_retains_type_source_and_content(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "a" * 16
    (tmp_path / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
    }
    content = "运行结束后可直接阅读的文本。\n".encode()
    manager._store_file_artifacts(
        run_id,
        [GeneratedFile("说明.txt", "Text/Plain; charset=utf-8", content)],
        source_step="生成说明",
    )
    manager._runs[run_id]["artifacts"][0]["created_at"] = "2025-01-02T03:04:05+08:00"
    manager._save(manager._runs[run_id])

    viewer = ArtifactViewer(FolderTaskManager(tmp_path))
    artifact, = viewer.list_artifacts(run_id)
    assert artifact["kind"] == "text"
    assert artifact["source_step"] == "生成说明"
    assert artifact["generated_at"] == "2025-01-01T19:04:05Z"
    assert viewer.read_artifact(run_id, artifact["artifact_id"]) == (
        content, "说明.txt", "Text/Plain; charset=utf-8"
    )


def test_artifact_generation_time_falls_back_to_blob_modification_time(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "c" * 16
    (tmp_path / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(
        run_id,
        [GeneratedFile("说明.txt", "text/plain", "文件内容".encode())],
        source_step="生成说明",
    )
    manager._runs[run_id]["artifacts"][0].pop("created_at")
    blob = next((tmp_path / "runs" / run_id / "artifacts").glob("*.blob"))
    os.utime(blob, (1_700_000_000, 1_700_000_000))

    artifact, = ArtifactViewer(manager).list_artifacts(run_id)
    assert artifact["generated_at"] == "2023-11-14T22:13:20Z"


def test_missing_registered_artifact_is_visible_but_not_readable_or_exportable(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "e" * 16
    (tmp_path / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
        "declared_artifacts": [],
    }
    content = b"name,amount\nA,10\n"
    manager._store_file_artifacts(
        run_id, [GeneratedFile("combined.csv", "text/csv", content)], source_step="csv-step"
    )
    record = manager._runs[run_id]["artifacts"][0]
    blob = tmp_path / "runs" / run_id / "artifacts" / f"{record['id']}.blob"
    blob.unlink()

    viewer = ArtifactViewer(manager)
    assert viewer.list_artifacts(run_id) == []
    artifact, = viewer.list_artifacts(run_id, include_missing=True)
    assert artifact["artifact_id"] == record["id"]
    assert artifact["path"] == "combined.csv"
    assert artifact["kind"] == "csv"
    assert artifact["source_step"] == "csv-step"
    assert artifact["size"] == len(content)
    assert artifact["generated_at"] is not None
    assert artifact["status"] == "missing"
    assert artifact["missing_reason"] == "文件已移走或无法读取"
    with pytest.raises(KeyError):
        viewer.read_artifact(run_id, artifact["artifact_id"])
    with pytest.raises(ValueError, match="没有可交付"):
        viewer.export_run(run_id)

    handler = type("GalleryHandler", (FolderTaskHandler,), {
        "manager": manager,
        "log_message": lambda *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(f"{base_url}/api/runs/{run_id}", timeout=5) as response:
            detail_artifact, = json.load(response)["artifacts"]
        assert detail_artifact["status"] == "missing"
        assert "preview_url" not in detail_artifact
        assert "download_url" not in detail_artifact

        for action in ("preview", "download"):
            with pytest.raises(HTTPError) as failure:
                urlopen(
                    f"{base_url}/api/runs/{run_id}/artifacts/{record['id']}/{action}",
                    timeout=5,
                )
            assert failure.value.code == 404

        with pytest.raises(HTTPError) as failure:
            urlopen(f"{base_url}/api/runs/{run_id}/artifacts.zip", timeout=5)
        assert failure.value.code == 409
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_missing_document_result_preserves_identity_without_inventing_metadata(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "f" * 16
    result_dir = manager._run_dir(run_id) / "results"
    result_dir.mkdir(parents=True)
    result = result_dir / "document-result.md"
    content = "已保存的文档结果".encode()
    result.write_bytes(content)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "artifacts": [],
        "documents": [{
            "id": "document-id",
            "path": "notes/report.md",
            "status": "succeeded",
            "source_step": "总结文档",
            "result_file": result.name,
        }],
    }
    viewer = ArtifactViewer(manager)
    artifact, = viewer.list_artifacts(run_id)
    assert artifact["path"] == "results/notes/report.md.result.md"
    assert artifact["kind"] == "markdown"
    assert viewer.read_artifact(run_id, artifact["artifact_id"]) == (
        content, "report.md.result.md", "text/markdown"
    )
    with zipfile.ZipFile(io.BytesIO(viewer.export_run(run_id))) as archive:
        assert archive.read(artifact["path"]) == content

    result.rename(tmp_path / "moved-document-result.md")

    assert viewer.list_artifacts(run_id) == []
    missing, = viewer.list_artifacts(run_id, include_missing=True)
    for field in ("artifact_id", "path", "kind", "source_step"):
        assert missing[field] == artifact[field]
    assert missing["size"] is None
    assert missing["generated_at"] is None
    assert missing["status"] == "missing"
    assert missing["missing_reason"] == "文件已移走或无法读取"
    with pytest.raises(KeyError):
        viewer.read_artifact(run_id, artifact["artifact_id"])
    with pytest.raises(ValueError, match="没有可交付"):
        viewer.export_run(run_id)


@pytest.mark.parametrize("operation", ["open", "stat"])
def test_unreadable_artifact_is_missing_and_unknown_time_stays_unknown(
    tmp_path, monkeypatch, operation
):
    manager = FolderTaskManager(tmp_path)
    run_id = "a" * 16
    artifact_dir = manager._run_dir(run_id) / "artifacts"
    artifact_dir.mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}
    content = b"registered content"
    manager._store_file_artifacts(
        run_id, [GeneratedFile("report.txt", "text/plain", content)], source_step="write-report"
    )
    record = manager._runs[run_id]["artifacts"][0]
    record.pop("created_at")
    blob = artifact_dir / f"{record['id']}.blob"
    original = getattr(Path, operation)

    def unreadable_file(path, *args, **kwargs):
        if path == blob:
            raise PermissionError("artifact is not readable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, operation, unreadable_file)
    viewer = ArtifactViewer(manager)
    assert viewer.list_artifacts(run_id) == []
    missing, = viewer.list_artifacts(run_id, include_missing=True)
    assert missing["artifact_id"] == record["id"]
    assert missing["path"] == "report.txt"
    assert missing["kind"] == "text"
    assert missing["source_step"] == "write-report"
    assert missing["size"] == len(content)
    assert missing["generated_at"] is None
    assert missing["status"] == "missing"
    assert missing["missing_reason"] == "文件已移走或无法读取"
    with pytest.raises(KeyError):
        viewer.read_artifact(run_id, record["id"])
    with pytest.raises(ValueError, match="没有可交付"):
        viewer.export_run(run_id)


@pytest.mark.parametrize("path", [
    "../outside.txt", "/outside.txt", "C:report.txt", "C:/report.txt",
    "nested\\report.txt", "nested//report.txt", "nested/./report.txt",
    "report\0.txt", "report\n.txt",
])
def test_missing_listing_still_filters_unsafe_registered_output_paths(tmp_path, path):
    manager = FolderTaskManager(tmp_path)
    run_id = "b" * 16
    manager._runs[run_id] = {
        "run_id": run_id,
        "artifacts": [{"id": "c" * 16, "path": path, "status": "completed"}],
        "documents": [{
            "id": "document-id", "path": path,
            "status": "succeeded", "result_file": "result.md",
        }],
    }
    viewer = ArtifactViewer(manager)
    assert viewer.list_artifacts(run_id) == []
    assert viewer.list_artifacts(run_id, include_missing=True) == []


@pytest.mark.parametrize("result_file", [
    "", ".", "..", "../result.md", "nested/result.md", "C:result.md",
    "nested\\result.md", "result\0.md", "result\n.md",
])
def test_missing_listing_filters_unsafe_document_storage_names(tmp_path, result_file):
    manager = FolderTaskManager(tmp_path)
    run_id = "c" * 16
    manager._runs[run_id] = {
        "run_id": run_id,
        "documents": [{
            "id": "document-id", "path": "source.md",
            "status": "succeeded", "result_file": result_file,
        }],
    }
    viewer = ArtifactViewer(manager)
    assert viewer.list_artifacts(run_id) == []
    assert viewer.list_artifacts(run_id, include_missing=True) == []


def test_missing_listing_does_not_follow_artifact_or_result_symlinks_outside_storage(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "d" * 16
    run_dir = manager._run_dir(run_id)
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "results").mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"private data")
    artifact_id = "e" * 16
    (run_dir / "artifacts" / f"{artifact_id}.blob").symlink_to(outside)
    (run_dir / "results" / "result.md").symlink_to(outside)
    manager._runs[run_id] = {
        "run_id": run_id,
        "artifacts": [{"id": artifact_id, "path": "report.txt", "status": "completed"}],
        "documents": [{
            "id": "document-id", "path": "source.md",
            "status": "succeeded", "result_file": "result.md",
        }],
    }
    viewer = ArtifactViewer(manager)
    assert viewer.list_artifacts(run_id) == []
    missing = viewer.list_artifacts(run_id, include_missing=True)
    assert len(missing) == 2
    for artifact in missing:
        assert artifact["status"] == "missing"
        with pytest.raises(KeyError):
            viewer.read_artifact(run_id, artifact["artifact_id"])
    with pytest.raises(ValueError, match="没有可交付"):
        viewer.export_run(run_id)


def test_missing_recipe_listing_requires_valid_references_and_matching_scope(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "e" * 16
    reference = ArtifactRef(
        digest="sha256:" + "a" * 64,
        size=19,
        media_type="text/plain",
        producer_run=run_id,
        run_scope=run_id,
        provenance={},
        task_id="write-report",
    ).to_dict()
    EventLedger(manager.root / "task-recipe-traces.sqlite").append(
        run_id, "run.completed", 1_700_000_000,
        {"artifacts": [
            None,
            {"reference": {}},
            {"reference": {**reference, "digest": "../../outside.txt"}},
            {"reference": {**reference, "run_scope": "another-run"}},
            {"reference": reference, "path": "../outside.txt"},
        ]},
    )
    viewer = ArtifactViewer(manager)
    assert viewer.list_artifacts(run_id) == []
    missing, = viewer.list_artifacts(run_id, include_missing=True)
    assert missing["path"] == "result-5.txt"
    assert missing["source_step"] == "write-report"
    assert missing["size"] == 19
    assert missing["generated_at"] == "2023-11-14T22:13:20Z"
    assert missing["status"] == "missing"
    with pytest.raises(KeyError):
        viewer.read_artifact(run_id, missing["artifact_id"])
    with pytest.raises(ValueError, match="没有可交付"):
        viewer.export_run(run_id)


def test_export_run_uses_unique_readme_name_when_artifact_has_reserved_name(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "d" * 16
    (tmp_path / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(
        run_id,
        [GeneratedFile("README_成果说明.md", "text/markdown", "真实成果".encode())],
        source_step="生成说明",
    )

    packet = ArtifactViewer(manager).export_run(run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert archive.namelist() == ["README_成果说明_2.md", "README_成果说明.md"]
        assert archive.read("README_成果说明.md") == "真实成果".encode()


def test_active_artifacts_preview_as_plain_text_and_download_original_files(tmp_path):
    manager = FolderTaskManager(tmp_path)
    run_id = "b" * 16
    (tmp_path / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
    }
    files = [
        GeneratedFile("页面.html", "Text/HTML; charset=utf-8", b"<script>alert(1)</script>"),
        GeneratedFile("页面.xhtml", "application/xhtml+xml", b"<html><script /></html>"),
        GeneratedFile("数据.xml", "application/xml", b"<?xml version='1.0'?><script />"),
        GeneratedFile("文本.xml", "text/xml", b"<root><script /></root>"),
    ]
    manager._store_file_artifacts(run_id, files, source_step="生成网页和数据")
    handler = type("GalleryHandler", (FolderTaskHandler,), {
        "manager": FolderTaskManager(tmp_path),
        "log_message": lambda *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(f"{base_url}/api/runs/{run_id}", timeout=5) as response:
            artifacts = {item["path"]: item for item in json.load(response)["artifacts"]}
        assert set(artifacts) == {file.path for file in files}
        for file in files:
            artifact = artifacts[file.path]
            with urlopen(base_url + artifact["preview_url"], timeout=5) as response:
                assert response.headers["Content-Type"] == "text/plain; charset=utf-8"
                assert response.headers["Content-Disposition"].startswith("inline;")
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                policy = response.headers["Content-Security-Policy"].split("; ")
                assert "default-src 'none'" in policy
                assert "sandbox" in policy
                assert response.read() == file.content
            with urlopen(base_url + artifact["download_url"], timeout=5) as response:
                assert response.headers["Content-Type"] == file.media_type
                assert response.headers["Content-Disposition"].startswith("attachment;")
                assert response.read() == file.content
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
