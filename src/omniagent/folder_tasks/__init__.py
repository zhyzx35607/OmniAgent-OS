"""Apply one configured agent task to each Markdown or text document in a folder."""

from .runner import FolderDocument, run_documents, scan_documents

__all__ = ["FolderDocument", "run_documents", "scan_documents"]
