from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.workflow_forms import FormField, WorkflowForm, WorkflowFormStore


def _request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request) as response:
        return response.status, json.loads(response.read())


def test_workflow_form_rerun_copies_source_and_saves_modified_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    manager = FolderTaskManager(tmp_path / "workspace")
    recipes = TaskRecipeStore(manager.root / "task-recipes")
    recipe = recipes.save(
        TaskRecipe.create(
            name="写作工作流",
            instruction_template="围绕 {{topic}}，使用 {{tone}} 语气写作。",
            fields=(RecipeField("topic", "主题"), RecipeField("tone", "语气")),
        )
    )
    WorkflowFormStore(manager.root / "workflow-forms").save(
        WorkflowForm.create(
            recipe.id,
            [FormField("topic", "主题"), FormField("tone", "语气")],
        ),
        recipe.fields,
    )

    handler = type("RerunHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    path = f"/api/workflow-forms/{recipe.id}/runs"
    try:
        _, original = _request(
            base_url,
            path,
            {
                "values": {"topic": "[[业务失败]]季度报告", "tone": "正式"},
                "approved": True,
            },
        )
        assert original["status"] == "failed"
        _, source_detail = _request(base_url, f"/api/runs/{original['run_id']}")
        assert source_detail["workflow_id"] == recipe.id
        assert source_detail["status"] == "failed"
        assert source_detail["inputs"] == {
            "topic": "[[业务失败]]季度报告",
            "tone": "正式",
        }

        try:
            _request(
                base_url,
                path,
                {"values": {"topic": "不相关"}, "source_run_id": "missing-run", "approved": True},
            )
        except HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("a rerun must reference a run from this workflow")

        _, rerun = _request(
            base_url,
            path,
            {
                "values": {"topic": "季度报告", "tone": "轻松"},
                "source_run_id": original["run_id"],
                "approved": True,
            },
        )
        assert rerun["status"] == "completed"
        assert rerun["run_id"] != original["run_id"]
        _, detail = _request(base_url, f"/api/runs/{rerun['run_id']}")
        assert detail["workflow_id"] == recipe.id
        assert detail["inputs"] == {"topic": "季度报告", "tone": "轻松"}
        assert detail["source_run_id"] == original["run_id"]
        assert detail["status"] == "completed"

        # Both sides of the rerun remain reopenable and the workflow history
        # keeps the exact inputs needed to explain what changed.
        _, original_detail = _request(base_url, f"/api/runs/{original['run_id']}")
        assert original_detail["status"] == "failed"
        assert original_detail["inputs"] == {
            "topic": "[[业务失败]]季度报告",
            "tone": "正式",
        }
        assert original_detail["replay_run_ids"] == [rerun["run_id"]]
        assert detail["input_differences"] == [
            {"field": "tone", "original": "正式", "current": "轻松"},
            {"field": "topic", "original": "[[业务失败]]季度报告", "current": "季度报告"},
        ]
        _, workflow = _request(base_url, f"/api/task-recipes/{recipe.id}")
        records = {record["run_id"]: record for record in workflow["history"]}
        assert records[original["run_id"]]["inputs"] == {
            "topic": "[[业务失败]]季度报告",
            "tone": "正式",
        }
        assert records[original["run_id"]]["status"] == "failed"
        assert records[rerun["run_id"]]["inputs"] == {
            "topic": "季度报告",
            "tone": "轻松",
        }
        assert records[rerun["run_id"]]["status"] == "completed"
        assert records[rerun["run_id"]]["source_run_id"] == original["run_id"]
        _, all_runs = _request(base_url, "/api/runs")
        run_records = {record["run_id"]: record for record in all_runs["runs"]}
        assert run_records[original["run_id"]]["replay_run_ids"] == [
            rerun["run_id"]
        ]
        assert run_records[rerun["run_id"]]["input_differences"] == detail[
            "input_differences"
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
