"""Render workflow run details as shareable Markdown or HTML reports."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..task_recipes import redact_credentials

_STATUS_LABELS = {
    "succeeded": "成功",
    "failed": "失败",
    "running": "运行中",
    "pending": "等待中",
    "awaiting_approval": "等待审批",
    "awaiting_input": "等待输入",
    "cancelled": "已取消",
    "skipped": "已跳过",
    "missing": "缺失",
    "timed_out": "超时",
    "rejected": "已拒绝",
}
_ATTEMPT_KIND_LABELS = {
    "original": "原始执行",
    "retry": "重试",
}


def render_run_report(
    run: Mapping[str, Any],
    format: str = "markdown",
    *,
    displayed_steps: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Render run details as JSON, Markdown, or standalone HTML."""
    if not isinstance(run, Mapping):
        raise ValueError("运行详情必须是对象。")
    run = _sanitize(run)
    if format == "json":
        return _render_json(run)
    if format == "markdown":
        if displayed_steps is not None and (
            not isinstance(displayed_steps, Sequence)
            or isinstance(displayed_steps, str | bytes)
            or any(not isinstance(step, Mapping) for step in displayed_steps)
        ):
            raise ValueError("显示步骤必须是对象序列。")
        sanitized_steps = _sanitize(displayed_steps) if displayed_steps is not None else None
        return _render_markdown(run, sanitized_steps)
    if displayed_steps is not None:
        raise ValueError("仅 Markdown 报告支持筛选步骤。")
    if format == "html":
        return _render_html(run)
    raise ValueError("报告格式必须是 json、markdown 或 html。")


def render_handoff_report(
    run: Mapping[str, Any],
    timeline: Mapping[str, Any] | None = None,
    *,
    artifacts_root: str | Path | None = None,
) -> str:
    """Render a concise Markdown handoff for a saved workflow run."""
    if not isinstance(run, Mapping):
        raise ValueError("运行详情必须是对象。")
    if timeline is not None and not isinstance(timeline, Mapping):
        raise ValueError("运行时间线必须是对象。")

    workflow = _mapping(run.get("workflow"))
    goal = _task_goal(run, workflow)
    root = _resolved_path(artifacts_root) if artifacts_root is not None else None
    steps = _run_steps(run)
    events = _handoff_timeline_events(timeline)
    successful_steps = [step for step in steps if step.get("status") == "succeeded"]
    failed_steps = _handoff_failures(run, steps)
    artifacts, missing_artifacts = _handoff_artifacts(run, steps, root)

    lines = [
        "# 运行交接报告",
        "",
        f"- 运行 ID：{_handoff_text(_text(run.get('run_id'), '未知'), limit=120)}",
        f"- 状态：{_handoff_text(_status(run.get('status')), limit=80)}",
        f"- 工作流：{_handoff_text(_workflow_name(workflow), limit=160)}",
    ]
    if run.get("created_at") not in (None, ""):
        lines.append(f"- 创建时间：{_handoff_text(run['created_at'], limit=100)}")
    if run.get("duration_ms") is not None:
        lines.append(f"- 运行耗时：{_duration(run.get('duration_ms'))}")

    lines.extend(["", "## 任务目标", ""])
    lines.append(_code_block(_handoff_text(goal)) if goal not in (None, "") else "未记录任务目标。")

    lines.extend(["", "## 已完成输出", ""])
    if successful_steps:
        for index, step in enumerate(successful_steps, 1):
            step_id = _step_id(step, index)
            summary = _handoff_output_summary(step.get("output"))
            lines.append(f"- {_handoff_text(step_id, limit=120)}：{summary}")
    else:
        lines.append("没有成功步骤输出。")

    lines.extend(["", "## 实际执行时间线", ""])
    if events:
        lines.extend(events)
    else:
        lines.append("未记录实际执行事件。")

    lines.extend(["", "## 失败步骤", ""])
    if failed_steps:
        for step_id, status, error in failed_steps:
            detail = f"- {_handoff_text(step_id, limit=120)}：{_handoff_status(status)}"
            if error:
                detail += f"，{_single_line(error)}"
            lines.append(detail)
    elif run.get("status") in ("failed", "失败"):
        lines.append("运行失败，但未记录具体失败步骤。")
    elif run.get("status") in ("timed_out", "超时"):
        lines.append("运行超时，但未记录具体超时步骤。")
    else:
        lines.append("没有失败或超时步骤。")

    lines.extend(["", "## 文件产物", ""])
    if artifacts:
        lines.extend(
            f"- {_handoff_text(name, limit=120)}：{_inline_code(_handoff_text(path, limit=200))}"
            for name, path in artifacts
        )
    else:
        lines.append("未发现可读取的文件产物。")
    if missing_artifacts:
        for name, path in missing_artifacts:
            safe_name = _handoff_text(name, limit=120)
            safe_path = _inline_code(_handoff_text(path, limit=200))
            lines.append(f"- 缺失文件产物：{safe_name}（{safe_path}）")
    elif artifacts:
        lines.append("- 缺失产物：无")
    else:
        lines.append("- 缺失产物：没有可核对的文件路径")

    return "\n".join(lines) + "\n"


