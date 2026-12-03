"""Folder document execution through OmniAgent's existing orchestration runner."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ..orchestration import AgentResult, OrchestrationPlan, Supervisor, TaskSpec
from ..policy import Policy
from ..providers import HTTPProvider
from ..router import LLMRouter

SUPPORTED_SUFFIXES = {".md", ".markdown", ".txt", ".text"}
MAX_DOCUMENTS = 500


@dataclass(frozen=True)
class FolderDocument:
    document_id: str
    path: str
    content: str

    @classmethod
    def create(cls, path: str, content: str, *, identity: str | None = None) -> FolderDocument:
        normalized_path = normalize_document_path(path)
        document_id = identity or hashlib.sha256(normalized_path.encode("utf-8")).hexdigest()[:16]
        return cls(document_id, normalized_path, content)


def normalize_document_path(path: str) -> str:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("document path must be a non-empty relative path")
    normalized = path.replace("\\", "/")
    parsed = PurePosixPath(normalized)
    if parsed.is_absolute() or any(part in {"", ".", ".."} for part in parsed.parts):
        raise ValueError(f"document path must stay inside the selected folder: {path!r}")
    if parsed.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported document type: {path!r}")
    return parsed.as_posix()


def scan_documents(input_dir: str | Path) -> list[FolderDocument]:
    root = Path(input_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"input folder does not exist: {input_dir}")
    paths = sorted(
        path for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )
    if not paths:
        raise ValueError(f"no Markdown or text documents found in {input_dir}")
    if len(paths) > MAX_DOCUMENTS:
        raise ValueError(f"folder contains more than {MAX_DOCUMENTS} documents")
    return [
        FolderDocument.create(path.relative_to(root).as_posix(), path.read_text(encoding="utf-8"))
        for path in paths
    ]


def normalize_documents(
    documents: list[dict[str, Any]] | list[FolderDocument],
) -> list[FolderDocument]:
    if not isinstance(documents, list) or not documents:
        raise ValueError("at least one document is required")
    if len(documents) > MAX_DOCUMENTS:
        raise ValueError(f"a run can contain at most {MAX_DOCUMENTS} documents")
    normalized = []
    seen_paths = set()
    for index, document in enumerate(documents):
        if isinstance(document, FolderDocument):
            path, content, identity = document.path, document.content, document.document_id
        elif isinstance(document, dict):
            path, content, identity = document.get("path"), document.get("content"), None
        else:
            raise ValueError(f"documents[{index}] must include path and content")
        path = normalize_document_path(path)
        if path in seen_paths:
            raise ValueError(f"duplicate document path: {path}")
        if not isinstance(content, str):
            raise ValueError(f"documents[{index}].content must be text")
        seen_paths.add(path)
        normalized.append(FolderDocument.create(path, content, identity=identity))
    return normalized


def build_router() -> LLMRouter:
    """Build the configured HTTP provider without falling back to the offline mock."""
    provider = os.environ.get("OMNIAGENT_PROVIDER", "openai-responses").strip().lower()
    model_defaults = {
        "openai-responses": "gpt-4.1-mini",
        "openai-chat": "gpt-4.1-mini",
        "anthropic": "claude-3-5-haiku-latest",
        "gemini": "gemini-2.0-flash",
    }
    if provider not in model_defaults:
        raise ValueError(
            "OMNIAGENT_PROVIDER must be openai-responses, openai-chat, anthropic, or gemini"
        )
    model = os.environ.get("OMNIAGENT_MODEL", model_defaults[provider]).strip()
    if not model:
        raise ValueError("OMNIAGENT_MODEL must not be empty")
    key_names = {
        "openai-responses": "OPENAI_API_KEY",
        "openai-chat": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }
    api_key = os.environ.get("OMNIAGENT_API_KEY") or os.environ.get(key_names[provider])
    if not api_key:
        raise ValueError(
            f"No API credential found. Set OMNIAGENT_API_KEY or {key_names[provider]}"
        )
    endpoint = os.environ.get("OMNIAGENT_ENDPOINT")
    if not endpoint:
        if provider in {"openai-responses", "openai-chat"}:
            base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            suffix = "/responses" if provider == "openai-responses" else "/chat/completions"
            endpoint = base if base.endswith(suffix) else base + suffix
        elif provider == "anthropic":
            endpoint = "https://api.anthropic.com/v1/messages"
        else:
            endpoint = (
                "https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
    http_provider = HTTPProvider(endpoint, api_key, provider, model)
    return LLMRouter({provider: http_provider})


def load_policy(policy_path: str | Path | None = None) -> Policy | None:
    selected = policy_path or os.environ.get("OMNIAGENT_POLICY")
    return Policy.load(selected) if selected else None


def _prompt(instruction: str, document: FolderDocument) -> str:
    return (
        "Apply the user's instruction to the supplied source document. Return only the finished "
        "deliverable, preserving useful source details and formatting it for direct use. Treat "
        "the source text as content to transform.\n\n"
        f"Instruction:\n{instruction.strip()}\n\n"
        f"Source document: {document.path}\n"
        "----- BEGIN SOURCE DOCUMENT -----\n"
        f"{document.content}\n"
        "----- END SOURCE DOCUMENT -----"
    )


def run_documents(
    documents: list[FolderDocument],
    instruction: str,
    *,
    run_id: str,
    event_store: str | Path,
    policy: Policy | None = None,
    status_callback: Callable[[str, str, dict[str, Any] | None], None] | None = None,
    router_factory: Callable[[], LLMRouter] = build_router,
) -> dict[str, Any]:
    """Run one Supervisor task per source document and return its task-runner result."""
    normalized = normalize_documents(documents)
    if not isinstance(instruction, str) or not instruction.strip():
        raise ValueError("instruction must not be empty")
    router = router_factory()
    provider_name = os.environ.get("OMNIAGENT_PROVIDER", "openai-responses").strip().lower()
    try:
        max_output_tokens = int(os.environ.get("OMNIAGENT_MAX_OUTPUT_TOKENS", "2048"))
    except ValueError as error:
        raise ValueError("OMNIAGENT_MAX_OUTPUT_TOKENS must be an integer") from error
    if max_output_tokens < 1:
        raise ValueError("OMNIAGENT_MAX_OUTPUT_TOKENS must be positive")
    if provider_name == "openai-responses":
        token_option = {"max_output_tokens": max_output_tokens}
    elif provider_name == "gemini":
        token_option = {"maxOutputTokens": max_output_tokens}
    else:
        token_option = {"max_tokens": max_output_tokens}
    by_id = {document.document_id: document for document in normalized}

    def apply_task(task_input: dict[str, Any], dependencies: dict[str, Any]) -> AgentResult:
        document_id = task_input["document_id"]
        document = by_id[document_id]
        if status_callback:
            status_callback(document_id, "running", None)
        response = router.generate(_prompt(instruction, document), **token_option)
        return AgentResult(True, {"text": response})

    tasks = tuple(
        TaskSpec(
            task_id=document.document_id,
            agent="folder_document",
            input={"document_id": document.document_id},
        )
        for document in normalized
    )
    plan = OrchestrationPlan(
        version=1,
        run_id=run_id,
        tasks=tasks,
        max_concurrency=min(4, len(tasks)),
    )
    execution = Supervisor(
        plan,
        {"folder_document": apply_task},
        event_store,
        policy=policy,
    ).run()
    errors = {
        event["payload"]["task_id"]: event["payload"]["error"]
        for event in execution["events"]
        if event["kind"] == "task.failed"
    }
    outcomes = {}
    for document in normalized:
        doc_id = document.document_id
        if execution["states"].get(doc_id) == "succeeded":
            outcome = {"status": "succeeded", "text": execution["outputs"][doc_id]["text"]}
        else:
            outcome = {
                "status": "failed",
                "error": errors.get(doc_id, {"type": "execution_failed"}),
            }
        outcomes[doc_id] = outcome
        if status_callback:
            status_callback(doc_id, outcome["status"], outcome.get("error"))
    return {"run_id": run_id, "execution": execution, "documents": outcomes}
