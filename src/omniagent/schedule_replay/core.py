"""Versioned schedule event parsing and deterministic scheduling replay."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class EventStreamConfig:
    max_events: int = 100_000
    max_line_bytes: int = 1_048_576

    def __post_init__(self) -> None:
        if type(self.max_events) is not int or self.max_events <= 0:
            raise ValueError("max_events must be a positive integer")
        if type(self.max_line_bytes) is not int or self.max_line_bytes <= 0:
            raise ValueError("max_line_bytes must be a positive integer")


class SchedulerPolicy(Protocol):
    def choose(self, eligible: list[str]) -> str: ...


class StablePolicy:
    """Lexically stable task-id tie-breaking."""

    def choose(self, eligible: list[str]) -> str:
        return min(eligible)


@dataclass(frozen=True)
class ReplayResult:
    decisions: list[dict[str, Any]]
    resources: dict[str, dict[str, int]]
    task_states: dict[str, str]
    outcome: str = "ok"

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "decisions": self.decisions,
            "resources": self.resources,
            "task_states": self.task_states,
        }


def _parse(lines: list[str], config: EventStreamConfig) -> list[dict[str, Any]]:
    if not isinstance(lines, list) or any(not isinstance(line, str) for line in lines):
        raise ValueError("event stream must be a list of JSONL strings")
    if len(lines) > config.max_events:
        raise ValueError("event limit exceeded")
    events: list[dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if len(line.encode("utf-8")) > config.max_line_bytes:
            raise ValueError(f"line {number} exceeds size limit")
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("event must be an object")
            if event.get("version") != 1:
                raise ValueError("unsupported event version")
            if type(event.get("sequence")) is not int or event["sequence"] != number - 1:
                raise ValueError("event sequence must be contiguous from zero")
            if not isinstance(event.get("type"), str):
                raise ValueError("event type must be a string")
            if event["type"] not in {
                "resource",
                "task",
                "ready",
                "dispatch",
                "complete",
                "release",
            }:
                raise ValueError(f"unknown event type: {event['type']}")
            events.append(event)
        except (json.JSONDecodeError, TypeError) as error:
            raise ValueError(f"invalid event on line {number}") from error
    return events


def replay_lines(
    lines: list[str],
    config: EventStreamConfig | None = None,
    policy: SchedulerPolicy | None = None,
) -> ReplayResult:
    """Replay declarations/transitions. Dispatch is recorded whenever readiness permits."""
    events = _parse(lines, config or EventStreamConfig())
    policy = policy or StablePolicy()
    capacities: dict[str, int] = {}
    used: dict[str, int] = {}
    tasks: dict[str, dict[str, Any]] = {}
    decisions: list[dict[str, Any]] = []

    def eligible_ids() -> list[str]:
        result = []
        for task_id, task in tasks.items():
            if task["state"] != "ready":
                continue
            needs = task["resources"]
            if all(
                used.get(name, 0) + amount <= capacities.get(name, 0)
                for name, amount in needs.items()
            ):
                result.append(task_id)
        return sorted(result)

    def dispatch(expected: dict[str, Any] | None = None) -> None:
        eligible = eligible_ids()
        if not eligible and expected is None:
            return
        chosen = policy.choose(eligible) if eligible else None
        if chosen is not None and chosen not in eligible:
            raise ValueError("scheduler policy selected an ineligible task")
        if expected is not None:
            recorded_id = expected.get("task_id")
            if not isinstance(recorded_id, str) or not recorded_id:
                raise ValueError("dispatch event requires a task_id")
            if recorded_id not in eligible:
                raise ValueError("dispatch event selected an ineligible task")
            chosen = recorded_id
        if chosen is None:
            return
        resources = tasks[chosen]["resources"]
        for name, amount in resources.items():
            used[name] = used.get(name, 0) + amount
        tasks[chosen]["state"] = "running"
        decision = {
            "task_id": chosen,
            "eligible": eligible,
            "resources": {key: used.get(key, 0) for key in sorted(capacities)},
        }
        decisions.append(decision)

    def mark_ready() -> None:
        for candidate in tasks.values():
            if candidate["state"] == "blocked" and all(
                dep in tasks and tasks[dep]["state"] == "complete"
                for dep in candidate["dependencies"]
            ):
                candidate["state"] = "ready"

    for event in events:
        kind = event["type"]
        if kind == "resource":
            name, capacity = event.get("resource"), event.get("capacity")
            if not isinstance(name, str) or not name or type(capacity) is not int or capacity <= 0:
                raise ValueError("resource event requires a name and positive integer capacity")
            if name in capacities or name in used:
                raise ValueError(f"duplicate resource {name}")
            capacities[name] = capacity
            used[name] = 0
        elif kind == "task":
            task_id, needs = event.get("task_id"), event.get("resources", {})
            if not isinstance(task_id, str) or not task_id or task_id in tasks:
                raise ValueError("task event requires a unique non-empty task_id")
            if not isinstance(needs, dict) or any(
                name not in capacities
                or type(amount) is not int
                or amount <= 0
                or amount > capacities[name]
                for name, amount in needs.items()
            ):
                raise ValueError("task resources must reference declared capacities")
            dependencies = event.get("dependencies", [])
            if (
                not isinstance(dependencies, list)
                or any(not isinstance(dep, str) or not dep for dep in dependencies)
                or len(set(dependencies)) != len(dependencies)
                or task_id in dependencies
            ):
                raise ValueError("dependencies must be unique task identifiers")
            if any(dep not in tasks for dep in dependencies):
                raise ValueError("dependencies must reference previously declared tasks")
            tasks[task_id] = {
                "state": "blocked",
                "resources": dict(needs),
                "dependencies": dependencies,
            }
            if not tasks[task_id]["dependencies"]:
                tasks[task_id]["state"] = "ready"
                dispatch()
        elif kind == "ready":
            task_id = event.get("task_id")
            if task_id not in tasks or tasks[task_id]["state"] != "blocked":
                raise ValueError("ready transition requires a blocked task")
            deps = tasks[task_id]["dependencies"]
            if any(dep not in tasks or tasks[dep]["state"] != "complete" for dep in deps):
                raise ValueError("task dependencies are not complete")
            tasks[task_id]["state"] = "ready"
            dispatch()
        elif kind == "dispatch":
            dispatch(event)
        elif kind in ("complete", "release"):
            task_id = event.get("task_id")
            if task_id not in tasks or tasks[task_id]["state"] != "running":
                raise ValueError(f"{kind} transition requires a running task")
            for name, amount in tasks[task_id]["resources"].items():
                used[name] -= amount
            tasks[task_id]["state"] = "complete" if kind == "complete" else "released"
            if kind == "complete":
                mark_ready()
            dispatch()
        else:
            raise ValueError(f"unknown event type: {kind}")
    return ReplayResult(
        decisions,
        {name: {"capacity": capacities[name], "used": used[name]} for name in sorted(capacities)},
        {name: tasks[name]["state"] for name in sorted(tasks)},
    )


def compare_replay(expected: ReplayResult, actual: ReplayResult) -> dict[str, Any]:
    limit = min(len(expected.decisions), len(actual.decisions))
    for index in range(limit):
        if expected.decisions[index]["task_id"] != actual.decisions[index]["task_id"]:
            return {
                "outcome": "diverged",
                "index": index,
                "expected": expected.decisions[index],
                "actual": actual.decisions[index],
            }
    if len(expected.decisions) != len(actual.decisions):
        index = limit
        return {
            "outcome": "diverged",
            "index": index,
            "expected": expected.decisions[index] if index < len(expected.decisions) else None,
            "actual": actual.decisions[index] if index < len(actual.decisions) else None,
        }
    return {"outcome": "identical", "decisions": actual.decisions}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
