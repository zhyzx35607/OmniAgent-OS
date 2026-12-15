"""Render workflow run comparisons as shareable Markdown reports."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from string import punctuation
from typing import Any
from urllib.parse import quote, urlsplit

from ..run_reports import _sanitize


def render_run_comparison_report(comparison: Mapping[str, Any]) -> str:
    """Render a workflow run comparison as Markdown."""
    if not isinstance(comparison, Mapping):
        raise ValueError("运行比较必须是对象。")
    sanitized = _sanitize(comparison)
    parameters = sanitized.get("parameters")
    if isinstance(parameters, dict):
        differences = parameters.get("differences")
        if isinstance(differences, list):
            for difference in differences:
                if not isinstance(difference, dict):
                    continue
                field = difference.get("field")
                if isinstance(field, str):
                    for side in ("left", "right"):
                        if side in difference:
                            difference[side] = _sanitize(difference[side], field)
    return _render_markdown(sanitized)


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rows(value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, Mapping)]


def _text(value: object, fallback: str = "未记录") -> str:
    return fallback if value is None or value == "" else str(value)


def _markdown_text(value: object, fallback: str = "未记录") -> str:
    text = _text(value, fallback).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return "".join(f"\\{char}" if char in punctuation else char for char in text)


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def _markdown_code(value: object) -> str:
    text = _text(value, "无").replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    fence = "`" * max(1, longest + 1)
    return f"{fence}{text}{fence}"


def _markdown_json(value: object) -> str:
    text = _json_text(value)
    longest = max((len(match) for match in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}json\n{text}\n{fence}"


def _local_url(value: object) -> str | None:
    if not isinstance(value, str) or not value.startswith("/") or "\\" in value:
        return None
    if any(ord(char) < 0x20 for char in value):
        return None
    parsed = urlsplit(value)
    if value.startswith("//") or parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        return None
    return quote(value, safe="/%:@?&=+#-._~")


def _markdown_link(value: object, label: str) -> str:
    url = _local_url(value)
    return f"[{_markdown_text(label)}](<{url}>)" if url else "链接不可用"


def _render_markdown(comparison: Mapping[str, Any]) -> str:
    left = _mapping(comparison.get("left"))
    right = _mapping(comparison.get("right"))
    summary = _mapping(comparison.get("summary"))
    objective = _mapping(comparison.get("objective"))
    final_result = _mapping(comparison.get("final_result"))
    parameters = _mapping(comparison.get("parameters"))
    lines = ["# 工作流运行比较报告", ""]

    lines.extend(["## 运行概览", ""])
    for label, run in (("左侧运行", left), ("右侧运行", right)):
        lines.extend(
            [
                f"### {label}",
                "",
                f"- 运行 ID：{_markdown_code(run.get('run_id'))}",
                f"- 状态：{_markdown_text(run.get('status'))}",
                f"- 类型：{_markdown_text(run.get('kind'))}",
                f"- 步骤数：{_markdown_text(run.get('step_count'))}",
                f"- 运行详情：{_markdown_link(run.get('detail_url'), '打开运行详情')}",
                "",
            ]
        )
    lines.extend(
        [
            "### 比较摘要",
            "",
            f"- 总体状态：{_markdown_text(summary.get('status'))}",
            f"- 对齐步骤：{_markdown_text(summary.get('step_count'), '0')}",
            f"- 变化步骤：{_markdown_text(summary.get('changed_steps'), '0')}",
            f"- 新增步骤：{_markdown_text(summary.get('added_steps'), '0')}",
            f"- 移除步骤：{_markdown_text(summary.get('removed_steps'), '0')}",
            f"- 参数差异：{_markdown_text(summary.get('parameter_differences'), '0')}",
            f"- 失败或超时步骤：{_markdown_text(summary.get('failures'), '0')}",
            "",
            "## 任务目标",
            "",
            f"- 是否变化：{'是' if objective.get('changed') else '否'}",
            "",
        ]
    )
    for label, key in (("左侧运行", "left"), ("右侧运行", "right")):
        lines.extend(
            [
                f"### {label}任务目标",
                "",
                _markdown_text(objective.get(key)),
                "",
            ]
        )

    lines.extend(
        [
            "## 最终结果",
            "",
            f"- 是否变化：{'是' if final_result.get('changed') else '否'}",
            "",
        ]
    )
    for label, key, run in (("左侧运行", "left", left), ("右侧运行", "right", right)):
        result = _mapping(final_result.get(key))
        status = result.get("status", run.get("status"))
        outputs = _mapping(result.get("outputs"))
        lines.extend(
            [
                f"### {label}最终结果",
                "",
                f"- 状态：{_markdown_text(status)}",
                "",
            ]
        )
        if status != "succeeded" or not outputs:
            lines.extend(["未生成最终结果。", ""])
            continue
        for step_id, output in outputs.items():
            lines.extend(
                [
                    f"#### 终端步骤 {_markdown_code(step_id)}",
                    "",
                    _markdown_json(output),
                    "",
                ]
            )

    lines.extend(
        [
            "## 参数",
            "",
            "### 左侧运行参数",
            "",
            _markdown_json(parameters.get("left", {})),
            "",
            "### 右侧运行参数",
            "",
            _markdown_json(parameters.get("right", {})),
            "",
            "### 参数差异",
            "",
        ]
    )
    parameter_differences = _rows(parameters.get("differences"))
    if not parameter_differences:
        lines.extend(["两个运行的参数没有差异。", ""])
    for difference in parameter_differences:
        lines.extend(
            [
                f"#### {_markdown_code(difference.get('step_id'))} · "
                f"{_markdown_code(difference.get('field'))} "
                f"({_markdown_text(difference.get('change'))})",
                "",
                "左侧值：",
                "",
                _markdown_json(difference.get("left")),
                "",
                "右侧值：",
                "",
                _markdown_json(difference.get("right")),
                "",
            ]
        )

    failures = _rows(comparison.get("failures"))
    lines.extend(["## 失败步骤", ""])
    if not failures:
        lines.extend(["没有失败或超时步骤。", ""])
    for failure in failures:
        lines.extend(
            [
                f"### {_markdown_code(failure.get('run_id'))} · "
                f"{_markdown_code(failure.get('step_id'))}",
                "",
                f"- 状态：{_markdown_text(failure.get('status'))}",
                f"- 运行详情：{_markdown_link(failure.get('detail_url'), '打开运行详情')}",
                f"- 步骤：{_markdown_link(failure.get('step_url'), '打开失败步骤')}",
                "- 错误信息：",
                "",
                _markdown_json(failure.get("error")),
                "",
            ]
        )

    steps = _rows(comparison.get("steps"))
    lines.extend(["## 步骤对比", ""])
    if not steps:
        lines.extend(["没有可比较的步骤。", ""])
    for step in steps:
        lines.extend(
            [
                f"### {_markdown_code(step.get('step_id'))} · {_markdown_text(step.get('change'))}",
                "",
            ]
        )
        differences = step.get("differences")
        if isinstance(differences, list) and differences:
            labels = "、".join(_markdown_text(difference) for difference in differences)
            lines.extend([f"- 差异字段：{labels}", ""])
        for label, key in (("左侧运行", "left"), ("右侧运行", "right")):
            side = step.get(key)
            lines.extend([f"#### {label}", ""])
            if not isinstance(side, Mapping):
                lines.extend(["此运行中没有对应步骤。", ""])
                continue
            lines.extend(
                [
                    f"- 状态：{_markdown_text(side.get('status'))}",
                    f"- 耗时（秒）：{_markdown_text(side.get('duration'))}",
                    f"- 运行详情：{_markdown_link(side.get('detail_url'), '打开运行详情')}",
                    f"- 步骤：{_markdown_link(side.get('step_url'), '打开此运行中的步骤')}",
                    "- 错误信息：",
                    "",
                    _markdown_json(side.get("error")),
                    "",
                    "输入：",
                    "",
                    _markdown_json(side.get("input")),
                    "",
                    "输出：",
                    "",
                    _markdown_json(side.get("output")),
                    "",
                ]
            )
    return "\n".join(lines)


__all__ = ["render_run_comparison_report"]
