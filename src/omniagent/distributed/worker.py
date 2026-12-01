"""Subprocess worker for JSON-serializable graph tasks."""

from __future__ import annotations

import time
from typing import Any

from ..deadline_runtime import DeadlineContext, DeadlineExceeded
from .protocol import Message, bounded_remaining_timeout_seconds, message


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
    result = execute(assignment.payload["spec"])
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