def _render_json(run: Mapping[str, Any]) -> str:
    try:
        return json.dumps(
            run,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError("运行详情必须只包含 JSON 兼容数据。") from error


def _render_markdown(
    run: Mapping[str, Any],
    displayed_steps: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    workflow = _mapping(run.get("workflow"))
    complete_steps = _run_steps(run)
    steps = list(displayed_steps) if displayed_steps is not None else complete_steps
    retries_by_step = _retries_by_step(run)
    title = _workflow_name(workflow)
    goal = _task_goal(run, workflow)
    lines = [f"# 工作流运行报告：{_single_line(title)}", ""]
    lines.extend(_markdown_metadata(run, workflow))
    lines.extend(["", "## 目录", "", "- [运行输入](#运行输入)", "- [步骤](#步骤)"])
    if goal is not None:
        lines.insert(lines.index("- [步骤](#步骤)"), "- [任务目标](#任务目标)")
    for index, step in enumerate(steps, 1):
        lines.append(f"  - [第 {index} 步：{_single_line(_step_id(step, index))}](#step-{index})")
    lines.append("- [最终结果](#最终结果)")
    if goal is not None:
        lines.extend(["", "## 任务目标", "", _code_block(_value_text(goal))])
    lines.extend(["", "## 运行输入", ""])
    inputs = _run_inputs(
        run,
        workflow,
        steps,
        include_workflow_defaults=displayed_steps is None,
    )
    lines.append(_code_block(_json_text(inputs)))
    lines.extend(["", "## 步骤", ""])
    if not steps:
        lines.append(
            "未找到符合条件的步骤。"
            if displayed_steps is not None
            else "此运行尚无步骤记录。"
        )
    for index, step in enumerate(steps, 1):
        step_id = _step_id(step, index)
        status = _status(step.get("status"))
        duration = _duration(step.get("duration_ms"))
        lines.extend([
            f'<a id="step-{index}"></a>',
            f"### 第 {index} 步：{_single_line(step_id)}",
            "",
            f"- 状态：{status}",
            f"- 耗时：{duration}",
        ])
        error = step.get("error")
        if error not in (None, ""):
            lines.extend(["- 失败说明：", "", _code_block(_value_text(error))])
        attempts = retries_by_step.get(step_id, [])
        if attempts:
            lines.extend(["", "#### 各次尝试", ""])
            for attempt_index, attempt in enumerate(attempts, 1):
                attempt_number = _attempt_number(attempt, attempt_index)
                attempt_heading = _attempt_heading(attempt, attempt_number)
                lines.append(
                    f"- {attempt_heading}：{_status(attempt.get('status'))}"
                )
                for key, label in (("started_at", "开始时间"), ("finished_at", "结束时间")):
                    value = attempt.get(key)
                    if value not in (None, ""):
                        lines.append(f"  - {label}：{_single_line(_value_text(value))}")
                attempt_error = attempt.get("error")
                if attempt_error not in (None, ""):
                    lines.extend(["  - 失败说明：", "", _code_block(_value_text(attempt_error))])
                if "output" in attempt:
                    lines.extend([
                        "",
                        f"<details><summary>{attempt_heading}输出</summary>\n\n"
                        f"{_code_block(_json_text(attempt.get('output')))}\n\n</details>",
                    ])
        output = _code_block(_json_text(step.get("output")))
        if not _has_result(step.get("output")):
            output = f"此步骤尚无输出结果。\n\n{output}"
        lines.extend([
            "",
            f"<details><summary>输入</summary>\n\n{_code_block(_json_text(step.get('input')))}\n\n</details>",
            "",
            f"<details><summary>输出</summary>\n\n{output}\n\n</details>",
            "",
        ])
    lines.extend(["## 最终结果", ""])
    final_result, explanation = _final_result(run, complete_steps)
    if displayed_steps is not None and run.get("status") == "failed":
        failure_context = _run_failure_context(run, complete_steps)
        if failure_context:
            explanation = "\n".join(
                item for item in (explanation, "运行失败摘要：", _value_text(failure_context))
                if item
            )
    if explanation:
        lines.append(explanation)
        lines.append("")
    lines.append(_code_block(_json_text(final_result)))
    lines.append("")
    return "\n".join(lines)


def _render_html(run: Mapping[str, Any]) -> str:
    workflow = _mapping(run.get("workflow"))
    steps = _run_steps(run)
    retries_by_step = _retries_by_step(run)
    title = _workflow_name(workflow)
    goal = _task_goal(run, workflow)
    step_links = "".join(
        f'<li><a href="#step-{index}">第 {index} 步：'
        f'{html.escape(_step_id(step, index))}</a></li>'
        for index, step in enumerate(steps, 1)
    )
    step_sections = []
    for index, step in enumerate(steps, 1):
        step_id = html.escape(_step_id(step, index))
        status = html.escape(_status(step.get("status")))
        duration = html.escape(_duration(step.get("duration_ms")))
        error = step.get("error")
        failure = (
            '<p class="failure"><strong>失败说明</strong></p>'
            f'<pre>{html.escape(_value_text(error))}</pre>'
            if error not in (None, "")
            else ""
        )
        attempts = []
        step_attempts = retries_by_step.get(_step_id(step, index), [])
        for attempt_index, attempt in enumerate(step_attempts, 1):
            attempt_number = _attempt_number(attempt, attempt_index)
            attempt_heading = html.escape(_attempt_heading(attempt, attempt_number))
            attempt_error = attempt.get("error")
            attempt_failure = (
                '<p class="failure"><strong>失败说明</strong></p>'
                f'<pre>{html.escape(_value_text(attempt_error))}</pre>'
                if attempt_error not in (None, "")
                else ""
            )
            times = "　".join(
                f"{label}：{html.escape(_value_text(attempt[key]))}"
                for key, label in (("started_at", "开始时间"), ("finished_at", "结束时间"))
                if attempt.get(key) not in (None, "")
            )
            output = (
                f'<details><summary>{attempt_heading}输出</summary>'
                f'<pre>{html.escape(_json_text(attempt.get("output")))}</pre></details>'
                if "output" in attempt
                else ""
            )
            attempt_times = f"　{times}" if times else ""
            attempts.append(
                '<div class="attempt">'
                f'<p>{attempt_heading}：{html.escape(_status(attempt.get("status")))}'
                f'{attempt_times}</p>'
                f'{attempt_failure}{output}</div>'
            )
        attempt_sections = "".join(attempts)
        step_output_note = (
            "<p>此步骤尚无输出结果。</p>" if not _has_result(step.get("output")) else ""
        )
        step_sections.append(
            f'<section class="step" id="step-{index}">'
            f'<h3>第 {index} 步：{step_id}</h3>'
            f'<p>状态：{status}　耗时：{duration}</p>{failure}{attempt_sections}'
            f'<details><summary>输入</summary><pre>{html.escape(_json_text(step.get("input")))}</pre></details>'
            f'<details><summary>输出</summary>{step_output_note}'
            f'<pre>{html.escape(_json_text(step.get("output")))}</pre></details>'
            "</section>"
        )
    final_result, explanation = _final_result(run, steps)
    run_error = run.get("error")
    final_note = explanation or (
        f"运行说明：{_value_text(run_error)}" if run_error not in (None, "") else ""
    )
    metadata = _html_metadata(run, workflow)
    final_html_note = (
        f'<p class="failure">{html.escape(final_note)}</p>' if final_note else ""
    )
    goal_nav = '<li><a href="#task-goal">任务目标</a></li>' if goal is not None else ""
    goal_section = (
        f'<h2 id="task-goal">任务目标</h2><pre>{html.escape(_value_text(goal))}</pre>'
        if goal is not None
        else ""
    )
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)} - 运行报告</title>"
        "<style>"
        "body{max-width:900px;margin:2rem auto;padding:0 1rem;"
        "font:16px/1.65 system-ui,sans-serif;color:#202124}"
        "h1,h2,h3{line-height:1.3}li{margin:.25rem 0}"
        ".metadata{display:grid;grid-template-columns:max-content 1fr;gap:.35rem 1rem}"
        "details{margin:.7rem 0;border:1px solid #d8dce2;border-radius:6px;padding:.65rem .85rem}"
        "summary{cursor:pointer;font-weight:600}pre{overflow:auto;white-space:pre-wrap;"
        "overflow-wrap:anywhere;background:#f5f6f8;padding:.8rem;border-radius:4px}"
        ".step{border-top:1px solid #d8dce2;padding:.5rem 0 1rem}"
        ".attempt{margin:.8rem 0;padding-left:.8rem;border-left:2px solid #d8dce2}"
        ".failure{color:#a21b1b;font-weight:600}"
        "</style></head><body>"
        f"<h1>工作流运行报告：{html.escape(title)}</h1>"
        f'<dl class="metadata">{metadata}</dl>'
        f'<h2>目录</h2><nav><ul>{goal_nav}<li><a href="#inputs">运行输入</a></li>'
        f'<li><a href="#steps">步骤</a><ul>{step_links}</ul></li>'
        '<li><a href="#final-result">最终结果</a></li></ul></nav>'
        f'{goal_section}'
        f'<h2 id="inputs">运行输入</h2><pre>'
        f'{html.escape(_json_text(_run_inputs(run, workflow, steps)))}</pre>'
        f'<h2 id="steps">步骤</h2>{"".join(step_sections) or "<p>此运行尚无步骤记录。</p>"}'
        f'<h2 id="final-result">最终结果</h2>'
        f"{final_html_note}"
        f"<pre>{html.escape(_json_text(final_result))}</pre>"
        "</body></html>\n"
    )


