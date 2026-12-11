import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_to_workflow import RunWorkflowDefinition, RunWorkflowStore


def test_workflow_editor_can_save_conditional_steps_over_http(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    store = RunWorkflowStore(manager.root / "run-workflows")
    definition = RunWorkflowDefinition.from_dict({
        "schema_version": 1,
        "id": "branch-demo",
        "name": "条件分支示例",
        "description": "",
        "source_run_id": "source-run",
        "max_concurrency": 1,
        "tasks": [
            {"id": "source", "payload": {"operation": "copy", "input": "ok"}},
            {
                "id": "success",
                "depends_on": ["source"],
                "payload": {"operation": "copy", "input": "成功分支"},
            },
        ],
    })
    store.save(definition)
    handler = type("WorkflowEditHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    edited = definition.to_dict()
    edited["tasks"][1]["payload"]["condition"] = {
        "task": "source",
        "state": "succeeded",
    }

    try:
        request = Request(
            f"{base_url}/api/run-workflows/{definition.id}",
            data=json.dumps({"workflow": edited}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urlopen(request, timeout=5) as response:
            saved = json.loads(response.read())
            assert response.status == 200
        assert saved["workflow"]["tasks"][1]["payload"]["condition"] == {
            "task": "source",
            "state": "succeeded",
        }
        assert store.get(definition.id).tasks[1].payload["condition"] == {
            "task": "source",
            "state": "succeeded",
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
