"""Render filtered workflow step logs as safe, deterministic exports."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from string import punctuation
from typing import Any

from ..run_reports import _sanitize


def render_run_logs_json(result: Mapping[str, Any]) -> str:
    """Serialize filtered run logs as stable JSON after redacting secrets."""
    sanitized = _sanitize(_require_mapping(result))
    try:
        return json.dumps(
            sanitized,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError("run logs must contain JSON-compatible values") from error


def render_run_logs_markdown(result: Mapping[str, Any]) -> str:
    """Render filtered run logs as Markdown after redacting and escaping values."""
    sanitized = _sanitize(_require_mapping(result))
    lines = [
        f"# 运行日志：{_markdown_code(sanitized.get('run_id', '未知'))}",
        "",
        f"- 工作流：{_markdown_text(sanitized.get('workflow_id') or '未知')}",
        f"- 运行状态：{_markdown_text(sanitized.get('status', 'unknown'))}",
        f"- 运行类型：{_markdown_text(sanitized.get('kind') or '未知')}",
        f"- 匹配步骤：{_markdown_text(sanitized.get('match_count', 0))}",
        "- 筛选条件：",
        _markdown_json(sanitized.get("filters", {})),
        "",
        "## 步骤",
        "",
    ]
    steps = sanitized.get("steps", [])
    if not isinstance(steps, list):
        steps = []
    if not steps:
        lines.append("未找到符合条件的步骤。")
    for step in steps:
        if not isinstance(step, Mapping):
            continue
        lines.extend(
            (
                f"### {_markdown_code(step.get('step_id', '未知'))}",
                "",
                f"- 状态：{_markdown_text(step.get('status', 'unknown'))}",
                "- 输入：",
                _markdown_json(step.get("input")),
                "- 输出：",
                _markdown_json(step.get("output")),
                "- 错误：",
                _markdown_json(step.get("error")),
                "- 耗时（毫秒）："
                + _markdown_text(
                    step.get("duration_ms")
                    if step.get("duration_ms") is not None
                    else "未记录"
                ),
            )
        )
        for artifact_key, label in (
            ("input_artifact", "输入产物"),
            ("output_artifact", "输出产物"),
        ):
            artifact = step.get(artifact_key)
            if artifact:
                lines.append(f"- {label}：{_markdown_code(artifact)}")
        lines.append("")

    lines.extend(("## 已生成成果路径", ""))
    generated_output_paths = sanitized.get("generated_output_paths", [])
    if isinstance(generated_output_paths, list) and generated_output_paths:
        lines.extend(f"- {_markdown_code(path)}" for path in generated_output_paths)
    else:
        lines.append("没有可读取的生成成果文件。")

    lines.extend(("## 失败与错误上下文", ""))
    failures = sanitized.get("failed_steps", [])
    if isinstance(failures, list) and failures:
        for failure in failures:
            if not isinstance(failure, Mapping):
                continue
            lines.append(
                f"- {_markdown_code(failure.get('步骤ID', '未知'))} "
                f"（{_markdown_text(failure.get('状态', '失败'))}）："
                f"{_markdown_code(failure.get('错误'))}"
            )
    else:
        lines.append("没有失败或超时步骤。")
    summary = sanitized.get("error_summary")
    if summary and summary != "没有失败或超时步骤":
        lines.extend(("", f"错误摘要：{_markdown_code(summary)}"))
    return "\n".join(lines).rstrip()


def _require_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("run logs must be an object")
    return value


def _json_text(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("run logs must contain JSON-compatible values") from error


def _markdown_json(value: Any) -> str:
    text = _json_text(value)
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}json\n{text}\n{fence}"


def _markdown_code(value: Any) -> str:
    text = "未记录" if value is None or value == "" else str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    fence = "`" * max(1, longest + 1)
    return f"{fence}{text}{fence}"


def _markdown_text(value: Any) -> str:
    text = "未记录" if value is None or value == "" else str(value)
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return "".join(f"\\{char}" if char in punctuation else char for char in text)


__all__ = ["render_run_logs_json", "render_run_logs_markdown"]
