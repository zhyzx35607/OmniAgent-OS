"""Subprocess worker for JSON-serializable graph tasks."""

from __future__ import annotations

import time
from typing import Any

from .protocol import Message, message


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
    result = execute(assignment.payload["spec"])
    print(
        message(
            "result", assignment.task_id, assignment.idempotency_key, worker_id, result=result,
            trace_context=assignment.payload.get("trace_context"),
        ).encode(),
        flush=True,
    )


if __name__ == "__main__":
    worker_main()
