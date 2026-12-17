"""Build ZIP delivery bundles from a run's registered artifacts."""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from ..folder_tasks.manager import FolderTaskManager
from ..run_output_gallery import ArtifactViewer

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
    artifacts = viewer.list_artifacts(run_id)
    try:
        state = manager.get_run(run_id)
    except KeyError:
        state = {"run_id": run_id, "execution": "task-recipe", "documents": []}

    instruction = state.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip():
        instruction = "未记录任务指令。"
        try:
            run_dir = manager._run_dir(run_id).resolve()
            instruction_path = (run_dir / "instruction.txt").resolve(strict=True)
            if instruction_path.is_relative_to(run_dir) and instruction_path.is_file():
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
            content = viewer.read_artifact(run_id, summary_artifact["artifact_id"])[0]
            try:
                summary = content.decode("utf-8").strip() or summary
            except UnicodeError:
                pass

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
        "instruction": instruction.strip(),
        "summary": summary.strip(),
        "documents": results,
        "artifacts": artifacts,
    }
    lines = [
        "# 任务执行结果",
        "",
        _run_summary(manager, run_id, len(artifacts)),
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
    if results:
        lines.extend(["| 文档 | 状态 | 结果文件 | 失败原因 |", "| --- | --- | --- | --- |"])
        for result in results:
            error = result["error"]
            reason = error.get("message", error.get("type", "未记录")) if error else "无"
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
    if not artifacts:
        lines.extend([
            "",
            "## 无产物说明",
            "",
            "本次运行没有可交付的已登记产物。本包仅包含任务说明、执行结果和清单，"
            "不代表已生成可交付成果。请检查运行状态、失败原因及所用的数据目录。",
        ])
    documents = {
        "任务结果.md": "\n".join([*lines, ""]),
        "文件清单.md": _file_list(artifacts),
        "manifest.json": json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    }
    return _create_archive(viewer, run_id, artifacts, documents)


def _create_archive(
    viewer: ArtifactViewer,
    run_id: str,
    selected: list[dict[str, Any]],
    documents: dict[str, str],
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
            archive.writestr(row["path"], viewer.read_artifact(run_id, row["artifact_id"])[0])
    return buffer.getvalue()


def bundle_filename(package_name: str | None) -> str:
    return f"{safe_bundle_name(package_name)}.zip"


def _delivery_note(package_name: str, note: str, summary: str) -> str:
    title = safe_bundle_name(package_name)
    body = note.strip()
    introduction = body or "请在此补充交付说明。"
    return f"# {title}\n\n{introduction}\n\n{summary}"


def _run_summary(manager: FolderTaskManager, run_id: str, artifact_count: int) -> str:
    try:
        run = manager.get_run(run_id)
    except KeyError:
        return (
            "## 任务摘要\n\n"
            "- 运行编号：配方运行\n"
            "- 任务状态：未关联文件任务记录\n"
            "- 本包成果：已登记并可读取的文件"
        )

    executions = {"local": "本地执行", "agent": "代理执行"}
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


def _file_list(artifacts: list[dict[str, Any]]) -> str:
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
    return "\n".join([*lines, ""])


__all__ = [
    "bundle_filename",
    "create_delivery_bundle",
    "create_task_artifact_bundle",
    "list_delivery_artifacts",
    "safe_bundle_name",
]
