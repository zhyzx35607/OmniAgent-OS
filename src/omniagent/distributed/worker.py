"""Subprocess worker for JSON-serializable graph tasks."""

from __future__ import annotations

import os
import platform
import time
from pathlib import Path
from typing import Any

from ..deadline_runtime import DeadlineContext, DeadlineExceeded
from .protocol import Message, bounded_remaining_timeout_seconds, message


def _cached_execute(spec: dict[str, Any], task_id: str, worker_id: str) -> Any:
    """Use an explicitly configured shared cache for deterministic built-in operations."""
    root = os.environ.get("OMNIAGENT_ARTIFACT_CACHE")
    if not root or spec.get("operation") != "add":
        return execute(spec)
    from ..artifact_cache import ArtifactCache, Cacheability, CachedToolRunner, artifact_key

    key = artifact_key(
        spec,
        tool={"name": spec["operation"], "version": 1},
        environment={"python": platform.python_version(), "platform": platform.platform()},
        policy={"worker": "deterministic-builtins-v1"},
    )
    runner = CachedToolRunner(ArtifactCache(Path(root)), event_sink=lambda event: None)
    import asyncio

    return asyncio.run(runner.run(
        lambda _: execute(spec), spec, key=key, cacheability=Cacheability(),
        run_id=task_id, invocation_id=task_id, tool_provenance={"worker_id": worker_id},
    ))


def execute(spec: dict[str, Any]) -> Any:
    """Execute the built-in deterministic task operations used by graph nodes."""
    operation = spec.get("operation")
    if operation == "sleep_add":
        time.sleep(float(spec.get("delay", 0)))
        return int(spec.get("value", 0)) + int(spec.get("add", 0))
    if operation == "add":
        return int(spec.get("value", 0)) + int(spec.get("add", 0))
    raise ValueError(f"unsupported task operation: {operation}")


def worker_main() -> None:
    assignment = Message.decode(input())
    if assignment.kind != "assignment":
        raise ValueError("worker expected assignment message")
    worker_id = assignment.worker_id or "worker"
    remaining = assignment.payload.get("remaining_timeout_seconds")
    deadline = None
    if remaining is not None:
        try:
            deadline = DeadlineContext.after(bounded_remaining_timeout_seconds(remaining))
            deadline.ensure_live()
        except DeadlineExceeded:
            print(
                message(
                    "result",
                    assignment.task_id,
                    assignment.idempotency_key,
                    worker_id,
                    error="deadline expired before dispatch",
                    error_class="deadline_exceeded",
                ).encode(),
                flush=True,
            )
            return
    result = _cached_execute(assignment.payload["spec"], assignment.task_id, worker_id)
    if deadline is not None:
        try:
            deadline.ensure_live()
        except DeadlineExceeded:
            print(
                message(
                    "result",
                    assignment.task_id,
                    assignment.idempotency_key,
                    worker_id,
                    error="deadline exceeded before response",
                    error_class="deadline_exceeded",
                ).encode(),
                flush=True,
            )
            return
    print(
        message(
            "result",
            assignment.task_id,
            assignment.idempotency_key,
            worker_id,
            result=result,
            trace_context=assignment.payload.get("trace_context"),
            fence=assignment.payload.get("fence"),
        ).encode(),
        flush=True,
    )


if __name__ == "__main__":
    worker_main()
