"""Deterministic local file inventory generation."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import stat
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .local_csv import GeneratedFile

_CATEGORY_EXTENSIONS = {
    "文档": {
        ".doc", ".docx", ".md", ".markdown", ".odt", ".pdf", ".rst", ".rtf",
        ".txt",
    },
    "电子表格": {".csv", ".ods", ".tsv", ".xls", ".xlsx"},
    "演示文稿": {".odp", ".ppt", ".pptx"},
    "图片": {
        ".avif", ".bmp", ".gif", ".heic", ".ico", ".jpeg", ".jpg", ".png",
        ".svg", ".tif", ".tiff", ".webp",
    },
    "音频": {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".wav", ".wma"},
    "视频": {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm"},
    "压缩包": {".7z", ".bz2", ".gz", ".rar", ".tar", ".tgz", ".xz", ".zip", ".zst"},
    "代码": {
        ".c", ".cc", ".cpp", ".cs", ".css", ".go", ".h", ".hpp", ".html", ".java",
        ".js", ".jsx", ".kt", ".php", ".py", ".rb", ".rs", ".scss", ".sh", ".sql",
        ".svelte", ".ts", ".tsx", ".vue",
    },
    "数据文件": {
        ".avro", ".db", ".json", ".ndjson", ".orc", ".parquet", ".sqlite", ".xml",
        ".yaml", ".yml",
    },
}


def _category_for(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    for category, extensions in _CATEGORY_EXTENSIONS.items():
        if suffix in extensions:
            return category
    return "其他"


def scan_directory(input_dir: str | Path) -> list[dict[str, Any]]:
    """Collect metadata for regular files without following symbolic links."""
    root = Path(input_dir).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"input path is not a directory: {input_dir}")

    entries = []

    def raise_walk_error(error: OSError) -> None:
        raise error

    for current, directories, filenames in os.walk(root, topdown=True, onerror=raise_walk_error):
        current_path = Path(current)
        directories[:] = sorted(
            name for name in directories
            if not (current_path / name).is_symlink()
        )
        for filename in sorted(filenames):
            path = current_path / filename
            metadata = path.lstat()
            if not stat.S_ISREG(metadata.st_mode):
                continue
            modified_at = datetime.fromtimestamp(
                metadata.st_mtime, tz=timezone.utc
            ).isoformat(timespec="seconds").replace("+00:00", "Z")
            entries.append({
                "path": path.relative_to(root).as_posix(),
                "size": metadata.st_size,
                "modified_at": modified_at,
            })
    return sorted(entries, key=lambda item: item["path"])


def normalize_inventory_entries(values: Any) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        raise ValueError("inventory entries must be a list")
    entries = []
    seen_paths = set()
    for index, value in enumerate(values):
        if not isinstance(value, dict):
            raise ValueError(f"inventory entries[{index}] must be an object")
        path = value.get("path")
        if not isinstance(path, str) or not path.strip() or "\x00" in path:
            raise ValueError(f"inventory entries[{index}].path must be a relative path")
        parsed = PurePosixPath(path)
        if (
            parsed.is_absolute()
            or PureWindowsPath(path).drive
            or not parsed.parts
            or any(part in {"", ".", ".."} for part in parsed.parts)
        ):
            raise ValueError(f"inventory entry path must be relative: {path!r}")
        normalized_path = parsed.as_posix()
        if normalized_path in seen_paths:
            raise ValueError(f"duplicate inventory path: {normalized_path}")
        size = value.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError(f"inventory entries[{index}].size must be a non-negative integer")
        modified_at = value.get("modified_at")
        if not isinstance(modified_at, str):
            raise ValueError(f"inventory entries[{index}].modified_at must be a timestamp")
        try:
            parsed_timestamp = datetime.fromisoformat(modified_at.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError(
                f"inventory entries[{index}].modified_at must be an ISO timestamp"
            ) from error
        if parsed_timestamp.tzinfo is None or not math.isfinite(parsed_timestamp.timestamp()):
            raise ValueError(f"inventory entries[{index}].modified_at must include a timezone")
        entries.append({
            "path": normalized_path,
            "size": size,
            "modified_at": modified_at,
        })
        seen_paths.add(normalized_path)
    return sorted(entries, key=lambda item: item["path"])


def inventory_artifacts(values: Any) -> list[GeneratedFile]:
    entries = normalize_inventory_entries(values)
    categorized = [
        {
            **entry,
            "category": _category_for(entry["path"]),
            "extension": PurePosixPath(entry["path"]).suffix.lower(),
        }
        for entry in entries
    ]

    csv_output = io.StringIO(newline="")
    writer = csv.DictWriter(
        csv_output,
        fieldnames=("path", "category", "extension", "size_bytes", "modified_at"),
        lineterminator="\n",
    )
    writer.writeheader()
    for item in categorized:
        writer.writerow({
            "path": item["path"],
            "category": item["category"],
            "extension": item["extension"],
            "size_bytes": item["size"],
            "modified_at": item["modified_at"],
        })

    category_counts: dict[str, int] = defaultdict(int)
    category_sizes: dict[str, int] = defaultdict(int)
    total_size = 0
    for item in categorized:
        category_counts[item["category"]] += 1
        category_sizes[item["category"]] += item["size"]
        total_size += item["size"]

    report_lines = [
        "# 本地文件清单",
        "",
        f"- 文件数：{len(categorized):,}",
        f"- 总大小：{_format_bytes(total_size)}",
        "",
        "## 分类汇总",
        "",
        "| 分类 | 文件数 | 总大小 |",
        "| --- | ---: | ---: |",
    ]
    category_order = [*_CATEGORY_EXTENSIONS, "其他"]
    reported_categories = [
        category for category in category_order if category_counts[category]
    ]
    if reported_categories:
        report_lines.extend(
            f"| {category} | {category_counts[category]:,} | "
            f"{_format_bytes(category_sizes[category])} |"
            for category in reported_categories
        )
    else:
        report_lines.append("| 无 | 0 | 0 B |")

    report_lines.extend([
        "",
        "## 文件明细",
        "",
        "| 相对路径 | 分类 | 扩展名 | 大小 | 修改时间（UTC） |",
        "| --- | --- | --- | ---: | --- |",
    ])
    if categorized:
        report_lines.extend(
            "| " + " | ".join((
                _markdown_cell(item["path"]),
                item["category"],
                item["extension"] or "—",
                _format_bytes(item["size"]),
                item["modified_at"],
            )) + " |"
            for item in categorized
        )
    else:
        report_lines.append("| 无 | — | — | 0 B | — |")
    report_lines.append("")

    return [
        GeneratedFile("inventory.md", "text/markdown", "\n".join(report_lines).encode("utf-8")),
        GeneratedFile("inventory.csv", "text/csv", csv_output.getvalue().encode("utf-8")),
    ]


def _format_bytes(size: int) -> str:
    return f"{size:,} B"


def _markdown_cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")

