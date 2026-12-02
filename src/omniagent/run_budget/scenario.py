"""Bounded JSONL scenario runner for hierarchical run budgets."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .allocation import ChildTask, allocate
from .model import Budget, BudgetAllocator, BudgetExhausted, Scope

MAX_LINE_BYTES = 1_048_576
MAX_EVENTS = 100_000


def _budget(raw: object, where: str) -> Budget:
    if not isinstance(raw, dict):
        raise ValueError(f"{where} budget must be an object")
    try:
        return Budget(**raw)
    except TypeError as error:
        raise ValueError(f"invalid {where} budget: {error}") from error


def run_scenario(value: dict[str, Any]) -> dict[str, object]:
    if not isinstance(value, dict) or not isinstance(value.get("scopes"), list):
        raise ValueError("scenario requires a scopes array")
    scopes = [
        Scope(
            item["scope_id"],
            item.get("parent_id"),
            _budget(item.get("limits"), item.get("scope_id", "scope")),
        )
        for item in value["scopes"]
    ]
    allocator = BudgetAllocator(scopes)
    outcomes: list[dict[str, object]] = []
    operations = value.get("operations", [])
    if not isinstance(operations, list) or len(operations) > MAX_EVENTS:
        raise ValueError(f"operations must be an array of at most {MAX_EVENTS} items")
    for operation in operations:
        if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
            raise ValueError("each operation requires an op")
        kind = operation["op"]
        try:
            if kind == "reserve":
                result: object = allocator.reserve(
                    operation["id"], operation["scope"], operation.get("amounts", {})
                )
                outcomes.append(
                    {
                        "op": kind,
                        "id": operation["id"],
                        "status": "allocated",
                        "amounts": dict(result.amounts),
                    }
                )
            elif kind == "commit":
                allocator.commit(operation["id"], operation.get("actual", {}))
                outcomes.append({"op": kind, "id": operation["id"], "status": "committed"})
            elif kind == "release":
                allocator.release(operation["id"])
                outcomes.append({"op": kind, "id": operation["id"], "status": "released"})
            elif kind == "allocate":
                tasks = [
                    ChildTask(
                        item["task_id"],
                        item["scope_id"],
                        _budget(item.get("request"), item.get("task_id", "task")),
                        item.get("priority", 0),
                    )
                    for item in operation["tasks"]
                ]
                outcomes.extend(
                    allocate(
                        allocator,
                        operation["parent"],
                        tasks,
                        policy=operation.get("policy", "priority"),
                    )
                )
            else:
                raise ValueError(f"unknown operation {kind!r}")
        except BudgetExhausted as error:
            outcomes.append(
                {
                    "op": kind,
                    "id": operation.get("id"),
                    "status": "denied",
                    "exhaustion": error.to_dict(),
                }
            )
    return {"summary": allocator.summary(), "outcomes": outcomes}


def _read_lines(source: str) -> list[dict[str, Any]]:
    stream = sys.stdin.buffer if source == "-" else Path(source).open("rb")
    close = source != "-"
    lines = []
    try:
        for number, line in enumerate(stream, start=1):
            if len(line) > MAX_LINE_BYTES:
                raise ValueError(f"line {number} exceeds {MAX_LINE_BYTES} bytes")
            if not line.strip():
                continue
            if len(lines) >= MAX_EVENTS:
                raise ValueError(f"input exceeds {MAX_EVENTS} scenario lines")
            lines.append(json.loads(line))
    finally:
        if close:
            stream.close()
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-run-budget")
    parser.add_argument("--input", default="-", help="scenario JSONL path, or stdin")
    args = parser.parse_args()
    try:
        results = [run_scenario(item) for item in _read_lines(args.input)]
    except (ValueError, OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        parser.error(str(error))
    for result in results:
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