def _markdown_metadata(run: Mapping[str, Any], workflow: Mapping[str, Any]) -> list[str]:
    rows = [
        f"- 工作流：{_single_line(_workflow_name(workflow))}",
        f"- 运行 ID：{_single_line(_text(run.get('run_id'), '未知'))}",
        f"- 状态：{_status(run.get('status'))}",
    ]
    for key, label in (("kind", "运行类型"), ("source_run_id", "来源运行 ID")):
        if run.get(key) not in (None, ""):
            rows.append(f"- {label}：{_single_line(str(run[key]))}")
    if run.get("created_at") not in (None, ""):
        rows.append(f"- 创建时间：{_single_line(str(run['created_at']))}")
    if run.get("duration_ms") not in (None, ""):
        rows.append(f"- 运行耗时：{_duration(run['duration_ms'])}")
    return rows


def _html_metadata(run: Mapping[str, Any], workflow: Mapping[str, Any]) -> str:
    rows = [
        ("工作流", _workflow_name(workflow)),
        ("运行 ID", _text(run.get("run_id"), "未知")),
        ("状态", _status(run.get("status"))),
    ]
    for key, label in (("kind", "运行类型"), ("source_run_id", "来源运行 ID")):
        if run.get(key) not in (None, ""):
            rows.append((label, str(run[key])))
    if run.get("created_at") not in (None, ""):
        rows.append(("创建时间", str(run["created_at"])))
    return "".join(
        f"<dt>{html.escape(label)}</dt><dd>{html.escape(value)}</dd>"
        for label, value in rows
    )


