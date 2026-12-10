"""保存、分享和实例化可运行工作流模板。"""

from __future__ import annotations

import json
import os
import re
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..run_to_workflow import RunWorkflowDefinition, RunWorkflowStore

TEMPLATE_VERSION = 1
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@dataclass(frozen=True)
class WorkflowTemplate:
    """模板元数据、运行时默认输入和一份可执行工作流定义。"""

    id: str
    name: str
    description: str
    tags: tuple[str, ...]
    workflow: RunWorkflowDefinition
    default_inputs: Mapping[str, Any]
    schema_version: int = TEMPLATE_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _IDENTIFIER.fullmatch(self.id):
            raise ValueError("模板编号必须是简单标识符。")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("模板名称不能为空。")
        if not isinstance(self.description, str):
            raise ValueError("模板说明必须是文本。")
        if not isinstance(self.workflow, RunWorkflowDefinition):
            raise ValueError("模板必须包含一个工作流定义。")
        if self.schema_version != TEMPLATE_VERSION:
            raise ValueError("不支持此模板文件版本。")
        if isinstance(self.tags, (str, bytes)) or not isinstance(self.tags, tuple):
            raise ValueError("模板标签必须是文本列表。")
        if any(not isinstance(tag, str) or not tag.strip() for tag in self.tags):
            raise ValueError("模板标签不能为空。")
        if len(set(self.tags)) != len(self.tags):
            raise ValueError("模板标签不能重复。")
        if not isinstance(self.default_inputs, Mapping) or any(
            not isinstance(task_id, str) for task_id in self.default_inputs
        ):
            raise ValueError("模板默认输入必须是以任务编号为键的对象。")
        # Reuse workflow validation so defaults only target declared, editable inputs.
        self.workflow.graph_with_values(self.default_inputs)
        _validate_json(self.default_inputs)

    @classmethod
    def create(
        cls,
        workflow: RunWorkflowDefinition,
        *,
        name: str,
        description: str = "",
        tags: Sequence[str] = (),
        default_inputs: Mapping[str, Any] | None = None,
        template_id: str | None = None,
    ) -> WorkflowTemplate:
        """从已保存的工作流创建模板，默认沿用其可编辑输入的当前值。"""
        if isinstance(tags, (str, bytes)) or not isinstance(tags, Sequence):
            raise ValueError("模板标签必须是文本列表。")
        normalized_tags = []
        for tag in tags:
            if not isinstance(tag, str) or not tag.strip():
                raise ValueError("模板标签不能为空。")
            normalized_tags.append(tag.strip())
        inferred_defaults = {
            task.task_id: task.payload["input"]
            for task in workflow.tasks
            if task.task_id in {field.task_id for field in workflow.input_fields}
            and "input" in task.payload
        }
        if default_inputs is not None:
            inferred_defaults.update(default_inputs)
        return cls(
            id=template_id or uuid.uuid4().hex,
            name=name,
            description=description,
            tags=tuple(dict.fromkeys(normalized_tags)),
            workflow=workflow,
            default_inputs=inferred_defaults,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> WorkflowTemplate:
        if not isinstance(value, Mapping):
            raise ValueError("模板文件必须是 JSON 对象。")
        if set(value) - {
            "schema_version",
            "id",
            "name",
            "description",
            "tags",
            "workflow",
            "default_inputs",
            "step_count",
        }:
            raise ValueError("模板文件包含不支持的属性。")
        raw_tags = value.get("tags", [])
        if not isinstance(raw_tags, list):
            raise ValueError("模板标签必须是列表。")
        raw_defaults = value.get("default_inputs", {})
        if not isinstance(raw_defaults, Mapping):
            raise ValueError("模板默认输入必须是对象。")
        return cls(
            id=value.get("id"),
            name=value.get("name"),
            description=value.get("description", ""),
            tags=tuple(raw_tags),
            workflow=RunWorkflowDefinition.from_dict(value.get("workflow")),
            default_inputs=dict(raw_defaults),
            schema_version=value.get("schema_version"),
        )

    @property
    def step_count(self) -> int:
        return len(self.workflow.tasks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "tags": list(self.tags),
            "step_count": self.step_count,
            "default_inputs": dict(self.default_inputs),
            "workflow": self.workflow.to_dict(),
        }

    def create_workflow(
        self, *, name: str | None = None, workflow_id: str | None = None
    ) -> RunWorkflowDefinition:
        """生成独立可编辑副本，并将模板默认值写入其工作流输入。"""
        graph = self.workflow.graph_with_values(self.default_inputs)
        return RunWorkflowDefinition(
            id=workflow_id or uuid.uuid4().hex,
            name=name or f"{self.name} 副本",
            description=self.workflow.description or self.description,
            source_run_id=self.workflow.source_run_id,
            max_concurrency=self.workflow.max_concurrency,
            tasks=graph.tasks,
            input_fields=self.workflow.input_fields,
        )


class WorkflowTemplateStore:
    """将模板保存在工作区，并支持交换单文件 JSON 模板。"""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.templates = self.root / "templates"
        self.templates.mkdir(parents=True, exist_ok=True)

    def save(self, template: WorkflowTemplate) -> WorkflowTemplate:
        if not isinstance(template, WorkflowTemplate):
            raise ValueError("template must be a WorkflowTemplate")
        self._write(self._path(template.id), template.to_dict())
        return template

    def get(self, template_id: str) -> WorkflowTemplate:
        try:
            value = json.loads(self._path(template_id).read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise KeyError(template_id) from error
        return WorkflowTemplate.from_dict(value)

    def list(self) -> list[WorkflowTemplate]:
        return [self.get(path.stem) for path in sorted(self.templates.glob("*.json"))]

    def delete(self, template_id: str) -> None:
        self._path(template_id).unlink(missing_ok=True)

    def export_file(self, template_id: str, path: str | Path) -> Path:
        target = Path(path).expanduser()
        self._write(target, self.get(template_id).to_dict())
        return target

    def import_file(self, path: str | Path) -> WorkflowTemplate:
        try:
            value = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(f"模板文件不是有效 JSON：{error}") from error
        template = WorkflowTemplate.from_dict(value)
        if self._path(template.id).exists():
            template = WorkflowTemplate(
                id=uuid.uuid4().hex,
                name=template.name,
                description=template.description,
                tags=template.tags,
                workflow=template.workflow,
                default_inputs=template.default_inputs,
            )
        return self.save(template)

    def create_workflow(
        self,
        template_id: str,
        workflow_store: RunWorkflowStore,
        *,
        name: str | None = None,
    ) -> RunWorkflowDefinition:
        """把模板实例化为工作流库中的新定义。"""
        workflow = self.get(template_id).create_workflow(name=name)
        return workflow_store.save(workflow)

    def _path(self, template_id: str) -> Path:
        if not isinstance(template_id, str) or not _IDENTIFIER.fullmatch(template_id):
            raise ValueError("无效的模板编号。")
        return self.templates / f"{template_id}.json"

    @staticmethod
    def _write(path: Path, value: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = (
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def _validate_json(value: Any) -> None:
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("模板默认输入必须是有限 JSON 数据。") from error


__all__ = ["WorkflowTemplate", "WorkflowTemplateStore"]
