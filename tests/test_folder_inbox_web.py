from __future__ import annotations

import json
import time
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from omniagent.batch_jobs import BatchJobService
from omniagent.folder_inbox import FolderInboxService
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.table_runs import TableRunService
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore


def _request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request) as response:
        value = response.read()
        return response.status, json.loads(value) if "json" in response.headers.get(
            "Content-Type", ""
        ) else value.decode("utf-8")


def test_folder_inbox_web_flow_runs_existing_file_and_opens_run_detail(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    monkeypatch.delenv("OMNIAGENT_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    data_dir = tmp_path / "workspace"
    manager = FolderTaskManager(data_dir)
    folder = tmp_path / "incoming"
    folder.mkdir()
    file_path = folder / "会议纪要.txt"
    file_path.write_text("决定在周五前完成发布清单。", encoding="utf-8")

    recipe = TaskRecipe.create(
        name="整理会议纪要",
        instruction_template="请总结这份会议纪要并保留日期：\n{{document}}",
        fields=[RecipeField("document", "会议纪要")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)
    inbox = FolderInboxService(data_dir, interval=0.02, settle_seconds=0.01)
    handler = type(
        "FolderInboxWebHandler",
        (FolderTaskHandler,),
        {
            "manager": manager,
            "batch_jobs": BatchJobService(data_dir),
            "table_runs": TableRunService(data_dir),
            "folder_inbox": inbox,
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _, home = _request(base_url, "/")
        assert 'href="/folder-inbox"' in home

        _, page = _request(base_url, "/folder-inbox")
        assert "文件收件箱" in page and "定时工作流" in page
        assert 'id="choose-directory"' in page
        assert 'id="workflow"' in page and 'id="mapping-list"' in page
        assert 'id="process-existing"' in page

        _, inbox_script = _request(base_url, "/folder-inbox/assets/folder-inbox.js")
        assert '"/api/folder-inbox/choose-directory"' in inbox_script
        assert 'chooseDirectoryButton.addEventListener("click"' in inbox_script
        assert "directoryInput.value = result.directory" in inbox_script
        assert "formDirty = true;" in inbox_script
        assert "if (formDirty) await saveConfig();" in inbox_script
        assert '`/folder-tasks?run_id=${encodeURIComponent(record.run_id)}`' in inbox_script
        assert 'workflowSelect.addEventListener("change"' in inbox_script
        assert "select.dataset.field = field.name" in inbox_script
        assert 'new Option("文件内容（UTF-8）", "content")' in inbox_script

        _, workflows = _request(base_url, "/api/folder-inbox/workflows")
        assert [workflow["id"] for workflow in workflows["workflows"]] == [recipe.id]
        assert workflows["workflows"][0]["fields"][0]["name"] == "document"

        _, configured = _request(
            base_url,
            "/api/folder-inbox/config",
            {
                "workflow_id": recipe.id,
                "directory": str(folder),
                "extensions": [".txt"],
                "input_mapping": {"document": "content"},
            },
        )
        assert configured["config"]["input_mapping"] == {"document": "content"}
        _, started = _request(
            base_url, "/api/folder-inbox/start", {"process_existing": False}
        )
        assert started["enabled"] is True
        _, queued = _request(base_url, "/api/folder-inbox/process-existing", {})
        assert queued["records"][0]["file_name"] == file_path.name

        deadline = time.monotonic() + 10
        record = None
        while time.monotonic() < deadline:
            _, status = _request(base_url, "/api/folder-inbox")
            record = next(
                (item for item in status["records"] if item["file_name"] == file_path.name),
                None,
            )
            if record is not None and record["status"] in {"completed", "failed"}:
                break
            time.sleep(0.02)

        assert record is not None and record["status"] == "completed", status
        assert record["run_id"] and record["run_url"] == f"/folder-tasks?run_id={record['run_id']}"
        _, run_page = _request(base_url, record["run_url"])
        assert "app.js" in run_page
        _, detail = _request(base_url, f"/api/runs/{record['run_id']}")
        assert detail["status"] == "completed"
        assert "周五前完成发布清单" in detail["output"]

        _, stopped = _request(base_url, "/api/folder-inbox/stop", {})
        assert stopped["enabled"] is False
    finally:
        inbox.close()
        server.shutdown()
        server.server_close()
        thread.join()
