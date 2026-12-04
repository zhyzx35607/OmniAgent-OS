"""Attachment validation and text previews for file task runs."""

from __future__ import annotations

import base64
import binascii
import hashlib
import mimetypes
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

MAX_ATTACHMENTS = 50
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
PREVIEW_CHARACTERS = 4_000


@dataclass(frozen=True)
class FileAttachment:
    attachment_id: str
    path: str
    media_type: str
    content: bytes

    @property
    def size(self) -> int:
        return len(self.content)

    @property
    def preview(self) -> str | None:
        text = self.text_content()
        if text is None:
            return None
        if len(text) > PREVIEW_CHARACTERS:
            return text[:PREVIEW_CHARACTERS] + "\n…"
        return text

    def text_content(self) -> str | None:
        if not _is_text(self.path, self.media_type):
            return None
        try:
            text = self.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None
        return None if "\x00" in text else text

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.attachment_id,
            "path": self.path,
            "media_type": self.media_type,
            "size": self.size,
            "preview": self.preview,
        }


def normalize_attachment_path(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("attachment path must be a non-empty relative path")
    parsed = PurePosixPath(value.replace("\\", "/"))
    if not parsed.parts or parsed.is_absolute() or any(
        part in {"", ".", ".."} for part in parsed.parts
    ):
        raise ValueError(f"attachment path must stay inside the selected files: {value!r}")
    return parsed.as_posix()


def normalize_attachments(values: list[dict[str, Any]]) -> list[FileAttachment]:
    if not isinstance(values, list) or not values:
        raise ValueError("at least one attachment is required")
    if len(values) > MAX_ATTACHMENTS:
        raise ValueError(f"a task can have at most {MAX_ATTACHMENTS} attachments")

    attachments = []
    seen_paths = set()
    total_bytes = 0
    for index, value in enumerate(values):
        if not isinstance(value, dict):
            raise ValueError(f"attachments[{index}] must be an object")
        path = normalize_attachment_path(value.get("path"))
        if path in seen_paths:
            raise ValueError(f"duplicate attachment path: {path}")
        encoded = value.get("content_base64")
        if not isinstance(encoded, str):
            raise ValueError(f"attachments[{index}].content_base64 must be base64 text")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError(f"attachments[{index}].content_base64 is invalid") from error
        total_bytes += len(content)
        if total_bytes > MAX_ATTACHMENT_BYTES:
            raise ValueError("attachments exceed the 25 MiB total size limit")
        supplied_media_type = value.get("media_type")
        if supplied_media_type is not None and (
            not isinstance(supplied_media_type, str)
            or not supplied_media_type.strip()
            or not re.fullmatch(
                r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+",
                supplied_media_type.split(";", 1)[0].strip(),
            )
        ):
            raise ValueError(f"attachments[{index}].media_type is invalid")
        media_type = (
            supplied_media_type.split(";", 1)[0].strip().lower()
            if supplied_media_type
            else mimetypes.guess_type(path)[0] or "application/octet-stream"
        )
        digest = hashlib.sha256(path.encode("utf-8") + b"\0" + content).hexdigest()[:16]
        attachments.append(FileAttachment(digest, path, media_type, content))
        seen_paths.add(path)
    return attachments


def _is_text(path: str, media_type: str) -> bool:
    return media_type.startswith("text/") or media_type in {
        "application/json",
        "application/xml",
        "application/csv",
        "application/javascript",
    } or PurePosixPath(path).suffix.lower() in {
        ".csv",
        ".json",
        ".md",
        ".markdown",
        ".rst",
        ".tsv",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
