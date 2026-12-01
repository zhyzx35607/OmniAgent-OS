"""Deterministic JSONL replay for worker lease events."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EVENT_VERSION = 1


def replay_jsonl(path: str | Path) -> dict[str, Any]:
    """Replay versioned worker events and summarize leases, outcomes, and rejected commits."""
    tasks: dict[str, dict[str, Any]] = {}
    history: list[dict[str, Any]] = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid JSON on line {line_number}") from error
        if not isinstance(event, dict) or event.get("version") != EVENT_VERSION:
            raise ValueError(f"unsupported or missing event version on line {line_number}")
        if set(event) != {"version", "kind", "task_id", "worker_id", "timestamp", "payload"}:
            raise ValueError(f"invalid event fields on line {line_number}")
        task_id, kind, worker_id, payload = (
            event["task_id"], event["kind"], event["worker_id"], event["payload"]
        )
        if not isinstance(task_id, str) or not task_id or not isinstance(payload, dict):
            raise ValueError(f"invalid event values on line {line_number}")
        state = tasks.setdefault(task_id, {"status": "pending", "attempt": 0, "fence": 0})
        if kind == "task.submitted":
            if state["status"] != "pending" or "idempotency_key" in state:
                raise ValueError(f"duplicate task submission on line {line_number}")
            state["idempotency_key"] = payload["idempotency_key"]
        elif kind == "lease.claimed":
            fence = payload.get("fence")
            attempt = payload.get("attempt")
            expiry = payload.get("expires_at")
            if (state["status"] not in {"pending", "expired"} or not isinstance(fence, int)
                    or fence <= state["fence"] or attempt != state["attempt"] + 1
                    or not isinstance(expiry, (int, float))):
                raise ValueError(f"invalid lease claim on line {line_number}")
            state.update(status="leased", worker_id=worker_id, fence=fence,
                         attempt=attempt, expires_at=expiry)
        elif kind == "lease.renewed":
            if (state["status"] != "leased" or worker_id != state.get("worker_id")
                    or payload.get("fence") != state["fence"]
                    or payload.get("expires_at", 0) <= state["expires_at"]):
                raise ValueError(f"invalid lease renewal on line {line_number}")
            state["expires_at"] = payload["expires_at"]
        elif kind == "lease.expired":
            if (state["status"] != "leased" or payload.get("fence") != state["fence"]
                    or event["timestamp"] < state["expires_at"]):
                raise ValueError(f"invalid lease expiry on line {line_number}")
            state.update(status="expired", worker_id=None)
        elif kind == "result.submitted":
            same_claim = (state["status"] == "leased" and worker_id == state.get("worker_id")
                          and payload.get("fence") == state["fence"]
                          and event["timestamp"] < state["expires_at"])
            if same_claim:
                result = payload.get("result")
                state.update(status="completed", result=result, committed_worker_id=worker_id)
                history.append({"kind": "commit.accepted", "task_id": task_id,
                                "worker_id": worker_id})
            elif state["status"] == "completed" and state.get("result") == payload.get("result"):
                history.append({"kind": "commit.duplicate", "task_id": task_id,
                                "worker_id": worker_id})
            elif state["status"] == "completed":
                state["stale_commit_rejections"] = state.get("stale_commit_rejections", 0) + 1
                history.append({"kind": "commit.rejected", "task_id": task_id,
                                "worker_id": worker_id, "reason": "conflicting_commit"})
            else:
                state["stale_commit_rejections"] = state.get("stale_commit_rejections", 0) + 1
                history.append({"kind": "commit.rejected", "task_id": task_id,
                                "worker_id": worker_id, "reason": "stale_fence_or_lease"})
        else:
            raise ValueError(f"unsupported worker event {kind!r} on line {line_number}")
        history.append({"kind": kind, "task_id": task_id, "worker_id": worker_id,
                        "timestamp": event["timestamp"], "payload": payload})
    return {"version": EVENT_VERSION, "lease_history": history, "tasks": tasks,
            "stale_commit_rejections": sum(
                task.get("stale_commit_rejections", 0) for task in tasks.values()
            )}
