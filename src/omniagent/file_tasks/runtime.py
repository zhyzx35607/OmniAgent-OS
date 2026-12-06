"""Input adaptation for the existing task execution runner."""

from __future__ import annotations

import hashlib

from ..folder_tasks.runner import FolderDocument
from .attachments import FileAttachment


def attachment_document(
    attachments: list[FileAttachment], *, identity: str | None = None
) -> FolderDocument:
    sections = []
    for attachment in attachments:
        content = attachment.text_content()
        if content is None:
            raise ValueError(f"{attachment.path} is not a UTF-8 text file the agent can read")
        sections.append(
            f"Task workspace attachment path: inputs/{attachment.path}\n"
            f"----- BEGIN ATTACHED FILE: {attachment.path} -----\n"
            f"{content}\n"
            f"----- END ATTACHED FILE: {attachment.path} -----"
        )
    content = "\n\n".join(sections)
    document_id = identity or hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return FolderDocument.create("attached-files.md", content, identity=document_id)
