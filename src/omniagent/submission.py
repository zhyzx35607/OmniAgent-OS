"""Submit a fresh model request through the local scheduler and policy gate."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path
from typing import Any

from .artifact_store import ArtifactRef, FileArtifactStore
from .capability_policy import (
    Capability,
    EvaluationContext,
    Policy,
    PolicyRule,
    Principal,
    evaluate,
)
from .distributed_execution import EventLog, Scheduler
from .providers import HTTPProvider
from .router import LLMRouter, MockProvider
from .trace import EventLedger


def submit_request(
    request: str,
    *,
    trace_path: str | Path,
    scheduler_path: str | Path,
    artifacts_path: str | Path,
    settings: dict[str, Any] | None = None,
    app_id: str | None = None,
    policy_path: str | Path | None = None,
    approved: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Run one new request, recording its scheduler task, trace, and output artifact.

    Task-app requests require the capability policy's approval outcome to be accepted
    explicitly before a scheduler task is created. Credentials and endpoint configuration
    come from the environment and are never copied into the task definition or run result.
    """
    if not isinstance(request, str) or not request.strip():
        raise ValueError("request must be non-empty text")
    if not isinstance(approved, bool) or not isinstance(offline, bool):
        raise ValueError("approved and offline must be booleans")
    generation = dict(settings or {})
    run_id = uuid.uuid4().hex
    selected_policy = (
        Policy.load(str(policy_path))
        if policy_path
        else Policy(
            (
                PolicyRule(
                    "task-app-run-approval" if app_id else "local-run-allow",
                    "require_approval" if app_id else "allow",
                    actions=("task-app.run" if app_id else "task.run",),
                ),
            )
        )
    )
    resource = app_id or "local"
    capability = Capability("llm.generate", resource=resource, operations=("run",))
    decision = evaluate(
        selected_policy,
        principal=Principal("local-user", capabilities=(capability,)),
        context=EvaluationContext(
            action="task-app.run" if app_id else "task.run",
            resource=resource,
            run_id=run_id,
            requested_capabilities=(capability,),
        ),
    )
    decision_data = decision.to_dict()
    if decision.outcome == "deny":
        raise PermissionError(decision.reason)
    if decision.outcome == "require_approval" and not approved:
        return {
            "run_id": run_id,
            "status": "approval_required",
            "request": request,
            "output": None,
            "artifacts": [],
            "decision": decision_data,
        }

    provider, provider_name, model = _provider(generation, offline=offline)
    options = {
        key: generation[key]
        for key in ("temperature", "top_p", "max_tokens", "seed", "response_format")
        if key in generation
    }
    scheduler = Scheduler(EventLog(scheduler_path), lease_seconds=180)
    scheduler.submit(
        run_id,
        {"request": request, "task_app_id": app_id, "provider": provider_name, "model": model},
    )
    lease = scheduler.poll("omniagent-local-worker")
    if lease is None or lease.task_id != run_id:
        raise RuntimeError("scheduler did not lease the submitted request")

    ledger = EventLedger(trace_path)
    artifacts = FileArtifactStore(artifacts_path)
    ledger.append(
        run_id,
        "run.submitted",
        time.time(),
        {"request": request, "task_app_id": app_id, "decision": decision_data},
    )
    try:
        output = LLMRouter({provider_name: provider}).generate(request, **options)
        reference = artifacts.publish(
            [output.encode("utf-8")],
            media_type="text/plain; charset=utf-8",
            producer_run=run_id,
            run_scope=run_id,
            task_id="response",
            provenance={"task_app_id": app_id, "source": "model-response"},
        )
        artifact_data = reference.to_dict()
        completed_at = time.time()
        ledger.append(
            run_id,
            "llm.completed",
            completed_at,
            {
                "prompt": request,
                "output": output,
                "provider": provider_name,
                "model": model,
                "execution_settings": _portable_settings(generation, provider_name, model),
            },
        )
        ledger.append(
            run_id,
            "run.completed",
            completed_at,
            {"status": "completed", "task_app_id": app_id, "artifacts": [artifact_data]},
        )
        if not scheduler.complete(
            run_id,
            lease.worker_id,
            lease.fence,
            {"status": "completed", "artifacts": [artifact_data]},
        ):
            raise RuntimeError("scheduler rejected completion for the active lease")
    except Exception as error:
        ledger.append(
            run_id,
            "run.failed",
            time.time(),
            {"status": "failed", "error_type": type(error).__name__},
        )
        scheduler.complete(
            run_id,
            lease.worker_id,
            lease.fence,
            {"status": "failed", "error_type": type(error).__name__},
        )
        raise
    return {
        "run_id": run_id,
        "status": "completed",
        "request": request,
        "output": output,
        "artifacts": [artifact_data],
        "decision": decision_data,
        "provider": provider_name,
        "model": model,
        "execution_settings": _portable_settings(generation, provider_name, model),
    }


def _provider(settings: dict[str, Any], *, offline: bool) -> tuple[Any, str, str]:
    name = "mock" if offline else str(
        settings.get("provider") or os.environ.get("OMNIAGENT_PROVIDER") or "openai-chat"
    )
    model = str(
        settings.get("model")
        or os.environ.get("OMNIAGENT_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or "gpt-4o-mini"
    )
    if name in {"mock", "offline"}:
        return MockProvider(), "mock", model
    credentials = {
        "openai-chat": ("OPENAI_API_KEY", "OPENAI_BASE_URL", "https://api.openai.com/v1"),
        "openai-responses": (
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "https://api.openai.com/v1",
        ),
        "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1"),
        "gemini": (
            "GEMINI_API_KEY",
            "GEMINI_BASE_URL",
            "https://generativelanguage.googleapis.com/v1beta",
        ),
    }
    if name not in credentials:
        raise ValueError(f"unsupported provider: {name}")
    key_name, base_name, default_base = credentials[name]
    api_key = os.environ.get(key_name)
    if not api_key:
        raise RuntimeError(f"{key_name} is required for provider {name}")
    base = os.environ.get(base_name, default_base).rstrip("/")
    suffix = {
        "openai-chat": "/chat/completions",
        "openai-responses": "/responses",
        "anthropic": "/messages",
        "gemini": f"/models/{model}:generateContent",
    }[name]
    if not base.endswith(suffix):
        base += suffix
    return HTTPProvider(base, api_key, name, model), name, model


def _portable_settings(settings: dict[str, Any], provider: str, model: str) -> dict[str, Any]:
    allowed = {"temperature", "top_p", "max_tokens", "seed", "response_format"}
    portable = {key: settings[key] for key in allowed if key in settings}
    portable.update({"provider": provider, "model": model})
    return portable


def open_artifact(
    reference: dict[str, Any],
    artifacts_path: str | Path,
    *,
    authorized_runs: list[str] | None = None,
) -> bytes:
    """Resolve and verify an output artifact using the existing artifact store."""
    return b"".join(
        FileArtifactStore(artifacts_path).open(
            ArtifactRef.from_dict(reference), authorized_runs=authorized_runs
        )
    )


__all__ = ["open_artifact", "submit_request"]
