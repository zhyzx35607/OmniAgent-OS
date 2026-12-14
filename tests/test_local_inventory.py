from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from omniagent.file_tasks.local_inventory import inventory_artifacts, scan_directory
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler


def test_scan_directory_skips_symlinks_and_builds_classified_artifacts(tmp_path):
    source = tmp_path / "source"
    documents = source / "nested"
    documents.mkdir(parents=True)
    (documents / "notes|draft.MD").write_text("notes", encoding="utf-8")
    (source / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (source / "opaque.bin").write_bytes(b"\x00\x01")
    (source / "linked.txt").symlink_to(source / "table.csv")
    (source / "linked-directory").symlink_to(documents, target_is_directory=True)

    entries = scan_directory(source)

    assert [item["path"] for item in entries] == [
        "nested/notes|draft.MD", "opaque.bin", "table.csv"
    ]
    assert all(set(item) == {"path", "size", "modified_at"} for item in entries)
    assert all(item["modified_at"].endswith("Z") for item in entries)
    assert {item["path"]: item["size"] for item in entries} == {
        "nested/notes|draft.MD": 5,
        "opaque.bin": 2,
        "table.csv": 8,
    }

    markdown, csv_file = inventory_artifacts(entries)
    report = markdown.content.decode("utf-8")
    assert "| 文档 | 1 | 5 B |" in report
    assert "| 电子表格 | 1 | 8 B |" in report
    assert "| 其他 | 1 | 2 B |" in report
    assert "nested/notes\\|draft.MD" in report
    rows = list(csv.DictReader(csv_file.content.decode("utf-8").splitlines()))
    assert [(row["path"], row["category"], row["extension"]) for row in rows] == [
        ("nested/notes|draft.MD", "文档", ".md"),
        ("opaque.bin", "其他", ".bin"),
        ("table.csv", "电子表格", ".csv"),
    ]


def test_manager_runs_inventory_locally_without_model_or_file_attachments(
    tmp_path, monkeypatch
):
    import omniagent.folder_tasks.manager as manager_module

    def fail_if_model_called(*_args, **_kwargs):
        raise AssertionError("local inventory must not call the model")

    monkeypatch.setattr(manager_module, "run_documents", fail_if_model_called)
    metadata = [{
        "path": "docs/guide.pdf",
        "size": 17,
        "modified_at": "2026-12-14T00:00:00Z",
    }]
    manager = FolderTaskManager(tmp_path / "workspace")
    run = manager.start_run(
        "Build inventory",
        execution="local",
        local_task="inventory",
        local_task_data=metadata,
    )
    manager.wait(run["run_id"])
    completed = manager.get_run(run["run_id"])

    assert completed["status"] == "completed"
    assert completed["execution"] == "local"
    assert completed["local_task"] == "inventory"
    assert completed["inputs"] == []
    assert json.loads(
        (tmp_path / "workspace" / "runs" / run["run_id"] / "inputs" / "inventory.json")
        .read_text(encoding="utf-8")
    ) == metadata
    artifacts = {item["path"]: item for item in completed["artifacts"]}
    assert set(artifacts) == {"inventory.md", "inventory.csv"}
    assert all(item["status"] == "completed" for item in artifacts.values())
    assert all(item["source_step"] == "本地文件清单" for item in artifacts.values())
    assert "guide.pdf" in manager.artifact_content(
        run["run_id"], artifacts["inventory.md"]["id"]
    )[0].decode("utf-8")
    assert "文档" in manager.artifact_content(
        run["run_id"], artifacts["inventory.csv"]["id"]
    )[0].decode("utf-8")
    reloaded = FolderTaskManager(tmp_path / "workspace")
    persisted = reloaded.get_run(run["run_id"])
    assert persisted["local_task"] == "inventory"
    persisted_artifacts = {item["path"]: item for item in persisted["artifacts"]}
    assert reloaded.artifact_content(
        run["run_id"], persisted_artifacts["inventory.md"]["id"]
    )[0] == manager.artifact_content(
        run["run_id"], artifacts["inventory.md"]["id"]
    )[0]
    assert reloaded.artifact_content(
        run["run_id"], persisted_artifacts["inventory.csv"]["id"]
    )[0] == manager.artifact_content(
        run["run_id"], artifacts["inventory.csv"]["id"]
    )[0]


def test_manager_rejects_invalid_inventory_metadata_and_execution(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    valid = [{
        "path": "guide.txt",
        "size": 1,
        "modified_at": "2026-12-14T00:00:00Z",
    }]
    for invalid_entries in (
        [{**valid[0], "path": "../outside.txt"}],
        [{**valid[0], "size": True}],
        [{**valid[0], "modified_at": "not-a-date"}],
        [valid[0], valid[0]],
    ):
        with pytest.raises(ValueError):
            manager.start_run(
                "Build inventory",
                execution="local",
                local_task="inventory",
                local_task_data=invalid_entries,
            )

    with pytest.raises(ValueError, match="local execution"):
        manager.start_run(
            "Build inventory",
            execution="agent",
            local_task="inventory",
            local_task_data=valid,
        )
    with pytest.raises(ValueError, match="requires a local task"):
        manager.start_run(
            "Build inventory", execution="local", local_task_data=valid
        )


def test_inventory_api_scans_server_sample_and_rejects_client_metadata(
    tmp_path, monkeypatch
):
    import omniagent.folder_tasks.manager as manager_module

    monkeypatch.setattr(
        manager_module,
        "run_documents",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("local inventory must not call the model")
        ),
    )
    manager = FolderTaskManager(tmp_path / "workspace")
    handler = type("InventoryHandler", (FolderTaskHandler,), {
        "manager": manager,
        "log_message": lambda *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        request = Request(
            base_url + "/api/runs/local-inventory-demo",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=5) as response:
            assert response.status == 201
            run = json.load(response)
        manager.wait(run["run_id"], timeout=5)
        detail_request = urlopen(base_url + f"/api/runs/{run['run_id']}", timeout=5)
        with detail_request as response:
            detail = json.load(response)
        assert detail["status"] == "completed"
        assert detail["local_task"] == "inventory"
        assert [item["path"] for item in detail["local_inventory"]] == [
            "budget.csv", "documents/readme.md"
        ]
        assert Path(detail["output_directory"]).is_dir()
        assert {artifact["path"] for artifact in detail["artifacts"]} == {
            "inventory.md", "inventory.csv"
        }

        manager = FolderTaskManager(manager.root)
        handler.manager = manager
        reloaded_request = urlopen(
            base_url + f"/api/runs/{run['run_id']}", timeout=5
        )
        with reloaded_request as response:
            reloaded = json.load(response)
        assert reloaded["local_inventory"] == detail["local_inventory"]
        assert reloaded["output_directory"] == detail["output_directory"]

        demo_with_client_path = Request(
            base_url + "/api/runs/local-inventory-demo",
            data=json.dumps({"path": str(tmp_path)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(HTTPError) as error:
            urlopen(demo_with_client_path, timeout=5)
        assert error.value.code == 400

        invalid_requests = (
            {
                "instruction": "Build inventory",
                "execution": "local",
                "local_task": "inventory",
                "local_task_data": [{
                    "path": "docs/guide.pdf",
                    "size": 17,
                    "modified_at": "2026-12-14T00:00:00Z",
                }],
            },
            {"instruction": "Build inventory", "local_task": None},
        )
        for body in invalid_requests:
            bad_request = Request(
                base_url + "/api/runs",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with pytest.raises(HTTPError) as error:
                urlopen(bad_request, timeout=5)
            assert error.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_inventory_cli_exports_artifacts_and_rejects_overlapping_directories(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = tmp_path / "source"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "guide.txt").write_text("guide", encoding="utf-8")
    output = tmp_path / "output"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (str(root / "src"), environment.get("PYTHONPATH", "")) if item
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.cli",
            "file-tasks",
            "inventory",
            "--input",
            str(source),
            "--out",
            str(output),
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    response = json.loads(result.stdout)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert response["status"] == "completed"
    assert manifest["file_count"] == 1
    assert {item["path"] for item in manifest["artifacts"]} == {
        "inventory.md", "inventory.csv"
    }
    assert "nested/guide.txt" in (output / "inventory.md").read_text(encoding="utf-8")
    with zipfile.ZipFile(output / "results.zip") as bundle:
        assert set(bundle.namelist()) == {"inventory.md", "inventory.csv"}

    from omniagent.file_tasks.cli import run_inventory

    with pytest.raises(ValueError, match="must be separate"):
        run_inventory(str(source), str(source / "output"))
    with pytest.raises(ValueError, match="must be separate"):
        run_inventory(str(source), str(tmp_path))
    with pytest.raises(ValueError, match="must be separate"):
        run_inventory(str(source / "nested"), str(source))
    with pytest.raises(ValueError, match="input path is not a directory"):
        run_inventory(str(source / "nested" / "guide.txt"), str(tmp_path / "other-output"))