def _run_inputs(
    run: Mapping[str, Any],
    workflow: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    *,
    include_workflow_defaults: bool = True,
) -> Any:
    for key in ("inputs", "input_overrides"):
        if isinstance(run.get(key), (Mapping, list)):
            return run[key]

    step_inputs = {
        _step_id(step, index): _payload_input(step.get("input"))
        for index, step in enumerate(steps, 1)
        if _has_payload_input(step.get("input"))
    }
    if step_inputs:
        return step_inputs

    if not include_workflow_defaults:
        return {}

    tasks = workflow.get("tasks")
    if isinstance(tasks, list):
        configured = {
            _text(task.get("id", task.get("task_id")), f"step-{index}"): task["payload"]["input"]
            for index, task in enumerate(tasks, 1)
            if isinstance(task, Mapping)
            and isinstance(task.get("payload"), Mapping)
            and "input" in task["payload"]
            and not task.get("depends_on")
        }
        if configured:
            return configured
    return {}


def _task_goal(run: Mapping[str, Any], workflow: Mapping[str, Any]) -> Any:
    task = _mapping(run.get("task"))
    for source, keys in (
        (run, ("objective", "task_goal", "goal", "description")),
        (task, ("objective", "goal", "description")),
        (workflow, ("objective", "goal", "description")),
    ):
        for key in keys:
            value = source.get(key)
            if value not in (None, ""):
                return value
    return None


