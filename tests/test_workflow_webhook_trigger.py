from __future__ import annotations

import json
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.workflow_webhook_trigger import WorkflowWebhookRunner


def _request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read())


def test_workflow_webhook_runs_recipe_and_links_history_to_run_detail(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    manager = FolderTaskManager(tmp_path / "workspace")
    runner = WorkflowWebhookRunner(manager.root)
    recipe = runner.recipes.import_definition(
        Path(__file__).resolve().parents[1] / "examples/workflow_forms/file-summary.json"
    )
    handler = type(
        "WebhookHandler",
        (FolderTaskHandler,),
        {"manager": manager, "workflow_webhook_runner": runner},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base_url + "/workflow-webhook-triggers", timeout=10) as response:
            assert response.status == 200
            assert "工作流触发链接" in response.read().decode("utf-8")

        status, webhook = _request(
            base_url,
            "/api/workflow-webhooks",
            {"workflow_id": recipe.id, "provider": "local-text"},
        )
        assert status == 201
        values = {
            "document": "专属链接真实运行验证标记：月球基地完成了三项实验。",
            "style": "简洁摘要",
            "count": "3",
            "title": "触发链接验证",
        }
        _, started = _request(base_url, f"/webhooks/workflows/{webhook['token']}", values)
        assert started["status"] == "running"
        assert started["run_id"]

        deadline = time.monotonic() + 20
        history = None
        while time.monotonic() < deadline:
            _, listing = _request(base_url, "/api/workflow-webhooks")
            configured = next(item for item in listing["webhooks"] if item["id"] == webhook["id"])
            history = configured["history"][0] if configured["history"] else None
            if history and history["status"] != "running":
                break
            time.sleep(0.05)

        assert history is not None
        assert history["run_id"] == started["run_id"]
        assert history["status"] == "completed"
        assert history["values"] == values
        assert history["output_url"] == started["task_url"]

        _, detail = _request(base_url, started["task_url"])
        assert detail["run_id"] == started["run_id"]
        assert detail["workflow_id"] == recipe.id
        assert detail["status"] == "completed"
        assert detail["inputs"] == values
        assert "月球基地完成了三项实验" in detail["output"]
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join()
