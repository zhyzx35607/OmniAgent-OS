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
from omniagent.policy import Policy
from omniagent.router import LLMRouter
from omniagent.trace import EventLedger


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


def test_cli_exports_saved_run_results_zip(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module
    from omniagent.folder_tasks.cli import main as folder_tasks_main

    def run_selected(documents, instruction, *, status_callback, **kwargs):
        outcomes = {}
        for document in documents:
            status_callback(document.document_id, "running", None)
            outcomes[document.document_id] = {
                "status": "succeeded",
                "text": f"Result for {document.path}",
            }
        return {"documents": outcomes}

    monkeypatch.setattr(manager_module, "run_documents", run_selected)
    data_dir = tmp_path / "data"
    manager = FolderTaskManager(data_dir)
    run = manager.start_run("summarize", [{"path": "report.md", "content": "Source"}])
    manager.wait(run["run_id"])

    output = tmp_path / "exports" / "results.zip"
    assert folder_tasks_main([
        "results", "export", run["run_id"], str(output), "--data-dir", str(data_dir)
    ]) == 0

    with zipfile.ZipFile(output) as bundle:
        assert bundle.read("results/report.md.result.md").decode("utf-8") == "Result for report.md"
        manifest = json.loads(bundle.read("manifest.json"))
    assert manifest == [{
        "result": "results/report.md.result.md",
        "source": "report.md",
        "status": "succeeded",
    }]


def test_cli_exports_saved_run_markdown_report(tmp_path, monkeypatch, capsys):
    import omniagent.folder_tasks.manager as manager_module
    from omniagent.folder_tasks.cli import main as folder_tasks_main

    def run_selected(documents, instruction, *, status_callback, **kwargs):
        outcomes = {}
        for document in documents:
            status_callback(document.document_id, "running", None)
            outcomes[document.document_id] = {
                "status": "succeeded",
                "text": f"Saved result for {document.path}",
            }
        return {"documents": outcomes}

    monkeypatch.setattr(manager_module, "run_documents", run_selected)
    data_dir = tmp_path / "data"
    manager = FolderTaskManager(data_dir)
    run = manager.start_run("summarize", [{"path": "report.md", "content": "Source"}])
    manager.wait(run["run_id"])

    output = tmp_path / "exports" / "report.md"
    assert folder_tasks_main([
        "results", "report", run["run_id"], str(output), "--data-dir", str(data_dir)
    ]) == 0

    report = output.read_text(encoding="utf-8")
    result_file = manager.get_run(run["run_id"])["documents"][0]["result_file"]
    result_path = data_dir / "runs" / run["run_id"] / "results" / result_file
    assert "运行状态：已完成" in report
    assert "Saved result for report.md" in report
    assert "results/report.md.result.md" in report
    assert str(result_path.resolve()) in report
    assert "任务结果报告已导出" in capsys.readouterr().out


def test_cli_report_without_results_includes_actionable_guidance(tmp_path, monkeypatch, capsys):
    import omniagent.folder_tasks.manager as manager_module
    from omniagent.folder_tasks.cli import main as folder_tasks_main

    def fail_run(documents, instruction, *, status_callback, **kwargs):
        return {"documents": {
            document.document_id: {
                "status": "failed",
                "error": {"type": "test_failure", "message": "expected failure"},
            }
            for document in documents
        }}

    monkeypatch.setattr(manager_module, "run_documents", fail_run)
    data_dir = tmp_path / "data"
    manager = FolderTaskManager(data_dir)
    run = manager.start_run("summarize", [{"path": "report.md", "content": "Source"}])
    manager.wait(run["run_id"])

    output = tmp_path / "report.md"
    assert folder_tasks_main([
        "results", "report", run["run_id"], str(output), "--data-dir", str(data_dir)
    ]) == 0

    report = output.read_text(encoding="utf-8")
    console = capsys.readouterr().out
    assert "运行状态：失败" in report
    assert "目前没有可读取的结果或产物。" in report
    assert "排查建议" in report
    assert "没有可读取的成果" in console


def test_retry_keeps_completed_result_and_packages_current_outcomes(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module

    invocations = []
    calls_by_path = {}

    def run_selected(documents, instruction, *, status_callback, **kwargs):
        invocations.append([document.document_id for document in documents])
        outcomes = {}
        for document in documents:
            status_callback(document.document_id, "running", None)
            calls_by_path[document.path] = calls_by_path.get(document.path, 0) + 1
            if document.path == "b.md" and calls_by_path[document.path] == 1:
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
    assert [retry_id] in invocations
    completed_after_retry, _ = manager.result_text(run["run_id"], first_id)
    assert completed_after_retry == completed_before_retry
    with zipfile.ZipFile(io.BytesIO(manager.results_zip(run["run_id"]))) as bundle:
        assert len([name for name in bundle.namelist() if name.endswith(".result.md")]) == 2


def test_completed_document_is_persisted_before_other_documents_finish(
    tmp_path, monkeypatch
):
    import threading
    import time

    import omniagent.folder_tasks.manager as manager_module

    slow_started = threading.Event()
    finish_slow = threading.Event()

    def run_selected(documents, instruction, *, status_callback, **kwargs):
        document = documents[0]
        status_callback(document.document_id, "running", None)
        if document.path == "slow.md":
            slow_started.set()
            assert finish_slow.wait(timeout=3)
            return {"documents": {document.document_id: {
                "status": "cancelled", "error": {"type": "cancelled"}
            }}}
        return {"documents": {document.document_id: {
            "status": "succeeded", "text": "completed result"
        }}}

    monkeypatch.setattr(manager_module, "run_documents", run_selected)
    manager = FolderTaskManager(tmp_path / "data")
    run = manager.start_run("Extract actions", [
        {"path": "slow.md", "content": "Slow source"},
        {"path": "fast.md", "content": "Fast source"},
    ])
    slow_started.wait(timeout=3)
    fast_id = next(document["id"] for document in run["documents"]
                   if document["path"] == "fast.md")
    deadline = time.monotonic() + 3
    while manager.get_run(run["run_id"])["documents"][1]["status"] != "succeeded":
        if time.monotonic() >= deadline:
            finish_slow.set()
            manager.wait(run["run_id"])
            raise AssertionError("completed document was not persisted while another ran")
        time.sleep(0.01)

    paused = manager.control_run(run["run_id"], "pause")
    assert paused["control_log"][-1]["action"] == "pause"
    manager.control_run(run["run_id"], "resume")
    cancelled = manager.control_run(run["run_id"], "cancel")
    assert cancelled["status"] == "cancelling"
    finish_slow.set()
    manager.wait(run["run_id"])

    result = manager.get_run(run["run_id"])
    assert result["status"] == "cancelled"
    assert result["documents"][1]["status"] == "succeeded"
    assert manager.result_text(run["run_id"], fast_id)[0] == "completed result"
    with zipfile.ZipFile(io.BytesIO(manager.results_zip(run["run_id"]))) as bundle:
        assert "results/fast.md.result.md" in bundle.namelist()


def test_policy_review_uses_approval_inbox_before_provider_dispatch(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module

    calls = []

    class CountingProvider:
        def generate(self, prompt, **options):
            calls.append(prompt)
            return "Approved provider result"

    actual_run_documents = run_documents

    def run_with_provider(*args, **kwargs):
        return actual_run_documents(
            *args,
            router_factory=lambda: LLMRouter({"test-provider": CountingProvider()}),
            **kwargs,
        )

    monkeypatch.setattr(manager_module, "run_documents", run_with_provider)
    policy = Policy.from_dict({
        "rules": [{
            "effect": "require_review",
            "tools": ["folder_document"],
            "reason": "Review source sharing first.",
        }],
    })
    manager = FolderTaskManager(tmp_path / "data", policy=policy)
    run = manager.start_run("Extract actions", [
        {"path": "north.md", "content": "North source"},
        {"path": "south.md", "content": "South source"},
    ])
    first, second = run["documents"]

    assert [document["status"] for document in run["documents"]] == [
        "awaiting_approval", "awaiting_approval"
    ]
    assert calls == []
    assert manager.inbox.get(first["approval_id"]).status == "pending"
    assert manager.inbox.get(second["approval_id"]).status == "pending"

    handler = type("TestFolderTaskHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    approval_url = (
        f"{base_url}/api/runs/{run['run_id']}"
        f"/documents/{first['id']}/approval"
    )
    try:
        with urlopen(f"{base_url}/") as response:
            assert "工作区" in response.read().decode()
        with urlopen(f"{base_url}/folder-tasks") as response:
            assert "文件任务" in response.read().decode()
        request = Request(
            approval_url,
            data=json.dumps({"decision": "approve"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            assert response.status == 202
            assert json.loads(response.read())["run_id"] == run["run_id"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    manager.wait(run["run_id"])
    assert manager.get_run(run["run_id"])["documents"][0]["status"] == "succeeded"
    assert manager.get_run(run["run_id"])["documents"][1]["status"] == "awaiting_approval"
    assert len(calls) == 1

    manager.decide_approval(run["run_id"], second["id"], "approve")
    manager.wait(run["run_id"])

    result = manager.get_run(run["run_id"])
    assert [document["status"] for document in result["documents"]] == [
        "succeeded", "succeeded"
    ]
    assert len(calls) == 2
    assert any("North source" in prompt for prompt in calls)
    assert any("South source" in prompt for prompt in calls)
    for document in result["documents"]:
        events = EventLedger(
            tmp_path / "data" / "runs" / run["run_id"]
            / f".events-{document['id']}-1.sqlite"
        ).events(f"{run['run_id']}-{document['id']}-1")
        assert any(event.kind == "run_review" for event in events)
        assert any(event.kind == "task.completed" for event in events)