def _final_result(
    run: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]
) -> tuple[Any, str]:
    for key in ("final_output", "final_result", "result"):
        if _has_result(run.get(key)):
            return run[key], ""

    status = run.get("status")
    if status == "failed":
        error = run.get("error")
        explanation = "运行失败，未生成最终结果。"
        if error not in (None, ""):
            explanation += f" 运行说明：{_value_text(error)}"
        return None, explanation
    if status not in (None, "", "succeeded"):
        return None, f"运行状态为{_status(status)}，未生成最终结果。"

    completed = [step for step in steps if step.get("status") == "succeeded"]
    if completed:
        if any(step.get("status") not in ("succeeded", "skipped") for step in steps):
            return None, "步骤尚未全部完成，未生成最终结果。"
        output = completed[-1].get("output")
        if _has_result(output):
            return output, ""
        return None, "最后一个成功步骤尚无输出，未生成最终结果。"
    return None, "尚无步骤生成最终结果。" if not steps else "尚无成功步骤生成结果。"


def _run_failure_context(
    run: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]
) -> str | None:
    error_summary = run.get("错误摘要")
    if error_summary not in (None, "", "没有失败或超时步骤"):
        return _value_text(error_summary)

    failures = run.get("失败步骤")
    if isinstance(failures, Sequence) and not isinstance(failures, str | bytes):
        details = []
        for failure in failures:
            if not isinstance(failure, Mapping):
                continue
            step_id = failure.get("步骤ID", failure.get("step_id"))
            status = failure.get("状态", failure.get("status", "失败"))
            error = failure.get("错误", failure.get("error"))
            detail = f"步骤 {_text(step_id, '未知')} {_text(status, '失败')}"
            if error not in (None, ""):
                detail += f"：{_value_text(error)}"
            details.append(detail)
        if details:
            return "\n".join(details)

    details = []
    for index, step in enumerate(steps, 1):
        status = step.get("status")
        if status not in {"failed", "timed_out"}:
            continue
        status_label = "超时" if status == "timed_out" else "失败"
        detail = f"步骤 {_step_id(step, index)} {status_label}"
        error = step.get("error")
        if error not in (None, ""):
            detail += f"：{_value_text(error)}"
        details.append(detail)
    return "\n".join(details) or None


def _has_result(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (str, Mapping, Sequence)):
        return bool(value)
    return True


