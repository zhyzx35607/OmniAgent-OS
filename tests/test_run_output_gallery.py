import base64
import io
import json
import os
import threading
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_output_gallery import ArtifactViewer
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore, submit_recipe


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
