from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from omniagent.distributed_execution import EventLog
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.task_recipes import TaskRecipeStore


def _json_request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request) as response:
        return response.status, json.loads(response.read())


def test_recipe_web_flow_saves_selected_instructions_and_launches_fresh_approved_tasks(
    tmp_path, monkeypatch
):
    import omniagent.folder_tasks.manager as manager_module

    def complete_source(documents, instruction, **kwargs):
        return {
            "documents": {
                document.document_id: {"status": "succeeded", "text": "Original summary."}
                for document in documents
            }
        }

    monkeypatch.setattr(manager_module, "run_documents", complete_source)
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "mock")
    monkeypatch.setenv("OMNIAGENT_MODEL", "offline")
    manager = FolderTaskManager(tmp_path / "workspace")
    source_content = "Original local text that must not be saved."
    source_run = manager.start_run(
        "Summarize the supplied text in plain language.",
        [{"path": "original.txt", "content": source_content}],
    )
    manager.wait(source_run["run_id"])
    document = source_run["documents"][0]

    handler = type("RecipeWebHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _, created = _json_request(
            base_url,
            "/api/task-recipes/from-run",
            {
                "run_id": source_run["run_id"],
                "document_id": document["id"],
                "name": "Summarize a text file",
                "use_instructions": True,
                "attachment_fields": [
                    {"name": "document", "label": "Text file", "required": True}
                ],
            },
        )
        recipe = created["recipe"]
        _, gallery = _json_request(base_url, "/api/task-recipes")
        assert any(item["id"] == recipe["id"] for item in gallery["recipes"])
        definition_path = (
            tmp_path / "workspace" / "task-recipes" / "recipes" / f"{recipe['id']}.json"
        )
        definition = definition_path.read_text(encoding="utf-8")
        assert source_content not in definition
        assert "original.txt" not in definition
        assert recipe["fields"][0]["kind"] == "attachment"

        _, preview = _json_request(
            base_url,
            "/api/task-recipes/preview",
            {"definition": recipe, "values": {"document": "Replacement text from file B."}},
        )
        assert "Replacement text from file B." in preview["request"]
        assert source_content not in preview["request"]

        run_path = f"/api/task-recipes/{recipe['id']}/runs"
        _, approval = _json_request(
            base_url, run_path, {"values": {"document": "Replacement text from file B."}}
        )
        assert approval["status"] == "approval_required"
        assert EventLog(tmp_path / "workspace/task-recipe-scheduler.sqlite").replay()["tasks"] == {}

        _, first = _json_request(
            base_url,
            run_path,
            {"values": {"document": "Replacement text from file B."}, "approved": True},
        )
        _, second = _json_request(
            base_url,
            run_path,
            {"values": {"document": "A different local file C."}, "approved": True},
        )
        assert first["status"] == second["status"] == "completed"
        assert first["run_id"] != second["run_id"]
        assert first["run_id"] != source_run["run_id"]
        assert "Replacement text from file B." in first["output"]
        assert "A different local file C." in second["output"]
        assert first["artifacts"] and second["artifacts"]

        artifact_url = base_url + second["artifact_url"]
        with urlopen(artifact_url) as response:
            assert response.read().decode("utf-8") == second["output"]

        store = TaskRecipeStore(tmp_path / "workspace" / "task-recipes")
        history = store.run_history(recipe["id"])
        assert {record["run_id"] for record in history} == {first["run_id"], second["run_id"]}
        inputs_by_run = {record["run_id"]: record["inputs"] for record in history}
        assert inputs_by_run == {
            first["run_id"]: {"document": "Replacement text from file B."},
            second["run_id"]: {"document": "A different local file C."},
        }
        _, detail = _json_request(base_url, f"/api/task-recipes/{recipe['id']}")
        assert all(record["artifact_url"] for record in detail["history"])
        assert {
            record["run_id"]: record["inputs"] for record in detail["history"]
        } == inputs_by_run
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
