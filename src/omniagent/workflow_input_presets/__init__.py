"""JSON-backed presets for values supplied to workflow input forms."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_MAX_PRESETS = 1000
_MAX_VALUE_ENTRIES = 1000
_MAX_JSON_BYTES = 1024 * 1024
_RECORD_FIELDS = {"id", "name", "values", "created_at", "updated_at"}


class WorkflowInputPresetStore:
    """Store named workflow input values in one JSON file per workflow."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def list(self, workflow_id: str) -> list[dict[str, Any]]:
        return self._load(workflow_id)

    def create(
        self, workflow_id: str, name: str, values: Mapping[str, Any]
    ) -> dict[str, Any]:
        presets = self._load(workflow_id)
        if len(presets) >= _MAX_PRESETS:
            raise ValueError("每个工作流最多保存 1000 个输入预设。")
        now = _now()
        preset = {
            "id": uuid.uuid4().hex,
            "name": _clean_name(name),
            "values": _clean_values(values),
            "created_at": now,
            "updated_at": now,
        }
        presets.append(preset)
        self._save(workflow_id, presets)
        return preset

    def update(
        self,
        workflow_id: str,
        preset_id: str,
        name: str,
        values: Mapping[str, Any],
    ) -> dict[str, Any]:
        presets = self._load(workflow_id)
        preset = self._find(presets, preset_id)
        preset["name"] = _clean_name(name)
        preset["values"] = _clean_values(values)
        preset["updated_at"] = _now()
        self._save(workflow_id, presets)
        return preset

    def copy(
        self, workflow_id: str, preset_id: str, name: str | None = None
    ) -> dict[str, Any]:
        presets = self._load(workflow_id)
        if len(presets) >= _MAX_PRESETS:
            raise ValueError("每个工作流最多保存 1000 个输入预设。")
        original = self._find(presets, preset_id)
        copy_name = name
        if copy_name is None:
            copy_name = f"{original['name'][:77].rstrip()} 副本"
        now = _now()
        preset = {
            "id": uuid.uuid4().hex,
            "name": _clean_name(copy_name),
            "values": _clean_values(original["values"]),
            "created_at": now,
            "updated_at": now,
        }
        presets.append(preset)
        self._save(workflow_id, presets)
        return preset

    def delete(self, workflow_id: str, preset_id: str) -> None:
        presets = self._load(workflow_id)
        preset = self._find(presets, preset_id)
        presets.remove(preset)
        self._save(workflow_id, presets)

    def _load(self, workflow_id: str) -> list[dict[str, Any]]:
        path = self._path(workflow_id)
        if not path.exists():
            return []
        try:
            if path.stat().st_size > _MAX_JSON_BYTES:
                raise ValueError("输入预设文件不能超过 1 MiB。")
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("输入预设文件无法读取或格式无效。") from error
        if (
            not isinstance(document, dict)
            or set(document) != {"version", "workflow_id", "presets"}
            or document["version"] != 1
            or document["workflow_id"] != workflow_id
            or not isinstance(document["presets"], list)
        ):
            raise ValueError("输入预设文件结构无效。")
        presets = document["presets"]
        if len(presets) > _MAX_PRESETS:
            raise ValueError("每个工作流最多保存 1000 个输入预设。")
        seen: set[str] = set()
        for preset in presets:
            if not isinstance(preset, dict) or set(preset) != _RECORD_FIELDS:
                raise ValueError("输入预设记录结构无效。")
            _validate_identifier(preset["id"], "预设编号")
            if preset["id"] in seen:
                raise ValueError("输入预设编号不能重复。")
            seen.add(preset["id"])
            _clean_name(preset["name"])
            _clean_values(preset["values"])
            if not isinstance(preset["created_at"], str) or not isinstance(
                preset["updated_at"], str
            ):
                raise ValueError("输入预设时间格式无效。")
        return presets

    def _save(self, workflow_id: str, presets: list[dict[str, Any]]) -> None:
        path = self._path(workflow_id)
        document = {
            "version": 1,
            "workflow_id": workflow_id,
            "presets": presets,
        }
        serialized = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        payload = serialized.encode("utf-8")
        if len(payload) > _MAX_JSON_BYTES:
            raise ValueError("输入预设文件不能超过 1 MiB。")
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_bytes(payload)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _path(self, workflow_id: str) -> Path:
        _validate_identifier(workflow_id, "工作流编号")
        return self.root / f"{workflow_id}.json"

    @staticmethod
    def _find(presets: list[dict[str, Any]], preset_id: str) -> dict[str, Any]:
        _validate_identifier(preset_id, "预设编号")
        preset = next((item for item in presets if item["id"] == preset_id), None)
        if preset is None:
            raise ValueError("未找到此工作流输入预设。")
        return preset


def _validate_identifier(value: Any, label: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{label}只能包含英文字母、数字、下划线和连字符。")


def _clean_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("预设名称必须是文本。")
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 80:
        raise ValueError("预设名称去除首尾空格后须为 1 至 80 个字符。")
    return cleaned


def _clean_values(values: Any) -> dict[str, Any]:
    if not isinstance(values, Mapping) or any(not isinstance(key, str) for key in values):
        raise ValueError("预设输入必须是以文本字段名为键的 JSON 对象。")
    if len(values) > _MAX_VALUE_ENTRIES:
        raise ValueError("单个输入预设最多包含 1000 个字段。")
    try:
        serialized = json.dumps(dict(values), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("预设输入必须只包含有效的 JSON 数据。") from error
    if len(serialized.encode("utf-8")) > _MAX_JSON_BYTES:
        raise ValueError("单个输入预设的 JSON 数据不能超过 1 MiB。")
    return json.loads(serialized)


def _now() -> str:
    return datetime.now(UTC).isoformat()
