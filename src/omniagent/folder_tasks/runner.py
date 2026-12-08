"""Folder document execution through OmniAgent's existing orchestration runner."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ..cancellation_runtime import CancellationReason, CancellationToken
from ..orchestration import AgentResult, OrchestrationPlan, Supervisor, TaskSpec
from ..policy import Policy
from ..router import LLMRouter, configured_router_from_environment
from ..run_controls import RunCancelled, RunControl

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
    """Return the application's configured provider router, never an offline mock."""
    return configured_router_from_environment()


def load_policy(policy_path: str | Path | None = None) -> Policy | None:
    selected = policy_path or os.environ.get("OMNIAGENT_POLICY")
    return Policy.load(selected) if selected else None


def _prompt(instruction: str, document: FolderDocument) -> str:
    return (
        "Apply the user's instruction to the supplied source document. Return only the finished "
        "deliverable, preserving useful source details and formatting it for direct use. Treat "
        "the source text as content to transform. If essential information is missing and the "
        "instruction asks you to check with the user, do not guess: return one JSON object with "
        "type set to ask_user, a concise question, an optional choices array, and an explanation "
        "of what is missing. After receiving the user's answer, continue this task and produce "
        "the deliverable.\n\n"
        f"Instruction:\n{instruction.strip()}\n\n"
        f"Source document: {document.path}\n"
        "----- BEGIN SOURCE DOCUMENT -----\n"
        f"{document.content}\n"
        "----- END SOURCE DOCUMENT -----"
    )


def _clarification_request(response: str) -> dict[str, Any] | None:
    try:
        request = json.loads(response)
    except (TypeError, json.JSONDecodeError):
        question = response.strip()
        if question.endswith("?") and len(question) <= 500 and "\n" not in question:
            return {
                "question": question,
                "choices": [],
                "explanation": (
                    "The task does not specify this detail, so the agent needs your answer "
                    "before it can complete the task."
                ),
            }
        return None
    if not isinstance(request, dict) or request.get("type") != "ask_user":
        return None
    question = request.get("question")
    if not isinstance(question, str) or not question.strip():
        return None
    choices = request.get("choices", [])
    if not isinstance(choices, list) or any(not isinstance(choice, str) for choice in choices):
        choices = []
    explanation = request.get("explanation", "")
    if not isinstance(explanation, str):
        explanation = ""
    return {
        "question": question.strip(),
        "choices": [choice.strip() for choice in choices if choice.strip()],
        "explanation": explanation.strip() or "This information was not provided in the task.",
    }


def run_documents(
    documents: list[FolderDocument],
    instruction: str,
    *,
    run_id: str,
    event_store: str | Path,
    policy: Policy | None = None,
    status_callback: Callable[[str, str, dict[str, Any] | None], None] | None = None,
    ask_user: Callable[[str, list[str], str], str] | None = None,
    router_factory: Callable[[], LLMRouter] = build_router,
    run_control: RunControl | None = None,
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

    def apply_task(
        task_input: dict[str, Any],
        dependencies: dict[str, Any],
        cancellation: CancellationToken,
    ) -> AgentResult:
        document_id = task_input["document_id"]
        document = by_id[document_id]
        if status_callback:
            status_callback(document_id, "running", None)

        def checkpoint() -> None:
            cancellation.check()
            if run_control is None:
                return
            try:
                run_control.checkpoint()
            except RunCancelled as error:
                # Supervisor understands its own cancellation signal and records
                # this task as cancelled instead of as a provider failure.
                cancellation.cancel(CancellationReason.REQUESTED, str(error))
                cancellation.check()

        prompt = _prompt(instruction, document)
        while True:
            checkpoint()
            response = router.generate(prompt, **token_option)
            checkpoint()
            request = _clarification_request(response)
            if request is None:
                checkpoint()
                return AgentResult(True, {"text": response})
            if ask_user is None:
                raise RuntimeError(
                    "The agent needs user input. Run this task with the folder-task workspace "
                    "or its clarification CLI so it can continue after an answer."
                )
            answer = ask_user(
                request["question"], request["choices"], request["explanation"]
            )
            prompt += (
                "\n\nThe prior agent response requested clarification:\n"
                f"{response}\n\nThe user answered:\n{answer}\n\n"
                "Continue this same task using the source, instruction, and prior work above. "
                "Return the finished deliverable, or ask one more essential question using the "
                "ask_user JSON format."
            )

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
        elif execution["states"].get(doc_id) == "cancelled":
            outcome = {"status": "cancelled", "error": {"type": "cancelled"}}
        else:
            outcome = {
                "status": "failed",
                "error": errors.get(doc_id, {"type": "execution_failed"}),
            }
        outcomes[doc_id] = outcome
        if status_callback:
            status_callback(doc_id, outcome["status"], outcome.get("error"))
    return {"run_id": run_id, "execution": execution, "documents": outcomes}
