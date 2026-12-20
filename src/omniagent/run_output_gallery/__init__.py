"""Read and package the real deliverables registered by a workflow run."""

from __future__ import annotations

import hashlib
import io
import mimetypes
import re
import zipfile
from datetime import UTC, datetime
from os import fstat, stat_result
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from ..artifact_store import ArtifactRef, FileArtifactStore
from ..folder_tasks.manager import FolderTaskManager
from ..submission import open_artifact
from ..trace import EventLedger

_ARTIFACT_ID = re.compile(r"^[a-f0-9]{16}$")
_IMAGE_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"}


class ArtifactViewer:
    """List, preview, download and export actual files from one run manager."""

    def __init__(self, manager: FolderTaskManager):
        self.manager = manager

    def list_artifacts(
        self, run_id: str, *, include_missing: bool = False
    ) -> list[dict[str, Any]]:
        try:
            state = self.manager.get_run(run_id)
        except KeyError:
            return [
                row for row, _ in self._recipe_artifacts(run_id, include_missing=include_missing)
            ]
        run_dir = self.manager._run_dir(run_id)
        artifacts = []

        for item in state.get("artifacts", []):
            artifact_id = item.get("id")
            path = _relative_path(item.get("path"))
            if (
                item.get("status") != "completed"
                or not isinstance(artifact_id, str)
                or not _ARTIFACT_ID.fullmatch(artifact_id)
                or path is None
            ):
                continue
            artifact_dir = run_dir / "artifacts"
            stat = _readable_stat(artifact_dir, artifact_dir / f"{artifact_id}.blob")
            if stat is None and not include_missing:
                continue
            media_type = item.get("media_type")
            if not isinstance(media_type, str) or not media_type:
                media_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
            artifacts.append(
                _artifact_row(
                    artifact_id,
                    path,
                    stat.st_size if stat is not None else item.get("size"),
                    media_type,
                    source_step=item.get("source_step") or "未记录",
                    generated_at=_iso_utc_timestamp(
                        item.get("created_at"), stat.st_mtime if stat is not None else None
                    ),
                    missing=stat is None,
                )
            )

        for document in state.get("documents", []):
            if document.get("status") != "succeeded":
                continue
            result_file = _relative_path(document.get("result_file"))
            source_path = _relative_path(document.get("path"))
            if result_file is None or source_path is None:
                continue
            if PurePosixPath(result_file).name != result_file:
                continue
            result_dir = run_dir / "results"
            stat = _readable_stat(result_dir, result_dir / result_file)
            if stat is None and not include_missing:
                continue
            artifact_path = f"results/{source_path}.result.md"
            artifact_id = hashlib.sha256(
                f"document-result:{run_id}:{document.get('id')}:{result_file}".encode()
            ).hexdigest()[:16]
            artifacts.append(
                _artifact_row(
                    artifact_id,
                    artifact_path,
                    stat.st_size if stat is not None else None,
                    "text/markdown",
                    source_step=document.get("source_step") or "未记录",
                    generated_at=_iso_utc_timestamp(
                        None, stat.st_mtime if stat is not None else None
                    ),
                    missing=stat is None,
                )
            )

        return artifacts

    def read_artifact(self, run_id: str, artifact_id: str) -> tuple[bytes, str, str]:
        if not isinstance(artifact_id, str) or not _ARTIFACT_ID.fullmatch(artifact_id):
            raise KeyError("run artifact not found")
        rows = {item["artifact_id"]: item for item in self.list_artifacts(run_id)}
        row = rows.get(artifact_id)
        if row is None:
            raise KeyError("run artifact not found")

        try:
            state = self.manager.get_run(run_id)
        except KeyError:
            for recipe_row, reference in self._recipe_artifacts(run_id):
                if recipe_row["artifact_id"] == artifact_id:
                    content = open_artifact(
                        reference,
                        self.manager.root / "task-recipe-artifacts",
                        authorized_runs=[run_id],
                    )
                    return content, recipe_row["name"], recipe_row["media_type"]
            raise KeyError("run artifact not found") from None
        for item in state.get("artifacts", []):
            if item.get("id") != artifact_id or item.get("status") != "completed":
                continue
            artifact_dir = self.manager._run_dir(run_id) / "artifacts"
            path = _file_within(artifact_dir, artifact_dir / f"{artifact_id}.blob")
            if path is None:
                break
            media_type = item.get("media_type")
            return (
                path.read_bytes(),
                row["name"],
                media_type if isinstance(media_type, str) and media_type else row["media_type"],
            )

        for document in state.get("documents", []):
            result_file = document.get("result_file")
            expected_id = hashlib.sha256(
                f"document-result:{run_id}:{document.get('id')}:{result_file}".encode()
            ).hexdigest()[:16]
            if document.get("status") != "succeeded" or expected_id != artifact_id:
                continue
            result_dir = self.manager._run_dir(run_id) / "results"
            result = _file_within(result_dir, result_dir / result_file)
            if result is None:
                break
            return result.read_bytes(), PurePosixPath(row["path"]).name, "text/markdown"
        raise KeyError("run artifact not found")

    def _recipe_artifacts(
        self, run_id: str, *, include_missing: bool = False
    ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        trace_path = self.manager.root / "task-recipe-traces.sqlite"
        if not trace_path.is_file():
            raise KeyError(run_id)
        events = EventLedger(trace_path).events(run_id)
        if not events:
            raise KeyError(run_id)
        completion = next(
            (event for event in reversed(events) if event.kind == "run.completed"), None
        )
        if completion is None:
            return []
        references = completion.payload.get("artifacts", [])
        store = FileArtifactStore(self.manager.root / "task-recipe-artifacts")
        artifacts = []
        for index, item in enumerate(references):
            if not isinstance(item, dict):
                continue
            reference_data = item.get("reference", item)
            if not isinstance(reference_data, dict):
                continue
            try:
                reference = ArtifactRef.from_dict(reference_data)
            except (TypeError, ValueError):
                continue
            if reference.run_scope != run_id:
                continue
            stat = _readable_stat(store.objects, store._path(reference.digest))
            if stat is None and not include_missing:
                continue
            extension = mimetypes.guess_extension(reference.media_type.split(";", 1)[0])
            filename = "result" if len(references) == 1 else f"result-{index + 1}"
            path = _relative_path(item.get("path")) or filename + (extension or ".bin")
            artifact_id = hashlib.sha256(
                f"recipe-result:{run_id}:{index}:{reference.digest}".encode()
            ).hexdigest()[:16]
            source_step = item.get("source_step") or reference.task_id
            if source_step == "response":
                source_step = "模型生成"
            row = _artifact_row(
                artifact_id,
                path,
                stat.st_size if stat is not None else reference.size,
                reference.media_type,
                source_step=source_step,
                generated_at=_iso_utc_timestamp(
                    completion.timestamp, stat.st_mtime if stat is not None else None
                ),
                missing=stat is None,
            )
            artifacts.append((row, reference_data))
        return artifacts

    def export_run(self, run_id: str, destination: str | Path | None = None) -> bytes | Path:
        artifacts = self.list_artifacts(run_id)
        if not artifacts:
            raise ValueError("本次运行没有可交付的已登记产物")
        try:
            state = self.manager.get_run(run_id)
        except KeyError:
            state = {"run_id": run_id, "status": "completed", "execution": "task-recipe"}

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            used_paths = {artifact["path"] for artifact in artifacts}
            readme_path = "README_成果说明.md"
            suffix = 2
            while readme_path in used_paths:
                readme_path = f"README_成果说明_{suffix}.md"
                suffix += 1
            archive.writestr(readme_path, _packet_readme(state, artifacts))
            artifact_paths = set()
            for artifact in artifacts:
                path = artifact["path"]
                if path in artifact_paths:
                    raise ValueError(f"成果路径重复，无法安全打包：{path}")
                artifact_paths.add(path)
                content, _, _ = self.read_artifact(run_id, artifact["artifact_id"])
                archive.writestr(path, content)

        packet = buffer.getvalue()
        if destination is None:
            return packet
        output = Path(destination).expanduser()
        output.write_bytes(packet)
        return output


def _relative_path(value: object) -> str | None:
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    # ZIP truncates names at NUL; Windows drive paths are not portable relative paths.
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return None
    if PureWindowsPath(value).drive:
        return None
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    parsed = PurePosixPath(value)
    if parsed.is_absolute() or parsed.as_posix() != value:
        return None
    return value


def _file_within(directory: Path, path: Path) -> Path | None:
    try:
        root = directory.resolve()
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return resolved if resolved.is_file() and resolved.is_relative_to(root) else None


def _readable_stat(directory: Path, path: Path) -> stat_result | None:
    try:
        resolved = _file_within(directory, path)
        if resolved is None:
            return None
        with resolved.open("rb") as stream:
            return fstat(stream.fileno())
    except OSError:
        return None


def _iso_utc_timestamp(value: object, fallback: float | None) -> str | None:
    try:
        if isinstance(value, bool):
            raise ValueError("boolean is not a timestamp")
        if isinstance(value, (int, float)):
            timestamp = datetime.fromtimestamp(value, tz=UTC)
        elif isinstance(value, str):
            timestamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=UTC)
            timestamp = timestamp.astimezone(UTC)
        else:
            raise ValueError("unsupported timestamp")
    except (OSError, OverflowError, TypeError, ValueError):
        if fallback is None:
            return None
        timestamp = datetime.fromtimestamp(fallback, tz=UTC)
    return timestamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def _artifact_row(
    artifact_id: str,
    path: str,
    size: int | None,
    media_type: str,
    *,
    source_step: str,
    generated_at: str | None,
    missing: bool = False,
) -> dict[str, Any]:
    suffix = PurePosixPath(path).suffix.lower()
    base_media_type = media_type.split(";", 1)[0].strip().lower()
    if suffix in {".md", ".markdown"} or base_media_type == "text/markdown":
        kind = "markdown"
    elif suffix == ".csv" or base_media_type == "text/csv":
        kind = "csv"
    elif suffix in _IMAGE_SUFFIXES or base_media_type.startswith("image/"):
        kind = "image"
    elif base_media_type.startswith("text/"):
        kind = "text"
    else:
        kind = "other"
    row = {
        "artifact_id": artifact_id,
        "name": PurePosixPath(path).name,
        "path": path,
        "kind": kind,
        "size": size,
        "media_type": media_type,
        "source_step": source_step,
        "generated_at": generated_at,
    }
    if missing:
        row.update(status="missing", missing_reason="文件已移走或无法读取")
    return row


