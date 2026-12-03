from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.runner import FolderDocument, run_documents
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.router import LLMRouter


class DocumentProvider:
    def generate(self, prompt: str, **options: object) -> str:
        source = prompt.split("Source document: ", 1)[1].splitlines()[0]
        return f"Finished deliverable for {source}"


def test_supervisor_runs_one_instruction_for_each_source(tmp_path):
    documents = [
        FolderDocument.create("north.md", "North meeting"),
        FolderDocument.create("south.txt", "South meeting"),
    ]
    result = run_documents(
        documents,
        "List action items",
        run_id="batch-test",
        event_store=tmp_path / "events.sqlite",
        router_factory=lambda: LLMRouter({"test-provider": DocumentProvider()}),
    )

    assert {outcome["text"] for outcome in result["documents"].values()} == {
        "Finished deliverable for north.md",
        "Finished deliverable for south.txt",
    }
    assert set(result["execution"]["states"].values()) == {"succeeded"}


def test_module_cli_propagates_failure_exit_status(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        item for item in (str(root / "src"), env.get("PYTHONPATH", "")) if item
    )
    result = subprocess.run(
        [
            sys.executable, "-m", "omniagent.folder_tasks", "run",
            "--input", str(tmp_path / "missing"),
            "--instruction-file", str(tmp_path / "instruction.md"),
            "--out", str(tmp_path / "out"),
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0


def test_retry_keeps_completed_result_and_packages_current_outcomes(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module

    invocations = []

    def run_selected(documents, instruction, *, status_callback, **kwargs):
        invocations.append([document.document_id for document in documents])
        outcomes = {}
        for document in documents:
            status_callback(document.document_id, "running", None)
            if document.path == "b.md" and len(invocations) == 1:
                outcomes[document.document_id] = {
                    "status": "failed",
                    "error": {"type": "provider_error", "message": "temporary"},
                }
            else:
                outcomes[document.document_id] = {
                    "status": "succeeded",
                    "text": f"Result for {document.path}",
                }
        return {"documents": outcomes}

    monkeypatch.setattr(manager_module, "run_documents", run_selected)
    manager = FolderTaskManager(tmp_path / "data")
    run = manager.start_run("extract actions", [
        {"path": "a.md", "content": "Source A"},
        {"path": "b.md", "content": "Source B"},
    ])
    manager.wait(run["run_id"])
    first_id = run["documents"][0]["id"]
    retry_id = run["documents"][1]["id"]
    assert re.fullmatch(r"[0-9a-f]{16}", first_id)
    assert re.fullmatch(r"[0-9a-f]{16}", retry_id)
    handler = type("TestFolderTaskHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        result_url = f"{base_url}/api/runs/{run['run_id']}/documents/{first_id}/result"
        with urlopen(result_url) as response:
            completed_before_retry = response.read().decode("utf-8")
        retry_url = f"{base_url}/api/runs/{run['run_id']}/documents/{retry_id}/retry"
        with urlopen(Request(retry_url, method="POST")) as response:
            assert response.status == 202
            assert json.loads(response.read())["run_id"] == run["run_id"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    manager.wait(run["run_id"])

    updated = manager.get_run(run["run_id"])
    assert [item["status"] for item in updated["documents"]] == ["succeeded", "succeeded"]
    assert invocations[1] == [retry_id]
    completed_after_retry, _ = manager.result_text(run["run_id"], first_id)
    assert completed_after_retry == completed_before_retry
    with zipfile.ZipFile(io.BytesIO(manager.results_zip(run["run_id"]))) as bundle:
        assert len([name for name in bundle.namelist() if name.endswith(".result.md")]) == 2
