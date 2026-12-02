"""Run bounded JSONL worker lease scenarios and emit deterministic audit JSONL."""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

from .core import Scheduler
from .model import Lease
from .store import EventLog

MAX_INPUT_BYTES = 1_048_576
MAX_ACTIONS = 1_000


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def __call__(self) -> float:
        return self.now


def read_scenario(source: str | Path, *, max_bytes: int = MAX_INPUT_BYTES,
                  max_actions: int = MAX_ACTIONS) -> list[dict[str, Any]]:
    """Read JSONL actions with strict byte, line, and record bounds."""
    if max_bytes < 1 or max_actions < 1:
        raise ValueError("scenario limits must be positive")
    if str(source) == "-":
        raw = sys.stdin.buffer.read(max_bytes + 1)
    else:
        with Path(source).open("rb") as stream:
            raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("scenario exceeds maximum input size")
    actions: list[dict[str, Any]] = []
    for line_number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            action = json.loads(line)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(f"invalid scenario JSON on line {line_number}") from error
        if not isinstance(action, dict) or not isinstance(action.get("op"), str):
            raise ValueError(f"scenario line {line_number} must be an action object")
        actions.append(action)
        if len(actions) > max_actions:
            raise ValueError("scenario exceeds maximum action count")
    return actions


def run_scenario(actions: list[dict[str, Any]], *, start: float = 100.0,
                 lease_seconds: float = 5.0) -> list[dict[str, Any]]:
    if len(actions) > MAX_ACTIONS:
        raise ValueError("scenario exceeds maximum action count")
    clock = _Clock(start)
    output: list[dict[str, Any]] = []
    leases: dict[str, Lease] = {}
    with tempfile.TemporaryDirectory(prefix="omniagent-lease-") as directory:
        path = Path(directory) / "events.jsonl"
        scheduler = Scheduler(EventLog(path), lease_seconds=lease_seconds, clock=clock)
        event_offset = 0
        for index, action in enumerate(actions, 1):
            op = action["op"]
            try:
                if op == "submit":
                    task = scheduler.submit(action["task_id"], action.get("payload", {}),
                                            action.get("run_id", "default"))
                    result: Any = {"accepted": True, "task_id": task.task_id}
                elif op == "advance":
                    seconds = action["seconds"]
                    if (
                        isinstance(seconds, bool)
                        or not isinstance(seconds, (int, float))
                        or not math.isfinite(seconds)
                        or seconds < 0
                    ):
                        raise ValueError("advance seconds must be non-negative")
                    clock.now += seconds
                    result = {"at": clock.now}
                elif op == "acquire":
                    lease = scheduler.acquire(action["worker_id"])
                    if lease is not None and "as" in action:
                        leases[action["as"]] = lease
                    result = _lease_result(lease)
                elif op in {"renew", "revoke", "complete"}:
                    lease = _lease(action, leases)
                    if op == "renew":
                        renewed = scheduler.renew(lease.task_id, lease.worker_id, lease.fence)
                        if renewed is not None and "as" in action:
                            leases[action["as"]] = renewed
                        result = _lease_result(renewed)
                    elif op == "revoke":
                        result = {"accepted": scheduler.revoke(
                            lease.task_id, lease.worker_id, lease.fence)}
                    else:
                        accepted = scheduler.complete(
                            lease.task_id, lease.worker_id, lease.fence, action.get("result"))
                        result = {"accepted": accepted}
                        if not accepted:
                            current = scheduler.state["leases"].get(lease.task_id)
                            if current is None or current["fence"] != lease.fence:
                                result["rejected"] = "stale_fencing_token"
                elif op == "reconcile":
                    result = scheduler.reconcile()
                else:
                    raise ValueError(f"unsupported scenario operation: {op}")
            except (KeyError, TypeError) as error:
                raise ValueError(f"invalid {op!r} action on line {index}") from error
            output.append({"type": "action", "index": index, "op": op, **result})
            with path.open(encoding="utf-8") as event_stream:
                event_stream.seek(event_offset)
                for line in event_stream:
                    event = json.loads(line)
                    output.append({"type": "lease_event", **event})
                event_offset = event_stream.tell()

        replayed = EventLog(path).replay()
        current = scheduler.state
        if current != replayed:
            raise RuntimeError("lease event log replay diverged from live state")
        owners = {}
        for task_id, task in sorted(replayed["tasks"].items()):
            lease = replayed["leases"].get(task_id)
            completion = replayed["completions"].get(task_id)
            owner = completion["worker_id"] if completion else None
            fence = completion["fence"] if completion else None
            if lease:
                owner, fence = lease["worker_id"], lease["fence"]
            owners[task_id] = {
                "status": task["status"],
                "owner": owner,
                "fence": fence,
            }
        output.append({"type": "replay", "successful": True, "event_count": replayed["sequence"]})
        output.append({"type": "final", "tasks": owners})
    return output


def _lease(action: dict[str, Any], leases: dict[str, Lease]) -> Lease:
    name = action["lease"]
    try:
        return leases[name]
    except KeyError as error:
        raise ValueError(f"unknown lease reference: {name}") from error


def _lease_result(lease: Lease | None) -> dict[str, Any]:
    if lease is None:
        return {"accepted": False}
    return {"accepted": True, "task_id": lease.task_id, "worker_id": lease.worker_id,
            "fence": lease.fence, "expires_at": lease.expires_at}


def render_jsonl(actions: list[dict[str, Any]]) -> str:
    return "".join(json.dumps({"version": 1, **row}, sort_keys=True,
                               separators=(",", ":"), allow_nan=False) + "\n"
                   for row in run_scenario(actions))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", default="-", help="JSONL actions; stdin by default")
    parser.add_argument("--max-bytes", type=int, default=MAX_INPUT_BYTES)
    parser.add_argument("--max-actions", type=int, default=MAX_ACTIONS)
    args = parser.parse_args(argv)
    actions = read_scenario(
        args.scenario, max_bytes=args.max_bytes, max_actions=args.max_actions
    )
    for row in run_scenario(actions):
        print(
            json.dumps(
                {"version": 1, **row}, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
