import json

import pytest

from omniagent.task_apps import TaskApp, TaskAppStore


def test_fields_render_defaults_and_reject_missing_required_values():
    app = TaskApp.from_run(
        name="Summarize a document",
        run_id="run-1",
        request="Summarize the report at /docs/q4.pdf for finance.",
        fields=[
            {"name": "document", "label": "Document path", "source": "/docs/q4.pdf"},
            {"name": "audience", "label": "Audience", "source": "finance"},
        ],
    )

    assert app.render({"document": "/docs/q1.pdf", "audience": "engineering"}) == (
        "Summarize the report at /docs/q1.pdf for engineering."
    )
    assert app.render({}) == "Summarize the report at /docs/q4.pdf for finance."
    with pytest.raises(ValueError, match="required"):
        app.render({"document": ""})


def test_definition_roundtrip_and_export_exclude_run_history_and_credentials(tmp_path):
    app = TaskApp.from_run(
        name="Summarize",
        run_id="run-1",
        request="Summarize /docs/a.pdf",
        fields=[{"name": "document", "source": "/docs/a.pdf"}],
        execution_settings={
            "provider": "openai-chat",
            "model": "gpt-test",
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "summary", "api_key": "must-not-export"},
            },
            "api_key": "must-not-export",
            "endpoint": "https://example.invalid/v1",
        },
    )
    assert TaskApp.from_dict(app.to_dict()).to_dict() == app.to_dict()

    store = TaskAppStore(tmp_path / "library")
    store.save(app)
    store.record_run(
        app.id,
        {
            "run_id": "fresh-1",
            "status": "completed",
            "request": "Summarize /docs/b.pdf",
            "output": "A short summary",
            "artifacts": [{"path": "outputs/summary.md"}],
            "conversation_history": "must-not-be-exported",
        },
    )
    exported = tmp_path / "definition.json"
    store.export_definition(app.id, exported)
    data = json.loads(exported.read_text())
    assert data["execution_settings"] == {
        "provider": "openai-chat",
        "model": "gpt-test",
        "response_format": {"type": "json_schema", "json_schema": {"name": "summary"}},
    }
    assert "must-not-export" not in exported.read_text()
    assert "history" not in data
    assert store.run_history(app.id)[0]["artifacts"] == [{"path": "outputs/summary.md"}]

    imported = store.import_definition(exported)
    assert imported.id != app.id
    assert imported.to_dict() == {**app.to_dict(), "id": imported.id}
