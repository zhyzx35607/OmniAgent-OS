import json
import sys

import pytest

from omniagent.cli import main


def _write_workflow(data_dir):
    definitions = data_dir / "run-workflows" / "definitions"
    definitions.mkdir(parents=True)
    definition_path = definitions / "preview-workflow.json"
    definition_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "preview-workflow",
                "name": "Input preview",
                "description": "Check values without running tasks.",
                "source_run_id": "source-run",
                "max_concurrency": 2,
                "tasks": [
                    {"id": "publish", "depends_on": ["polish"], "payload": {"operation": "copy"}},
                    {"id": "polish", "depends_on": ["research"], "payload": {"operation": "copy"}},
                    {"id": "research", "payload": {"operation": "copy"}},
                    {"id": "config", "payload": {"operation": "copy"}},
                    {"id": "mode", "payload": {"operation": "copy"}},
                    {"id": "archive", "payload": {"operation": "copy"}},
                ],
                "input_fields": [
                    {
                        "task_id": "research",
                        "name": "topic",
                        "label": "Topic",
                        "kind": "text",
                        "required": True,
                    },
                    {
                        "task_id": "polish",
                        "name": "count",
                        "label": "Count",
                        "kind": "number",
                        "default": 3,
                    },
                    {
                        "task_id": "mode",
                        "name": "style",
                        "label": "Style",
                        "kind": "select",
                        "default": "summary",
                        "options": [
                            {"label": "Bullets", "value": "bullets"},
                            {"label": "Summary", "value": "summary"},
                        ],
                    },
                    {
                        "task_id": "config",
                        "name": "retries",
                        "label": "Retries",
                        "kind": "number",
                        "default": 2,
                    },
                    {
                        "task_id": "archive",
                        "name": "notes",
                        "label": "Notes",
                        "kind": "textarea",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return definition_path


def _invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["omniagent", *args])
    main()


def test_workflow_preview_resolves_typed_inputs_and_is_read_only(
    tmp_path, monkeypatch, capsys
):
    definition_path = _write_workflow(tmp_path)
    original = definition_path.read_bytes()

    _invoke(
        monkeypatch,
        "workflow-preview",
        "preview-workflow",
        "--data-dir",
        str(tmp_path),
        "--input",
        "topic=Launch update",
        "--input",
        "count=5",
        "--input",
        "style=bullets",
    )

    output = capsys.readouterr().out
    assert "工作流：Input preview（preview-workflow）" in output
    assert 'topic（Topic；已提供）："Launch update"' in output
    assert "count（Count；已提供）：5" in output
    assert 'style（Style；已提供）："bullets"' in output
    assert "retries（Retries；默认值）：2" in output
    assert "notes（Notes；可选）：（未设置）" in output
    assert output.index("research（操作：复制）") < output.index("polish（操作：复制")
    assert output.index("polish（操作：复制；依赖：research）") < output.index(
        "publish（操作：复制；依赖：polish）"
    )
    assert "仅供预览；不会启动工作流，也不会创建运行记录。" in output
    assert definition_path.read_bytes() == original
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} == {
        definition_path.relative_to(tmp_path),
        definition_path.parent.relative_to(tmp_path),
        definition_path.parent.parent.relative_to(tmp_path),
    }


@pytest.mark.parametrize(
    ("input_value", "message"),
    [
        ("count=not-a-number", "工作流输入无效"),
        ("style=unknown", "工作流输入无效"),
    ],
)
def test_workflow_preview_rejects_invalid_typed_values(
    tmp_path, monkeypatch, input_value, message
):
    _write_workflow(tmp_path)

    with pytest.raises(SystemExit, match=message):
        _invoke(
            monkeypatch,
            "workflow-preview",
            "preview-workflow",
            "--data-dir",
            str(tmp_path),
            "--input",
            "topic=Launch update",
            "--input",
            input_value,
        )
