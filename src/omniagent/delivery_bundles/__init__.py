"""Build ZIP delivery bundles from a run's registered artifacts."""

from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from ..folder_tasks.manager import FolderTaskManager
from ..run_output_gallery import ArtifactViewer

_RESERVED_PATHS = {"交付说明.md", "文件清单.md"}


def list_delivery_artifacts(manager: FolderTaskManager, run_id: str) -> list[dict[str, Any]]:
    """List readable, completed deliverables registered to this run."""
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
    paths = [row["path"] for row in selected]
    if len(paths) != len(set(paths)):
        raise ValueError("所选成果存在重复路径，无法安全打包。")
    if _RESERVED_PATHS.intersection(paths):
        raise ValueError("所选文件与包内说明文件重名，请先调整成果文件名。")
    occupied_paths = {PurePosixPath(path) for path in [*paths, *_RESERVED_PATHS]}
    if any(parent in occupied_paths for path in occupied_paths for parent in path.parents):
        raise ValueError("所选成果与包内说明文件存在文件/目录路径冲突。")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "交付说明.md",
            _delivery_note(package_name, note, _run_summary(manager, run_id, len(selected))),
        )
        archive.writestr("文件清单.md", _file_list(selected))
        for row in selected:
            # ArtifactViewer only returns normalized relative paths and reads blobs
            # through the run-scoped artifact registry.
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

    statuses = {
        "completed": "已完成",
        "failed": "失败",
        "cancelled": "已取消",
        "running": "运行中",
        "queued": "排队中",
        "paused": "已暂停",
        "awaiting_answer": "等待补充信息",
        "awaiting_approval": "等待审批",
        "cancelling": "正在取消",
    }
    executions = {"local": "本地执行", "agent": "代理执行"}
    lines = [
        "## 任务摘要",
        "",
        f"- 运行编号：`{run_id}`",
        f"- 运行状态：{statuses.get(run.get('status'), '未知')}",
        f"- 执行方式：{executions.get(run.get('execution'), '未记录')}",
        f"- 创建时间：{_format_timestamp(run.get('created_at'))}",
        f"- 完成时间：{_format_timestamp(run.get('completed_at'))}",
        f"- 本包成果：{artifact_count} 个已登记且可读取的文件",
    ]
    if run.get("status") == "failed":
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
        "以下文件仅来自本次运行中已登记并由用户选择的成果。",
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
    "list_delivery_artifacts",
    "safe_bundle_name",
]
