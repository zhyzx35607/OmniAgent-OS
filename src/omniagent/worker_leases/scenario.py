"""Run bounded, deterministic JSONL worker lease scenarios."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any

from .core import Scheduler
from .store import EventLog, SQLiteLeaseStore


def read_scenario(
    path: str | Path, *, max_bytes: int = 1_048_576, max_lines: int = 10_000
) -> list[dict[str, Any]]:
    source = Path(path)
    raw = source.read_bytes()
    if len(raw) > max_bytes:
        raise ValueError("scenario exceeds maximum input size")
    lines = raw.splitlines()
    if len(lines) > max_lines:
        raise ValueError("scenario exceeds maximum line count")
    actions = []
    for number, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid scenario JSON at line {number}") from error
        if not isinstance(row, dict) or not isinstance(row.get("op"), str):
            raise ValueError(f"scenario line {number} must be an object with op")
        actions.append(row)
    return actions


def render_jsonl(actions: list[dict[str, Any]], *, storage: str = "jsonl") -> str:
    with tempfile.TemporaryDirectory(prefix="worker-leases-") as directory:
        clock = [100.0]
        if storage == "jsonl":
            log = EventLog(Path(directory) / "events.jsonl")
        elif storage == "sqlite":
            log = SQLiteLeaseStore(Path(directory) / "events.sqlite")
        else:
            raise ValueError("storage must be 'jsonl' or 'sqlite'")
        scheduler = Scheduler(log, lease_seconds=5, clock=lambda: clock[0])
        leases: dict[str, Any] = {}
        rows: list[dict[str, Any]] = []
        for action in actions:
            op = action["op"]
            row: dict[str, Any] = {"type": "transition", "op": op}
            if op == "submit":
                scheduler.submit(action["task_id"], action.get("payload", {}))
                row["accepted"] = True
            elif op == "acquire":
                lease = scheduler.acquire(action["worker_id"])
                if lease and action.get("as"):
                    leases[action["as"]] = lease
                row.update({"accepted": lease is not None, "lease": _lease(lease)})
            elif op == "renew":
                lease = leases[action["lease"]]
                renewed = scheduler.renew(lease.task_id, lease.worker_id, lease.fence)
                if renewed:
                    leases[action["lease"]] = renewed
                row.update({"accepted": renewed is not None, "lease": _lease(renewed)})
            elif op == "revoke":
                lease = leases[action["lease"]]
                accepted = scheduler.revoke(lease.task_id, lease.worker_id, lease.fence)
                row["accepted"] = accepted
            elif op == "complete":
                lease = leases[action["lease"]]
                accepted = scheduler.complete(
                    lease.task_id, lease.worker_id, lease.fence, action.get("result")
                )
                row.update({"accepted": accepted})
                if not accepted:
                    row["rejected"] = "stale_fencing_token"
            elif op == "advance":
                clock[0] += float(action["seconds"])
                row["at"] = clock[0]
            elif op == "reconcile":
                row["report"] = scheduler.reconcile()
            else:
                raise ValueError(f"unsupported scenario operation: {op}")
            rows.append(row)
        events = log.events() if isinstance(log, EventLog) else log.replay()["events"]
        rows.extend({"type": "lease_event", **event} for event in events)
        replayed = (
            EventLog(log.path).replay()
            if isinstance(log, EventLog)
            else SQLiteLeaseStore(log.path).replay()
        )
        rows.append(
            {
                "type": "replay",
                "successful": replayed == log.replay(),
                "event_count": len(events),
            }
        )
        tasks = {}
        for task_id, task in sorted(replayed["tasks"].items()):
            lease = replayed["leases"].get(task_id)
            completion = replayed["completions"].get(task_id)
            tasks[task_id] = {
                "status": task["status"],
                "owner": lease["worker_id"] if lease else (
                    completion["worker_id"] if completion else None
                ),
                "fence": replayed["fences"].get(task_id, 0),
            }
        rows.append({"type": "final", "tasks": tasks})
        return "".join(
            json.dumps(
                {"version": 1, **row}, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            + "\n"
            for row in rows
        )


def _lease(lease):
    if lease is None:
        return None
    return {
        "task_id": lease.task_id,
        "worker_id": lease.worker_id,
        "fence": lease.fence,
        "acquired_at": lease.acquired_at,
        "expires_at": lease.expires_at,
        "state": lease.state,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario")
    parser.add_argument("--max-bytes", type=int, default=1_048_576)
    parser.add_argument("--max-lines", type=int, default=10_000)
    args = parser.parse_args()
    print(
        render_jsonl(
            read_scenario(args.scenario, max_bytes=args.max_bytes, max_lines=args.max_lines)
        ),
        end="",
    )


if __name__ == "__main__":
    main()