def _packet_readme(state: dict[str, Any], artifacts: list[dict[str, Any]]) -> str:
    documents = state.get("documents", [])
    status_labels = {
        "completed": "已完成",
        "succeeded": "已完成",
        "failed": "失败",
        "queued": "排队中",
        "running": "运行中",
        "awaiting_approval": "等待审批",
        "awaiting_answer": "等待答复",
    }
    counts: dict[str, int] = {}
    for document in documents:
        raw_status = document.get("status", "未知")
        status = status_labels.get(raw_status, raw_status)
        counts[status] = counts.get(status, 0) + 1
    status_summary = "、".join(f"{status} {count} 项" for status, count in sorted(counts.items()))
    run_status = state.get("status", "未知")
    run_status = status_labels.get(run_status, run_status)
    execution = {"local": "本地执行", "agent": "模型代理", "task-recipe": "工作流模板"}.get(
        state.get("execution"), "未知"
    )
    summary = state.get("summary")
    if isinstance(summary, str) and summary.strip():
        run_summary = summary.strip()
    else:
        run_summary = (
            f"运行状态：{run_status}。"
            f"文档状态：{status_summary or '无文档记录'}。"
            f"共登记 {len(artifacts)} 个且当前文件真实存在的成果。"
        )

    lines = [
        "# 本次运行成果包",
        "",
        "## 运行摘要",
        "",
        f"- 运行编号：`{state.get('run_id', '')}`",
        f"- 运行状态：{run_status}",
        f"- 执行方式：{execution}",
        f"- 文档处理情况：{status_summary or '无文档记录'}",
        f"- 摘要：{run_summary}",
    ]
    lines.extend(["", "## 成果文件目录", "", "| 相对路径 | 类型 | 大小 |", "| --- | --- | ---: |"])
    for artifact in artifacts:
        safe_path = artifact["path"].replace("|", "\\|").replace("`", "\\`")
        kind = {
            "text": "文本",
            "markdown": "Markdown 文档",
            "image": "图片",
            "csv": "CSV 表格",
            "other": "其他文件",
        }.get(artifact["kind"], "其他文件")
        lines.append(
            f"| `{safe_path}` | {kind} | {artifact['size']} 字节 |"
        )
    lines.extend(["", "本目录中的文件均来自本次运行已登记且当前可读取的成果。", ""])
    return "\n".join(lines)


__all__ = ["ArtifactViewer"]
