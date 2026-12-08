from __future__ import annotations

import json
import time
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

import omniagent.folder_inbox as folder_inbox_module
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
        return response.status, response.read()


def _wait_for_status(inbox: FolderInboxService, record_id: str, status: str):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        record = next(item for item in inbox.list() if item["id"] == record_id)
        if record["status"] == status:
            return record
        time.sleep(0.02)
    raise AssertionError(f"收件箱记录未进入 {status} 状态：{inbox.list()}")


def test_http_folder_inbox_waits_for_complete_file_and_retries_with_reachable_results(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    data_dir = tmp_path / "workspace"
    folder = tmp_path / "incoming"
    folder.mkdir()
    manager = FolderTaskManager(data_dir)
    recipe = TaskRecipe.create(
        name="整理收件文件",
        instruction_template="整理文件并保留关键事实：\n{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)
    inbox = FolderInboxService(data_dir, interval=0.01, settle_seconds=0.15)

    real_submit = folder_inbox_module.submit_recipe
    submitted_contents: list[str] = []

    def fail_once_then_run(*args, **kwargs):
        submitted_contents.append(args[1]["document"])
        if len(submitted_contents) == 1:
            raise RuntimeError("模拟一次提交失败")
        return real_submit(*args, **kwargs)

    monkeypatch.setattr(folder_inbox_module, "submit_recipe", fail_once_then_run)
    handler = type(
        "FolderInboxAcceptanceHandler",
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
        status, page = _request(base_url, "/folder-inbox")
        assert status == 200
        assert "设置自动处理" in page.decode("utf-8")
        assert "/folder-inbox" in _request(base_url, "/")[1].decode("utf-8")
        _, workflows = _request(base_url, "/api/folder-inbox/workflows")
        assert any(item["id"] == recipe.id for item in json.loads(workflows)["workflows"])

        _, configured = _request(
            base_url,
            "/api/folder-inbox/config",
            {
                "workflow_id": recipe.id,
                "directory": str(folder),
                "extensions": ["txt"],
                "input_mapping": {"document": "content"},
            },
        )
        assert json.loads(configured)["config"]["directory"] == str(folder)
        _request(base_url, "/api/folder-inbox/start", {"process_existing": False})

        source = folder / "meeting.txt"
        source.write_text("尚未写完的前半段", encoding="utf-8")
        time.sleep(0.04)
        with source.open("a", encoding="utf-8") as stream:
            stream.write("；写完后的关键决定。")

        failed = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            records = json.loads(_request(base_url, "/api/folder-inbox")[1])["records"]
            failed = next((item for item in records if item["file_name"] == source.name), None)
            if failed and failed["status"] == "failed":
                break
            time.sleep(0.02)
        assert failed and failed["status"] == "failed"
        complete_content = source.read_text(encoding="utf-8")
        assert submitted_contents == [complete_content]

        _, retried = _request(
            base_url, f"/api/folder-inbox/records/{failed['id']}/retry", {}
        )
        completed = _wait_for_status(inbox, failed["id"], "completed")
        assert json.loads(retried)["record"]["status"] == "waiting"
        assert submitted_contents == [complete_content, complete_content]

        run_id = completed["run_id"]
        assert run_id and completed["run_url"] and completed["result_url"]
        assert _request(base_url, completed["run_url"])[0] == 200
        detail_status, detail_body = _request(base_url, f"/api/runs/{run_id}")
        assert detail_status == 200
        assert json.loads(detail_body)["status"] == "completed"
        artifact_status, artifact_body = _request(base_url, completed["result_url"])
        assert artifact_status == 200
        assert artifact_body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        inbox.close()