def _steps(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        steps = []
        for key, item in value.items():
            if isinstance(item, Mapping):
                step = {"step_id": key, **item}
                if "output" not in step and "result" in step:
                    step["output"] = step["result"]
                steps.append(step)
            else:
                steps.append({"step_id": key, "output": item})
        return steps
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        steps = []
        for item in value:
            if isinstance(item, Mapping):
                step = dict(item)
                if "output" not in step and "result" in step:
                    step["output"] = step["result"]
                steps.append(step)
            else:
                steps.append({"output": item})
        return steps
    return []


def _run_steps(run: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    for key in ("steps", "stage_results", "stages"):
        steps = _steps(run.get(key))
        if steps:
            return steps
    return []


def _retries_by_step(run: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    retries = run.get("retries")
    if not isinstance(retries, Sequence) or isinstance(retries, str | bytes):
        return {}
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for retry in retries:
        if not isinstance(retry, Mapping):
            continue
        step_id = retry.get("step_id")
        if not isinstance(step_id, str) or not step_id:
            continue
        grouped.setdefault(step_id, []).append(retry)
    return grouped


def _attempt_number(attempt: Mapping[str, Any], fallback: int) -> int:
    value = attempt.get("attempt")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return fallback


def _attempt_heading(attempt: Mapping[str, Any], attempt_number: int) -> str:
    heading = f"第 {attempt_number} 次尝试"
    kind_value = attempt.get("kind")
    kind = _ATTEMPT_KIND_LABELS.get(kind_value) if isinstance(kind_value, str) else None
    return f"{heading}（{kind}）" if kind else heading


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _handoff_text(value: Any, *, limit: int = 240) -> str:
    sanitized = _sanitize(value)
    text = " ".join(_value_text(sanitized).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _handoff_output_summary(output: Any) -> str:
    if output is None:
        return "无输出内容"
    if isinstance(output, Mapping):
        if isinstance(output.get("path"), str) and output.get("path"):
            filename = output.get("filename")
            if isinstance(filename, str) and filename:
                return f"已生成文件 {_handoff_filename(filename)}"
            return "已生成文件产物"
        selected = {}
        for key, value in output.items():
            if isinstance(key, str) and _omit_handoff_field(key):
                continue
            if isinstance(key, str) and _omit_handoff_path_field(key):
                continue
            selected[key] = _handoff_public_value(value)
            if len(selected) == 3:
                break
        if not selected:
            return "有输出，内容已省略"
        return _handoff_text(selected)
    if isinstance(output, Sequence) and not isinstance(output, str | bytes):
        public_values = [_handoff_public_value(item) for item in output[:3]]
        return _handoff_text(public_values)
    return _handoff_text(output)


def _handoff_public_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: _handoff_public_value(item)
            for key, item in value.items()
            if not isinstance(key, str)
            or (not _omit_handoff_field(key) and not _omit_handoff_path_field(key))
        }
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [_handoff_public_value(item) for item in value[:3]]
    return _sanitize(value)


def _omit_handoff_field(field: str) -> bool:
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field).lower()
    return _is_environment_field(field) or bool(
        re.search(r"(?:^|[^a-z0-9])(?:prompt|input|log|logs)(?:$|[^a-z0-9])", normalized)
    )


def _omit_handoff_path_field(field: str) -> bool:
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field).lower()
    parts = re.split(r"[^a-z0-9]+", normalized)
    path_fields = {"path", "paths", "directory", "directories", "dir", "cwd", "workdir"}
    return bool(path_fields & set(parts)) or normalized.replace("_", "").endswith("path")


def _handoff_filename(value: Any) -> str:
    text = _handoff_text(value, limit=120).replace("\\", "/")
    return text.rsplit("/", 1)[-1] or "未知文件"


def _handoff_timeline_events(timeline: Mapping[str, Any] | None) -> list[str]:
    if timeline is None:
        return []
    steps = _steps(timeline.get("steps"))
    actual = []
    for index, step in enumerate(steps, 1):
        order = step.get("start_order")
        started_at = step.get("started_at")
        if started_at is None:
            started_at = step.get("step_started_at")
        duration_ms = step.get("duration_ms")
        has_order = isinstance(order, (int, float)) and not isinstance(order, bool)
        has_start_time = started_at not in (None, "")
        has_duration = isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool)
        if not (has_order or has_start_time or has_duration):
            continue
        actual.append((index, step, order, started_at, duration_ms))

    actual.sort(key=lambda event: (
        not (isinstance(event[2], (int, float)) and not isinstance(event[2], bool)),
        event[2] if isinstance(event[2], (int, float)) and not isinstance(event[2], bool) else 0,
        event[0],
    ))
    result = []
    for fallback_index, step, order, started_at, duration_ms in actual:
        labels = []
        if isinstance(order, (int, float)) and not isinstance(order, bool):
            labels.append(f"顺序 {_handoff_text(order, limit=40)}")
        labels.append(f"步骤 {_handoff_text(_step_id(step, fallback_index), limit=120)}")
        labels.append(f"状态 {_status(step.get('status'))}")
        if started_at not in (None, ""):
            labels.append(f"开始 {_handoff_text(started_at, limit=80)}")
        if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool):
            labels.append(f"耗时 {_duration(duration_ms)}")
        result.append("- " + "；".join(labels))
    return result


