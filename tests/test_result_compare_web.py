from __future__ import annotations

import json
import os
import subprocess
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler


def _request(base_url: str, path: str, method: str = "GET", body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method=method,
    )
    with urlopen(request) as response:
        return response.headers, response.read()


def _snapshot_runs(data_dir: Path) -> dict[str, tuple[bytes, int]]:
    return {
        path.relative_to(data_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted((data_dir / "runs").rglob("*"))
        if path.is_file()
    }


def _completed_runs(manager: FolderTaskManager, monkeypatch) -> tuple[str, str]:
    import omniagent.folder_tasks.manager as manager_module

    def finish(documents, instruction, **kwargs):
        return {
            "documents": {
                document.document_id: {
                    "status": "succeeded",
                    "text": f"Result for {document.path}: {instruction}",
                }
                for document in documents
            }
        }

    monkeypatch.setattr(manager_module, "run_documents", finish)
    ids = []
    tasks = (
        ("Write a concise brief", "Input one"),
        ("Write a warm brief", "Input two"),
    )
    for instruction, content in tasks:
        run = manager.start_run(instruction, [{"path": "brief.txt", "content": content}])
        manager.wait(run["run_id"])
        ids.append(run["run_id"])
    return ids[0], ids[1]


def _workflow_runs_with_different_outcomes(
    manager: FolderTaskManager, monkeypatch
) -> tuple[str, str]:
    import omniagent.folder_tasks.manager as manager_module

    attempts = 0

    def finish(documents, instruction, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("deliberate workflow failure")
        return {
            "documents": {
                document.document_id: {
                    "status": "succeeded",
                    "text": f"Result for {document.path}: updated input",
                }
                for document in documents
            }
        }

    monkeypatch.setattr(manager_module, "run_documents", finish)
    ids = []
    for content in ("original input", "updated input"):
        run = manager.start_run(
            "Write a concise brief", [{"path": "brief.txt", "content": content}]
        )
        manager.wait(run["run_id"])
        ids.append(run["run_id"])
    return ids[0], ids[1]


def test_workspace_saves_and_reopens_comparison_notes_preference_and_html(tmp_path, monkeypatch):
    manager = FolderTaskManager(tmp_path / "workspace")
    left_id, right_id = _completed_runs(manager, monkeypatch)
    saved_runs = _snapshot_runs(manager.root)

    def unexpected_manager_read(*args, **kwargs):
        raise AssertionError("comparison routes must not reconcile or execute saved runs")

    for method in ("get_run", "result_text", "_reconcile_approvals", "_launch"):
        monkeypatch.setattr(manager, method, unexpected_manager_read)

    handler = type("ComparisonHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        _, runs_bytes = _request(base, "/api/result-comparisons/runs")
        assert {item["run_id"] for item in json.loads(runs_bytes)["runs"]} == {left_id, right_id}
        _, created_bytes = _request(
            base,
            "/api/result-comparisons",
            "POST",
            {"left_run_id": left_id, "right_run_id": right_id},
        )
        comparison = json.loads(created_bytes)
        _, saved_bytes = _request(
            base,
            f"/api/result-comparisons/{comparison['id']}",
            "PATCH",
            {"notes": "Choose the warmer tone.", "preferred_run_id": right_id},
        )
        saved = json.loads(saved_bytes)
        assert saved["notes"] == "Choose the warmer tone."
        assert saved["preferred_run_id"] == right_id
        _, reopened_bytes = _request(base, f"/api/result-comparisons/{comparison['id']}")
        reopened = json.loads(reopened_bytes)
        assert reopened["notes"] == saved["notes"]
        assert reopened["preferred_run_id"] == right_id
        headers, html_bytes = _request(base, f"/api/result-comparisons/{comparison['id']}/export")
        assert headers.get_content_type() == "text/html"
        assert b"Choose the warmer tone." in html_bytes
        assert b"Write a concise brief" in html_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    assert _snapshot_runs(manager.root) == saved_runs


def test_workspace_compares_workflow_inputs_outcomes_and_links(tmp_path, monkeypatch):
    manager = FolderTaskManager(tmp_path / "workspace")
    failed_id, completed_id = _workflow_runs_with_different_outcomes(manager, monkeypatch)
    completed_at = {
        run_id: json.loads(
            (manager.root / "runs" / run_id / "state.json").read_text(encoding="utf-8")
        )["completed_at"]
        for run_id in (failed_id, completed_id)
    }
    handler = type("ComparisonHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        _, runs_bytes = _request(base, "/api/result-comparisons/runs")
        runs = {item["run_id"]: item for item in json.loads(runs_bytes)["runs"]}
        assert runs[failed_id]["status"] == "failed"
        assert runs[completed_id]["status"] == "completed"
        assert runs[failed_id]["completed_at"] == completed_at[failed_id]
        assert runs[completed_id]["completed_at"] == completed_at[completed_id]

        _, comparison_bytes = _request(
            base,
            "/api/result-comparisons",
            "POST",
            {"left_run_id": failed_id, "right_run_id": completed_id},
        )
        comparison = json.loads(comparison_bytes)
        left, right = comparison["left"], comparison["right"]
        assert left["status"] == "failed"
        assert right["status"] == "completed"
        assert left["completed_at"] == completed_at[failed_id]
        assert right["completed_at"] == completed_at[completed_id]
        assert left["inputs"][0]["text"] == "original input"
        assert right["inputs"][0]["text"] == "updated input"
        assert left["instruction"] == right["instruction"] == "Write a concise brief"
        assert "Result for brief.txt: updated input" in right["summary"]
        assert left["metrics"]["elapsed_seconds"] >= 0
        assert right["metrics"]["elapsed_seconds"] >= 0
        assert left["detail_url"] == f"/folder-tasks?run_id={failed_id}"
        assert right["detail_url"] == f"/folder-tasks?run_id={completed_id}"

        result = next(
            item
            for item in comparison["artifacts"]
            if item["path"].endswith("brief.txt.result.md")
        )
        assert result["status"] == "added"
        assert result["right"]["download_url"].startswith(f"/api/runs/{completed_id}/")
        with urlopen(base + result["right"]["download_url"]) as response:
            assert "Result for brief.txt: updated input" in response.read().decode("utf-8")
        _, detail_bytes = _request(base, f"/api/runs/{completed_id}")
        assert json.loads(detail_bytes)["run_id"] == completed_id
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_binary_comparison_downloads_exact_bytes_only_from_the_registered_run(tmp_path):
    root = tmp_path / "workspace"
    fixtures = (("1" * 16, "a" * 16, b"\x00old\xff"), ("2" * 16, "b" * 16, b"\x00new\xfe"))
    for run_id, artifact_id, content in fixtures:
        run_dir = root / "runs" / run_id
        (run_dir / "artifacts").mkdir(parents=True)
        (run_dir / "artifacts" / f"{artifact_id}.blob").write_bytes(content)
        (run_dir / "instruction.txt").write_text("Synthetic binary boundary fixture.")
        (run_dir / "state.json").write_text(json.dumps({
            "schema_version": 1, "run_id": run_id, "status": "completed",
            "favorite": False, "file_task": True, "inputs": [], "documents": [],
            "artifacts": [{
                "id": artifact_id, "path": "payload.bin", "status": "completed",
                "size": len(content), "media_type": "application/octet-stream",
            }],
        }), encoding="utf-8")
    before = _snapshot_runs(root)
    manager = FolderTaskManager(root)
    handler = type("ComparisonHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        _, body = _request(base, "/api/result-comparisons", "POST", {
            "left_run_id": fixtures[0][0], "right_run_id": fixtures[1][0],
        })
        artifact, = json.loads(body)["artifacts"]
        assert (artifact["path"], artifact["kind"], artifact["status"]) == (
            "payload.bin", "binary", "changed",
        )
        assert artifact["diff"] is None
        for side, (run_id, artifact_id, content) in zip(("left", "right"), fixtures, strict=True):
            assert "text" not in artifact[side] and "data_url" not in artifact[side]
            expected_url = f"/api/runs/{run_id}/artifacts/{artifact_id}/download"
            assert artifact[side]["download_url"] == expected_url
            headers, downloaded = _request(base, expected_url)
            assert downloaded == content
            assert headers.get_content_type() == "application/octet-stream"
            assert headers["Content-Length"] == str(len(content))
            assert headers["Content-Disposition"] == "attachment; filename*=UTF-8''payload.bin"
        for run_id, foreign_id in ((fixtures[0][0], fixtures[1][1]),
                                   (fixtures[1][0], fixtures[0][1])):
            for action in ("download", "preview"):
                with pytest.raises(HTTPError) as denied:
                    _request(base, f"/api/runs/{run_id}/artifacts/{foreign_id}/{action}")
                assert denied.value.code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert _snapshot_runs(root) == before


def test_omniagent_compare_cli_writes_portable_html_for_saved_runs(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    manager = FolderTaskManager(tmp_path / "workspace")
    left_id, right_id = _completed_runs(manager, monkeypatch)
    output = tmp_path / "comparison.html"
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (str(root / "src"), environment.get("PYTHONPATH", "")) if item
    )
    result = subprocess.run(
        [
            sys.executable, "-m", "omniagent.cli", "compare", left_id, right_id,
            "--data-dir", str(tmp_path / "workspace"), "--notes", "Good structure",
            "--prefer", "right", "--html", str(output),
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    comparison = json.loads(result.stdout.split("\nHTML summary:", 1)[0])
    assert comparison["preferred_run_id"] == right_id
    assert comparison["notes"] == "Good structure"
    assert "left" not in comparison
    assert {item["path"] for item in comparison["artifacts"]} == {
        "results/brief.txt.result.md"
    }
    assert "Write a warm brief" in output.read_text(encoding="utf-8")

    selection = subprocess.run(
        [
            sys.executable, "-m", "omniagent.cli", "compare", left_id, right_id,
            "--data-dir", str(tmp_path / "workspace"), "--prefer", "left",
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert selection.returncode == 0, selection.stderr
    assert json.loads(selection.stdout)["preferred_run_id"] == left_id
