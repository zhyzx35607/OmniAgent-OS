import json
from pathlib import Path

import pytest

from omniagent.schedule_replay import (
    EventStreamConfig,
    canonical_json,
    compare_replay,
    replay_lines,
)

FIXTURE = Path(__file__).parent / "data" / "schedule_concurrent.jsonl"


def _lines() -> list[str]:
    return FIXTURE.read_text(encoding="utf-8").splitlines()


def test_fixture_replays_byte_stably_and_localizes_perturbed_decision() -> None:
    lines = _lines()
    baseline = replay_lines(lines)
    repeated = replay_lines(lines)
    assert canonical_json(baseline.as_dict()) == canonical_json(repeated.as_dict())
    assert [item["task_id"] for item in baseline.decisions] == ["alpha", "beta", "gamma"]

    changed = list(lines)
    event = json.loads(changed[2])
    event["task_id"] = "aardvark"
    changed[2] = json.dumps(event, sort_keys=True, separators=(",", ":"))
    completion = json.loads(changed[5])
    completion["task_id"] = "aardvark"
    changed[5] = json.dumps(completion, sort_keys=True, separators=(",", ":"))
    perturbed = replay_lines(changed)
    report = compare_replay(baseline, perturbed)
    assert report["outcome"] == "diverged"
    assert report["index"] == 1
    assert report["expected"]["task_id"] == "beta"
    assert report["actual"]["task_id"] == "aardvark"
    assert report["actual"]["eligible"] == ["aardvark", "gamma"]


def test_rejects_bad_sequence_unknown_transition_and_bounds() -> None:
    lines = _lines()
    bad_sequence = json.loads(lines[0])
    bad_sequence["sequence"] = 7
    with pytest.raises(ValueError, match="sequence"):
        replay_lines([json.dumps(bad_sequence)])
    with pytest.raises(ValueError, match="size limit"):
        replay_lines([" " * 20], EventStreamConfig(max_line_bytes=10))
    with pytest.raises(ValueError, match="event limit"):
        replay_lines(lines, EventStreamConfig(max_events=2))
    invalid = lines[:3] + [
        json.dumps({"version": 1, "sequence": 3, "type": "complete", "task_id": "missing"})
    ]
    with pytest.raises(ValueError, match="running task"):
        replay_lines(invalid)


def test_resource_contention_keeps_capacity_invariant() -> None:
    result = replay_lines(_lines())
    assert all(state["used"] <= state["capacity"] for state in result.resources.values())
    assert result.resources["cpu"] == {"capacity": 1, "used": 1}
    assert result.task_states == {"alpha": "complete", "beta": "complete", "gamma": "running"}


def test_rejects_malformed_dependencies_and_explicit_ineligible_dispatch() -> None:
    prefix = [
        json.dumps(
            {"version": 1, "sequence": 0, "type": "resource", "resource": "cpu", "capacity": 1}
        ),
        json.dumps(
            {"version": 1, "sequence": 1, "type": "task", "task_id": "a", "resources": {"cpu": 1}}
        ),
    ]
    bad_dependency = {
        "version": 1,
        "sequence": 2,
        "type": "task",
        "task_id": "b",
        "resources": {"cpu": 1},
        "dependencies": ["unknown"],
    }
    with pytest.raises(ValueError, match="previously declared"):
        replay_lines([*prefix, json.dumps(bad_dependency)])

    dispatch = {"version": 1, "sequence": 2, "type": "dispatch", "task_id": "missing"}
    with pytest.raises(ValueError, match="ineligible"):
        replay_lines([*prefix, json.dumps(dispatch)])