def _handoff_failures(
    run: Mapping[str, Any], steps: Sequence[Mapping[str, Any]]
) -> list[tuple[str, str, str]]:
    failures: list[tuple[str, str, str]] = []
    seen_step_ids: set[str] = set()
    reported = run.get("失败步骤")
    if isinstance(reported, Sequence) and not isinstance(reported, str | bytes):
        for item in reported:
            if not isinstance(item, Mapping):
                continue
            step_id = item.get("步骤ID", item.get("step_id"))
            if step_id in (None, ""):
                continue
            status = item.get("状态", item.get("status", "failed"))
            if not _is_handoff_failure_status(status):
                continue
            error = item.get("错误", item.get("error"))
            safe_step_id = _handoff_text(step_id, limit=120)
            safe_error = _handoff_text(error) if error else ""
            failures.append((safe_step_id, _handoff_status(status), safe_error))
            seen_step_ids.add(safe_step_id)

    for index, step in enumerate(steps, 1):
        status = step.get("status")
        if not _is_handoff_failure_status(status):
            continue
        safe_step_id = _handoff_text(_step_id(step, index), limit=120)
        if safe_step_id in seen_step_ids:
            continue
        error = step.get("error")
        failures.append((
            safe_step_id,
            _handoff_status(status),
            _handoff_text(error) if error else "",
        ))
        seen_step_ids.add(safe_step_id)
    return failures


def _is_handoff_failure_status(value: Any) -> bool:
    return value in ("failed", "timed_out", "失败", "超时")


def _handoff_status(value: Any) -> str:
    if value == "失败":
        return "失败"
    if value == "超时":
        return "超时"
    return _status(value)


