from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.trace import EventLedger
from omniagent.workflow_forms import FormField, WorkflowForm, WorkflowFormStore


@pytest.fixture
def workflow_form_server(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    manager = FolderTaskManager(tmp_path / "workspace")
    recipes = TaskRecipeStore(manager.root / "task-recipes")
    recipe = recipes.save(
        TaskRecipe.create(
            name="输入继承验证",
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

    handler = type("RerunRegressionHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", recipe, recipes, manager
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    try:
        with urlopen(request) as response:
            content_type = response.headers.get_content_type()
            payload = response.read()
            if content_type == "application/json":
                return response.status, json.loads(payload)
            return response.status, payload.decode("utf-8")
    except HTTPError as error:
        return error.code, json.loads(error.read())


def test_form_rerun_inherits_unmodified_inputs_and_rejects_invalid_sources(
    workflow_form_server,
):
    base_url, recipe, recipes, manager = workflow_form_server
    run_path = f"/api/workflow-forms/{recipe.id}/runs"
    status, original = _request(
        base_url,
        run_path,
        {"values": {"topic": "原主题", "tone": "正式"}, "approved": True},
    )
    assert status == 201
    assert original["status"] == "completed"

    status, rerun = _request(
        base_url,
        run_path,
        {
            "values": {"topic": "新主题"},
            "source_run_id": original["run_id"],
            "approved": True,
        },
    )
    assert status == 201
    assert rerun["status"] == "completed"
    _, detail = _request(base_url, f"/api/runs/{rerun['run_id']}")
    assert detail["inputs"] == {"topic": "新主题", "tone": "正式"}
    assert detail["source_run_id"] == original["run_id"]
    assert detail["input_differences"] == [
        {"field": "topic", "original": "原主题", "current": "新主题"}
    ]

    status, error = _request(
        base_url,
        run_path,
        {
            "values": {"unconfigured": "value"},
            "source_run_id": original["run_id"],
            "approved": True,
        },
    )
    assert status == 400
    assert "未配置" in error["error"]

    other_recipe = recipes.save(
        TaskRecipe.create(
            name="另一工作流",
            instruction_template="围绕 {{topic}}，使用 {{tone}} 语气写作。",
            fields=(RecipeField("topic", "主题"), RecipeField("tone", "语气")),
        )
    )
    WorkflowFormStore(manager.root / "workflow-forms").save(
        WorkflowForm.create(
            other_recipe.id,
            [FormField("topic", "主题"), FormField("tone", "语气")],
        ),
        other_recipe.fields,
    )
    status, error = _request(
        base_url,
        f"/api/workflow-forms/{other_recipe.id}/runs",
        {
            "values": {"topic": "其他主题", "tone": "正式"},
            "source_run_id": original["run_id"],
            "approved": True,
        },
    )
    assert status == 404
    assert "不属于此工作流" in error["error"]


def test_rerun_detail_and_form_scripts_preserve_source_run_id(workflow_form_server):
    base_url, _, _, _ = workflow_form_server
    status, detail_script = _request(base_url, "/folder-tasks/assets/app.js")
    assert status == 200
    assert 'new URLSearchParams({ source_run_id: state.run.run_id })' in detail_script
    assert (
        'runAgainLink.href = `/workflow-forms/${encodeURIComponent(workflowId)}?${query}`'
        in detail_script
    )

    status, form_script = _request(base_url, "/workflow-forms/assets/launch.js")
    assert status == 200
    assert 'new URLSearchParams(location.search).get("source_run_id")' in form_script
    assert '...(sourceRunId ? { source_run_id: sourceRunId } : {})' in form_script


def test_sensitive_rerun_requires_fresh_input_and_explicit_approval(workflow_form_server):
    base_url, _, recipes, manager = workflow_form_server
    recipe = recipes.save(
        TaskRecipe.create(
            name="敏感输入复用验证",
            instruction_template="主题 {{topic}}，凭据 {{api_key}}。",
            fields=(RecipeField("topic", "主题"), RecipeField("api_key", "访问凭据")),
        )
    )
    WorkflowFormStore(manager.root / "workflow-forms").save(
        WorkflowForm.create(
            recipe.id,
            [
                FormField("topic", "主题"),
                FormField("api_key", "访问凭据", default="synthetic-default-only"),
            ],
        ),
        recipe.fields,
    )
    run_path = f"/api/workflow-forms/{recipe.id}/runs"
    status, original = _request(
        base_url,
        run_path,
        {"values": {"topic": "原主题", "api_key": "synthetic-original-only"}, "approved": True},
    )
    assert status == 201
    source_id = original["run_id"]
    _, before = _request(base_url, f"/api/runs/{source_id}")
    assert before["inputs"] == {"topic": "原主题"}
    assert before["sensitive_input_names"] == ["api_key"]
    history = recipes.run_history(recipe.id)
    ledger = EventLedger(manager.root / "task-recipe-traces.sqlite")
    original_events = ledger.events(source_id)

    status, error = _request(
        base_url, run_path, {"source_run_id": source_id, "values": {"topic": "新主题"}}
    )
    assert status == 400
    assert error["error"] == "请填写必填项“访问凭据”。"
    assert recipes.run_history(recipe.id) == history

    values = {"topic": "新主题", "api_key": "synthetic-replacement-only"}
    body = {"source_run_id": source_id, "values": values}
    status, pending = _request(base_url, run_path, body)
    assert status == 202
    assert pending["status"] == "approval_required"
    assert recipes.run_history(recipe.id) == history
    assert ledger.events(pending["run_id"]) == []

    status, rerun = _request(base_url, run_path, {**body, "approved": True})
    assert status == 201
    assert rerun["status"] == "completed"
    assert rerun["run_id"] != source_id
    assert recipes.run_history(recipe.id)[-1]["inputs"] == values
    _, after = _request(base_url, f"/api/runs/{source_id}")
    for key in ("inputs", "status", "output"):
        assert after[key] == before[key]
    assert recipes.run_history(recipe.id)[0] == history[0]
    assert ledger.events(source_id) == original_events


def test_rerun_missing_input_and_unavailable_form_do_not_create_runs(workflow_form_server):
    base_url, recipe, recipes, manager = workflow_form_server
    run_path = f"/api/workflow-forms/{recipe.id}/runs"
    _, original = _request(
        base_url,
        run_path,
        {"values": {"topic": "原主题", "tone": "正式"}, "approved": True},
    )
    incomplete_source_id = "legacy-source-without-tone"
    recipes.record_run(
        recipe.id,
        {
            "run_id": incomplete_source_id,
            "status": "completed",
            "inputs": {"topic": "旧主题"},
        },
    )
    history = recipes.run_history(recipe.id)
    status, error = _request(
        base_url,
        run_path,
        {
            "source_run_id": incomplete_source_id,
            "values": {},
            "approved": True,
        },
    )
    assert status == 400
    assert error["error"] == "请填写必填项“语气”。"
    assert recipes.run_history(recipe.id) == history

    body = {"source_run_id": original["run_id"], "values": {"topic": ""}, "approved": True}
    status, error = _request(base_url, run_path, body)
    assert status == 400
    assert error["error"] == "请填写必填项“主题”。"
    (manager.root / "workflow-forms" / f"{recipe.id}.json").unlink()
    status, error = _request(base_url, f"/api/workflow-forms/{recipe.id}")
    assert status == 404
    assert error["error"] == "未找到此工作流填写表单。"
    status, error = _request(base_url, run_path, body)
    assert status == 404
    assert error["error"] == "未找到此工作流或填写表单。"
    assert recipes.run_history(recipe.id) == history
