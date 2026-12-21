"""Build ZIP delivery bundles from a run's registered artifacts."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime
from html import escape
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from ..artifact_store import ArtifactStoreError, FileArtifactStore
from ..folder_tasks.manager import FolderTaskManager
from ..run_output_gallery import ArtifactViewer, _relative_path
from ..trace import EventLedger

_STATUS_LABELS = {
    "completed": "已完成",
    "succeeded": "成功",
    "failed": "失败",
    "cancelled": "已取消",
    "running": "运行中",
    "queued": "排队中",
    "paused": "已暂停",
    "awaiting_answer": "等待补充信息",
    "awaiting_approval": "等待审批",
    "cancelling": "正在取消",
}


def list_delivery_artifacts(manager: FolderTaskManager, run_id: str) -> list[dict[str, Any]]:
    """List readable, completed run deliverables, or [] when none are available."""
    return ArtifactViewer(manager).list_artifacts(run_id)


def safe_bundle_name(value: str | None) -> str:
    """Return a plain ZIP download name without a path or platform metacharacters."""
    name = value.strip() if isinstance(value, str) else ""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "任务成果包"


def create_delivery_bundle(
    manager: FolderTaskManager,
    run_id: str,
    artifact_ids: list[str],
    *,
    package_name: str = "任务成果包",
    note: str = "",
) -> bytes:
    """Create a ZIP containing exactly the selected run artifacts and Chinese docs."""
    if not isinstance(artifact_ids, list) or not all(
        isinstance(identity, str) for identity in artifact_ids
    ):
        raise ValueError("请选择有效的成果文件。")
    selected_ids = list(dict.fromkeys(artifact_ids))
    if not selected_ids:
        raise ValueError("请至少选择一个成果文件。")
    if not isinstance(package_name, str):
        raise ValueError("包名必须是文字。")
    if not isinstance(note, str):
        raise ValueError("交付说明必须是文字。")

    viewer = ArtifactViewer(manager)
    available = {row["artifact_id"]: row for row in viewer.list_artifacts(run_id)}
    if any(identity not in available for identity in selected_ids):
        raise KeyError("所选成果不属于本次运行或已不可读取。")
    selected = [available[identity] for identity in selected_ids]
    documents = {
        "交付说明.md": _delivery_note(
            package_name, note, _run_summary(manager, run_id, len(selected))
        ),
        "文件清单.md": _file_list(selected),
    }
    return _create_archive(viewer, run_id, selected, documents)


def create_task_artifact_bundle(manager: FolderTaskManager, run_id: str) -> bytes:
    """Archive task results and all readable run artifacts, even when there are none."""
    viewer = ArtifactViewer(manager)
    state = _task_run_state(manager, run_id)
    artifacts, missing_artifacts, artifact_contents = _task_artifacts(viewer, run_id, state)

    instruction = state.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        instruction = "未记录任务指令。"
        try:
            instruction_path = manager._run_dir(run_id) / "instruction.txt"
            if _safe_task_source(manager.root, instruction_path):
                instruction = instruction_path.read_text(encoding="utf-8")
        except (OSError, RuntimeError, UnicodeError):
            pass

    summary = state.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        summary_artifact = next(
            (row for row in artifacts if row["name"].casefold() == "summary.md"), None
        )
        summary = "未记录独立的结果摘要；任务输出请见成果文件。"
        if summary_artifact is not None:
            content = artifact_contents[summary_artifact["artifact_id"]]
            try:
                summary = content.decode("utf-8").strip() or summary
            except UnicodeError:
                pass

    goal = next(
        (state[key] for key in ("goal", "objective", "task_goal") if state.get(key)),
        instruction,
    )
    steps = state.get("steps") or state.get("step_results") or []
    artifact_paths = {row["path"] for row in artifacts}
    results = []
    for document in state.get("documents", []):
        result_path = f"results/{document.get('path', '')}.result.md"
        results.append({
            "path": document.get("path", "未记录"),
            "status": document.get("status", "unknown"),
            "result": result_path if result_path in artifact_paths else None,
            "error": document.get("error"),
        })
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "status": state.get("status", "unknown"),
        "execution": state.get("execution", "unknown"),
        "goal": goal,
        "instruction": instruction.strip(),
        "summary": summary.strip(),
        "steps": steps,
        "documents": results,
        "artifacts": artifacts,
        "missing_artifacts": missing_artifacts,
    }
    lines = [
        "# 任务执行结果",
        "",
        _run_summary(manager, run_id, len(artifacts), state=state),
        "",
        "## 任务目标",
        "",
        _record_text(goal),
        "",
        "## 任务指令",
        "",
        instruction.strip(),
        "",
        "## 结果摘要",
        "",
        summary.strip(),
        "",
        "## 文档执行结果",
        "",
    ]
    status_note = _task_status_note(state.get("status"))
    if status_note:
        lines.extend([status_note, ""])
    if results:
        lines.extend(["| 文档 | 状态 | 结果文件 | 失败原因 |", "| --- | --- | --- | --- |"])
        for result in results:
            error = result["error"]
            reason = _error_reason(error)
            cells = [
                result["path"],
                _STATUS_LABELS.get(result["status"], result["status"]),
                result["result"] or "无独立结果文件；请查看成果清单",
                reason,
            ]
            escaped = [str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells]
            lines.append("| " + " | ".join(escaped) + " |")
    else:
        lines.append("无文档执行记录；任务输出请见成果清单。")
    if steps:
        lines.extend(["", "## 步骤结果", "", _record_text(steps)])
    lines.extend(["", "## 成果路径", ""])
    lines.extend(
        [f"- `{_markdown_cell(row['path'])}`" for row in artifacts]
        or ["没有可交付的已登记且可读取的成果文件。"]
    )
    if missing_artifacts:
        lines.extend(["", _missing_artifact_list(missing_artifacts)])
    if not artifacts:
        lines.extend([
            "",
            "## 无产物说明",
            "",
            "本次运行没有可交付的已登记产物。本包仅包含任务说明、执行结果和清单，"
            "不代表已生成可交付成果。请检查运行状态、失败原因及所用的数据目录。",
        ])
    documents = {
        "index.html": _task_index(manifest),
        "任务结果.md": "\n".join([*lines, ""]),
        "文件清单.md": _file_list(artifacts, missing_artifacts),
        "manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    }
    return _create_archive(
        viewer, run_id, artifacts, documents, artifact_contents=artifact_contents
    )


def _task_run_state(manager: FolderTaskManager, run_id: str) -> dict[str, Any]:
    try:
        return manager.get_run(run_id)
    except KeyError:
        trace_path = manager.root / "task-recipe-traces.sqlite"
        if not trace_path.is_file():
            raise
    events = EventLedger(trace_path).events(run_id)
    if not events:
        raise KeyError(run_id)
    submitted = next((event for event in events if event.kind == "run.submitted"), None)
    output = next((event for event in reversed(events) if event.kind == "llm.completed"), None)
    terminal = next((event for event in reversed(events) if event.kind in {
        "run.completed", "run.failed", "run.cancelled", "run.budget_exhausted",
    }), None)
    status = "running"
    if terminal is not None:
        status = terminal.payload.get("status") or {
            "run.budget_exhausted": "cancelled",
        }.get(terminal.kind, terminal.kind.removeprefix("run."))
    return {
        "run_id": run_id,
        "execution": "task-recipe",
        "status": status,
        "instruction": submitted.payload.get("request") if submitted else None,
        "summary": output.payload.get("output") if output else None,
        "created_at": submitted.timestamp if submitted else None,
        "completed_at": terminal.timestamp if terminal else None,
        "documents": [],
    }


def _task_artifacts(
    viewer: ArtifactViewer, run_id: str, state: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, bytes]]:
    rows = viewer.list_artifacts(run_id, include_missing=True)
    sources = {}
    run_dir = viewer.manager._run_dir(run_id)
    for item in state.get("artifacts", []):
        identity = item.get("id")
        sources[identity] = run_dir / "artifacts" / f"{identity}.blob"
    for document in state.get("documents", []):
        result_file = _relative_path(document.get("result_file"))
        if result_file is None or PurePosixPath(result_file).name != result_file:
            continue
        identity = hashlib.sha256(
            f"document-result:{run_id}:{document.get('id')}:{result_file}".encode()
        ).hexdigest()[:16]
        sources[identity] = run_dir / "results" / result_file
    if state.get("execution") == "task-recipe":
        recipe_rows = viewer._recipe_artifacts(run_id, include_missing=True)
        if recipe_rows:
            store = FileArtifactStore(viewer.manager.root / "task-recipe-artifacts")
            for row, reference in recipe_rows:
                sources[row["artifact_id"]] = store._path(reference["digest"])

    artifacts = []
    missing_by_path = {}
    contents = {}
    for row in rows:
        row = dict(row)
        source = sources.get(row["artifact_id"])
        if source is not None and not _safe_task_source(viewer.manager.root, source):
            row.update(status="missing", missing_reason="成果文件缺失、越界或含符号链接，未打包")
        if row.get("status") != "missing":
            try:
                if source is None:
                    raise KeyError(row["artifact_id"])
                content = viewer.read_artifact(run_id, row["artifact_id"])[0]
                if not _safe_task_source(viewer.manager.root, source):
                    raise OSError("artifact source changed")
            except (ArtifactStoreError, KeyError, OSError, RuntimeError, ValueError):
                row.update(status="missing", missing_reason="文件已移走或无法读取")
            else:
                row["size"] = len(content)
                artifacts.append(row)
                contents[row["artifact_id"]] = content
                continue
        missing_by_path.setdefault(row["path"], row)

    readable_paths = {row["path"] for row in artifacts}
    for declaration in state.get("declared_artifacts", []):
        path = _relative_path(declaration.get("path"))
        if path is None or path in readable_paths:
            continue
        missing = missing_by_path.setdefault(path, {
            "artifact_id": declaration.get("artifact_id"),
            "name": PurePosixPath(path).name,
            "path": path,
            "size": declaration.get("size"),
            "source_step": declaration.get("source_step") or "未记录",
            "status": "missing",
            "missing_reason": "已声明，但未生成或未登记可读取的成果文件",
        })
        if declaration.get("display_name"):
            missing["display_name"] = declaration["display_name"]
    missing_artifacts = [
        row for path, row in missing_by_path.items() if path not in readable_paths
    ]
    return artifacts, missing_artifacts, contents


def _safe_task_source(root: Path, path: Path) -> bool:
    try:
        return (
            path.resolve(strict=True).is_relative_to(root)
            and path.is_file()
            and not any(part.is_symlink() for part in (path, *path.parents))
        )
    except (OSError, RuntimeError):
        return False


def _task_status_note(status: Any) -> str:
    if status in {"completed", "succeeded"}:
        return ""
    return "任务尚未成功完成；本包记录当前执行状态与已有成果，不代表任务已成功交付。"


def _record_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _error_reason(error: Any) -> str:
    if isinstance(error, dict):
        return str(error.get("message") or error.get("type") or "未记录")
    return str(error) if error else "无"


def _markdown_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("`", "\\`").replace("\n", " ").replace("\r", " ")


def _missing_artifact_list(artifacts: list[dict[str, Any]]) -> str:
    lines = [
        "## 缺失成果（未打包）",
        "",
        "以下成果已声明或已登记，但当前没有可安全读取的真实文件，未计入可交付成果。",
        "",
        "| 相对路径 | 名称 | 来源步骤 | 缺失原因 |",
        "| --- | --- | --- | --- |",
    ]
    for row in artifacts:
        cells = [
            row["path"], row.get("display_name") or row["name"],
            row.get("source_step", "未记录"), row["missing_reason"],
        ]
        lines.append("| " + " | ".join(_markdown_cell(cell) for cell in cells) + " |")
    return "\n".join([*lines, ""])


def _task_index(manifest: dict[str, Any]) -> str:
    def text(value: Any) -> str:
        return escape(str(value), quote=True)

    def link(path: str, label: str | None = None) -> str:
        return f'<a href="{text(quote(path, safe="/"))}">{text(label or path)}</a>'

    status = manifest["status"]
    status_label = _STATUS_LABELS.get(status, "未知")
    lines = [
        "<!doctype html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">',
        "<title>任务交付总览</title>",
        "<style>body{max-width:1080px;margin:2rem auto;padding:0 1rem;"
        "font:16px/1.65 system-ui,sans-serif;color:#182536;background:#fafbfc}"
        "h1,h2{line-height:1.35}nav{display:flex;flex-wrap:wrap;gap:1rem}"
        "a{color:#075ca8}pre{white-space:pre-wrap;overflow-wrap:anywhere;"
        "padding:1rem;background:#eef2f6;border-radius:.4rem}"
        "table{width:100%;border-collapse:collapse;margin:1rem 0}"
        "th,td{border:1px solid #cad3df;padding:.6rem;text-align:left;"
        "overflow-wrap:anywhere}th{background:#eef2f6}"
        ".notice{border-left:4px solid #b86b00;padding:.7rem 1rem;background:#fff4da}"
        "code{overflow-wrap:anywhere}footer{margin:2rem 0;color:#526171}</style></head><body>",
        "<header><h1>任务交付总览</h1>",
        "<p>请先将 ZIP 完整解压，再打开此页；本页无需联网即可查看。"
        "以下链接均指向包内本地文件。</p>",
        f'<p>运行编号：<code>{text(manifest["run_id"])}</code></p>',
        f"<p>运行状态：<strong>{text(status_label)}</strong>（{text(status)}）</p>",
        "<nav aria-label=\"包内说明\">"
        + " ".join(link(path) for path in ("任务结果.md", "文件清单.md", "manifest.json"))
        + "</nav></header><main>",
    ]
    if note := _task_status_note(status):
        lines.append(f'<p class="notice">{text(note)}</p>')
    for heading, value in (
        ("任务目标", manifest["goal"]),
        ("任务指令", manifest["instruction"]),
        ("结果摘要", manifest["summary"]),
    ):
        lines.append(f"<section><h2>{heading}</h2><pre>{text(_record_text(value))}</pre></section>")
    lines.append("<section><h2>文档执行结果</h2>")
    if manifest["documents"]:
        lines.append(
            "<table><thead><tr><th>文档</th><th>状态</th><th>结果文件</th>"
            "<th>失败原因</th></tr></thead><tbody>"
        )
        for result in manifest["documents"]:
            result_link = link(result["result"]) if result["result"] else "无独立结果文件"
            label = _STATUS_LABELS.get(result["status"], result["status"])
            lines.append(
                f'<tr><td>{text(result["path"])}</td><td>{text(label)}</td>'
                f'<td>{result_link}</td><td>{text(_error_reason(result["error"]))}</td></tr>'
            )
        lines.append("</tbody></table>")
    else:
        lines.append("<p>无文档执行记录；任务输出请见成果清单。</p>")
    lines.append("</section>")
    if manifest["steps"]:
        lines.append(
            "<section><h2>步骤结果</h2><pre>"
            + text(_record_text(manifest["steps"])) + "</pre></section>"
        )
    lines.append("<section><h2>可交付成果</h2>")
    if manifest["artifacts"]:
        lines.append(
            "<p>仅列出本次运行已登记且可安全读取的成果，点击相对路径打开。</p>"
            "<table><thead><tr><th>相对路径</th><th>大小</th><th>来源步骤</th>"
            "</tr></thead><tbody>"
        )
        for row in manifest["artifacts"]:
            lines.append(
                f'<tr><td>{link(row["path"])}</td><td>{text(row["size"])} 字节</td>'
                f'<td>{text(row.get("source_step", "未记录"))}</td></tr>'
            )
        lines.append("</tbody></table>")
    else:
        lines.append(
            '<p class="notice">本次运行没有可交付的已登记产物。本包仅包含任务说明、'
            "执行结果和清单，不代表已生成可交付成果。请检查运行状态、失败原因及数据目录。</p>"
        )
    lines.append("</section>")
    if manifest["missing_artifacts"]:
        lines.append(
            "<section><h2>缺失成果（未打包）</h2>"
            "<p>以下成果已声明或已登记，但当前没有可安全读取的真实文件；不会生成虚假下载链接。</p>"
            "<table><thead><tr><th>相对路径</th><th>名称</th><th>来源步骤</th>"
            "<th>缺失原因</th></tr></thead><tbody>"
        )
        for row in manifest["missing_artifacts"]:
            cells = [
                row["path"], row.get("display_name") or row["name"],
                row.get("source_step", "未记录"), row["missing_reason"],
            ]
            lines.append("<tr>" + "".join(f"<td>{text(cell)}</td>" for cell in cells) + "</tr>")
        lines.append("</tbody></table></section>")
    lines.append(
        "</main><footer>本页为离线交付索引；原始记录请见 manifest.json。</footer>"
        "</body></html>"
    )
    return "\n".join([*lines, ""])


def _create_archive(
    viewer: ArtifactViewer,
    run_id: str,
    selected: list[dict[str, Any]],
    documents: dict[str, str],
    *,
    artifact_contents: dict[str, bytes] | None = None,
) -> bytes:
    paths = [row["path"] for row in selected]
    if len(paths) != len(set(paths)):
        raise ValueError("所选成果存在重复路径，无法安全打包。")
    if set(documents).intersection(paths):
        raise ValueError("所选文件与包内说明文件重名，请先调整成果文件名。")
    occupied_paths = {PurePosixPath(path) for path in [*paths, *documents]}
    if any(parent in occupied_paths for path in occupied_paths for parent in path.parents):
        raise ValueError("所选成果与包内说明文件存在文件/目录路径冲突。")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in documents.items():
            archive.writestr(path, content)
        for row in selected:
            content = (
                viewer.read_artifact(run_id, row["artifact_id"])[0]
                if artifact_contents is None else artifact_contents[row["artifact_id"]]
            )
            archive.writestr(row["path"], content)
    return buffer.getvalue()


def bundle_filename(package_name: str | None) -> str:
    return f"{safe_bundle_name(package_name)}.zip"


def _delivery_note(package_name: str, note: str, summary: str) -> str:
    title = safe_bundle_name(package_name)
    body = note.strip()
    introduction = body or "请在此补充交付说明。"
    return f"# {title}\n\n{introduction}\n\n{summary}"


def _run_summary(
    manager: FolderTaskManager, run_id: str, artifact_count: int,
    *, state: dict[str, Any] | None = None,
) -> str:
    if state is None:
        try:
            state = manager.get_run(run_id)
        except KeyError:
            return (
                "## 任务摘要\n\n"
                "- 运行编号：配方运行\n"
                "- 任务状态：未关联文件任务记录\n"
                "- 本包成果：已登记并可读取的文件"
            )
    run = state

    executions = {"local": "本地执行", "agent": "代理执行", "task-recipe": "工作流模板"}
    lines = [
        "## 任务摘要",
        "",
        f"- 运行编号：`{run_id}`",
        f"- 运行状态：{_STATUS_LABELS.get(run.get('status'), '未知')}",
        f"- 执行方式：{executions.get(run.get('execution'), '未记录')}",
        f"- 创建时间：{_format_timestamp(run.get('created_at'))}",
        f"- 完成时间：{_format_timestamp(run.get('completed_at'))}",
        f"- 本包成果：{artifact_count} 个已登记且可读取的文件",
    ]
    if run.get("status") == "failed" and artifact_count:
        lines.append("- 说明：任务运行失败，但本包仍包含运行过程中已生成并登记的成果。")
    return "\n".join(lines)


def _format_timestamp(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "未记录"
    return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _file_list(
    artifacts: list[dict[str, Any]], missing_artifacts: list[dict[str, Any]] | None = None
) -> str:
    lines = [
        "# 文件清单",
        "",
        "以下文件仅来自本次运行中已登记且当前可读取的成果。"
        if artifacts else "本次运行没有可交付的已登记产物；清单为空。",
        "",
        "| 相对路径 | 类型 | 大小 |",
        "| --- | --- | ---: |",
    ]
    labels = {
        "text": "文本",
        "markdown": "Markdown 文档",
        "image": "图片",
        "csv": "CSV 表格",
    }
    for row in artifacts:
        path = str(PurePosixPath(row["path"])).replace("|", "\\|").replace("`", "\\`")
        kind = labels.get(row["kind"], "其他文件")
        lines.append(f"| `{path}` | {kind} | {row['size']} 字节 |")
    if missing_artifacts:
        lines.extend(["", _missing_artifact_list(missing_artifacts)])
    return "\n".join([*lines, ""])


__all__ = [
    "bundle_filename",
    "create_delivery_bundle",
    "create_task_artifact_bundle",
    "list_delivery_artifacts",
    "safe_bundle_name",
]