def _handoff_artifacts(
    run: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    root: Path | None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    artifacts: list[tuple[str, str]] = []
    missing: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(path_value: Any, name_value: Any = None, *, missing_hint: bool = False) -> None:
        if not isinstance(path_value, str) or not path_value.strip():
            return
        path = Path(path_value).expanduser()
        resolved = _artifact_candidate(path, root)
        try:
            key = str(resolved.resolve())
        except (OSError, RuntimeError):
            key = path.as_posix()
        if key in seen:
            return
        seen.add(key)
        scoped = _artifact_is_within_root(path, root)
        exists = scoped and _is_readable_file(resolved)
        display_path = _handoff_artifact_path(path, root, resolved)
        name = _handoff_filename(name_value or path.name)
        if exists:
            artifacts.append((name, display_path))
        elif missing_hint:
            missing.append((name, display_path))

    reported = run.get("已生成成果")
    if isinstance(reported, Sequence) and not isinstance(reported, str | bytes):
        for item in reported:
            if isinstance(item, Mapping):
                add(
                    item.get("位置", item.get("path")),
                    item.get("名称", item.get("filename")),
                    missing_hint=True,
                )

    reported_paths = run.get("已生成成果路径")
    if isinstance(reported_paths, Sequence) and not isinstance(reported_paths, str | bytes):
        for path in reported_paths:
            add(path, missing_hint=True)

    workflow = _mapping(run.get("workflow"))
    write_file_steps = set()
    tasks = workflow.get("tasks")
    if isinstance(tasks, Sequence) and not isinstance(tasks, str | bytes):
        for task in tasks:
            if not isinstance(task, Mapping):
                continue
            payload = _mapping(task.get("payload"))
            task_id = task.get("id", task.get("task_id"))
            if payload.get("operation") == "write_file" and isinstance(task_id, str):
                write_file_steps.add(task_id)
    for index, step in enumerate(steps, 1):
        if step.get("status") != "succeeded" or _step_id(step, index) not in write_file_steps:
            continue
        output = _mapping(step.get("output"))
        path_value = output.get("path")
        add(path_value, output.get("filename"), missing_hint=True)

    return artifacts, missing


def _resolved_path(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    try:
        return Path(value).expanduser().resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        return Path(value).expanduser()


def _artifact_candidate(path: Path, root: Path | None) -> Path:
    if path.is_absolute():
        return path
    return root / path if root is not None else path


def _artifact_is_within_root(path: Path, root: Path | None) -> bool:
    if root is None or path.is_absolute():
        return True
    try:
        (root / path).resolve().relative_to(root)
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _is_readable_file(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        with path.open("rb"):
            return True
    except (OSError, ValueError):
        return False


def _handoff_artifact_path(path: Path, root: Path | None, candidate: Path) -> str:
    try:
        resolved = candidate.resolve()
        if root is not None:
            relative = resolved.relative_to(root)
            return relative.as_posix() or "."
    except (OSError, RuntimeError, ValueError):
        pass
    if path.is_absolute():
        return path.name or "未知文件"
    if ".." in path.parts:
        return path.name or "未知文件"
    return path.as_posix()


def _inline_code(value: str) -> str:
    longest = max((len(match.group()) for match in re.finditer(r"`+", value)), default=0)
    fence = "`" * (longest + 1)
    padding = " " if value.startswith(("`", " ")) or value.endswith(("`", " ")) else ""
    return f"{fence}{padding}{value}{padding}{fence}"


def _workflow_name(workflow: Mapping[str, Any]) -> str:
    return _text(workflow.get("name"), _text(workflow.get("id"), "未命名工作流"))


def _step_id(step: Mapping[str, Any], index: int) -> str:
    for key in ("step_id", "stage_id", "task_id", "stage", "id", "name"):
        if key in step:
            return _text(step[key], f"步骤 {index}")
    return f"步骤 {index}"


def _status(value: Any) -> str:
    text = _text(value, "未知")
    return _STATUS_LABELS.get(text, text)


def _duration(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "未记录"
    return f"{value:g} 毫秒"


def _json_text(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    except (TypeError, ValueError):
        try:
            return repr(value)
        except Exception:
            return f"<{type(value).__name__} 无法序列化>"


def _value_text(value: Any) -> str:
    return value if isinstance(value, str) else _json_text(value)


def _code_block(value: str) -> str:
    longest = max((len(match.group()) for match in re.finditer(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{value}\n{fence}"


def _payload_input(value: Any) -> Any:
    payload = value.get("payload") if isinstance(value, Mapping) else None
    return payload.get("input") if isinstance(payload, Mapping) else None


def _has_payload_input(value: Any) -> bool:
    payload = value.get("payload") if isinstance(value, Mapping) else None
    return isinstance(payload, Mapping) and "input" in payload


def _text(value: Any, fallback: str) -> str:
    return value if isinstance(value, str) and value else fallback


def _single_line(value: str) -> str:
    return " ".join(value.splitlines())


_SENSITIVE_FIELD = re.compile(
    r"(?:^|[^a-z0-9])(?:api[_-]?key|access[_-]?(?:key|token)|"
    r"auth(?:entication|orization)?|credential|password|private[_-]?key|"
    r"refresh[_-]?token|secret|token|cookie|session[_-]?id)(?:$|[^a-z0-9])",
    re.I,
)
_TOKEN_METRIC_FIELD = re.compile(
    r"^(?:(?:prompt|completion|input|output|total|cached|reasoning)[_-]?tokens?|"
    r"tokens?[_-]?(?:count|used|usage|total))$",
    re.I,
)
_AUTHORIZATION_ASSIGNMENT = re.compile(
    r"(\b(?:auth|authorization)\s*[:=]\s*)[^\r\n]+",
    re.I,
)
_ENV_SECRET_ASSIGNMENT = re.compile(
    r"(?P<name>(?:\b[A-Z][A-Z0-9]*[_-])*"
    r"(?:API[_-]?KEY|ACCESS[_-]?(?:KEY|TOKEN)|AUTH(?:ORIZATION)?|CREDENTIALS?|"
    r"PASSWORD|PRIVATE[_-]?KEY|REFRESH[_-]?TOKEN|SECRET|TOKEN|COOKIE)"
    r"(?:[_-][A-Z0-9]+)*)\s*[:=]\s*"
    r"(?:Bearer\s+[^\s,;]+|\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.I,
)


def _is_environment_field(field: str) -> bool:
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field).lower()
    return any(
        part in {"env", "environment", "environments"}
        for part in re.split(r"[^a-z0-9]+", normalized)
    )


def _redact_text(value: str) -> str:
    value = _AUTHORIZATION_ASSIGNMENT.sub(r"\1[redacted]", value)
    value = _ENV_SECRET_ASSIGNMENT.sub(
        lambda match: match.group(0)
        if _TOKEN_METRIC_FIELD.fullmatch(match.group("name"))
        else "[redacted]",
        value,
    )
    return redact_credentials(value)


def _sanitize(value: Any, field: Any = None) -> Any:
    if isinstance(field, str):
        normalized_field = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", field).lower()
        if _SENSITIVE_FIELD.search(normalized_field) and not _TOKEN_METRIC_FIELD.fullmatch(
            normalized_field
        ):
            return "[redacted]"
    if isinstance(value, Mapping):
        sanitized = {}
        for key, item in value.items():
            if isinstance(key, str) and _is_environment_field(key):
                continue
            sanitized_key = _redact_text(key) if isinstance(key, str) else key
            sanitized[sanitized_key] = _sanitize(item, key)
        return sanitized
    if isinstance(value, Sequence) and not isinstance(value, str | bytes):
        return [_sanitize(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


__all__ = ["render_handoff_report", "render_run_report"]
