import json
import subprocess
import sys
from pathlib import Path

from omniagent.run_diff import IdentityRules, compare_records

DATA = Path(__file__).parent / "data" / "run_diff"


def load(name):
    return json.loads((DATA / name).read_text())


def test_alignment_attributes_result_change_and_reorder():
    baseline = load("baseline.json")
    reordered = load("reordered.json")
    changed = load("changed.json")
    reordered_report = compare_records(baseline, reordered)
    assert reordered_report.score == 0
    assert any(d.classification == "reordered" for d in reordered_report.differences)
    report = compare_records(baseline, changed)
    assert report.earliest_divergence == 1
    assert report.score > 0
    assert any(
        d.classification == "substitution" and d.candidate_index == 1
        for d in report.differences
    )


def test_cli_is_stable_and_threshold_gates():
    command = [
        sys.executable,
        "-m",
        "omniagent.run_diff.cli",
        str(DATA / "baseline.json"),
        str(DATA / "changed.json"),
        "--threshold",
        "0",
    ]
    first = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    second = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    assert first.returncode == second.returncode == 1
    assert first.stdout == second.stdout
    identical = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.run_diff.cli",
            str(DATA / "baseline.json"),
            str(DATA / "baseline.json"),
            "--threshold",
            "0",
        ],
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    assert identical.returncode == 0
    assert json.loads(identical.stdout)["score"] == 0
    passing = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.run_diff.cli",
            str(DATA / "baseline.json"),
            str(DATA / "reordered.json"),
            "--threshold",
            "0",
        ],
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    assert passing.returncode == 0


def test_timing_resources_and_absolute_timestamp_normalization():
    baseline = [
        {
            "event_id": "event-1",
            "run_id": "run-a",
            "timestamp_ns": 100,
            "kind": "tool.result",
            "attributes": {
                "agent_id": "agent-a",
                "tool": "lookup",
                "result": "ok",
                "duration_ms": 5,
                "resources": {"tokens": 12},
            },
        }
    ]
    timestamp_only = [
        {**baseline[0], "run_id": "run-b", "timestamp_ns": 900}
    ]
    changed = [
        {
            **timestamp_only[0],
            "attributes": {
                **timestamp_only[0]["attributes"],
                "duration_ms": 10,
                "resources": {"tokens": 13},
            },
        }
    ]
    assert compare_records(baseline, timestamp_only).score == 0
    report = compare_records(baseline, changed)
    assert report.earliest_divergence == 0
    assert report.differences[0].classification == "substitution"

    timed = [
        {"kind": "agent.step", "step_id": "first", "timestamp_ns": 1_000_000_000},
        {"kind": "agent.step", "step_id": "second", "timestamp_ns": 2_000_000_000},
    ]
    globally_shifted = [
        {**event, "timestamp_ns": event["timestamp_ns"] + 5_000_000_000}
        for event in timed
    ]
    slower = [timed[0], {**timed[1], "timestamp_ns": 3_000_000_000}]
    assert compare_records(timed, globally_shifted).score == 0
    assert compare_records(timed, slower).earliest_divergence == 1

    epoch_start = 1_700_000_000_000_000_000
    precise = [
        {"kind": "agent.step", "step_id": "first", "timestamp_ns": epoch_start},
        {"kind": "agent.step", "step_id": "second", "timestamp_ns": epoch_start + 1},
    ]
    changed_interval = [
        precise[0],
        {**precise[1], "timestamp_ns": epoch_start + 2},
    ]
    assert compare_records(precise, changed_interval).earliest_divergence == 1


def test_custom_identity_rules_and_causal_descendants():
    baseline = [
        {"kind": "tool.result", "step_id": "lookup", "payload": {
            "tool": "search", "query": "old", "result": "miss", "action_id": "call-1"
        }},
        {"kind": "agent.step", "payload": {"step_id": "consume", "depends_on": "call-1"}},
        {"kind": "agent.step", "payload": {"step_id": "independent"}},
    ]
    candidate = [
        {"kind": "tool.result", "step_id": "lookup", "payload": {
            "tool": "search", "query": "new", "result": "hit", "action_id": "call-1"
        }},
        {"kind": "agent.step", "payload": {"step_id": "consume", "depends_on": "call-1"}},
        {"kind": "agent.step", "payload": {"step_id": "independent"}},
    ]
    report = compare_records(
        baseline, candidate, rules=IdentityRules(identity_fields=("step_id",))
    )
    assert report.differences[0].classification == "substitution"
    assert report.differences[0].candidate is not None
    assert report.differences[0].candidate["inputs"]["query"] == "new"
    assert report.affected_candidate_indices == (1,)
    assert report.attribution is not None
    assert report.attribution["downstream_basis"] == "explicit_dependencies"


def test_insertions_and_deletions_are_explicit_edits():
    baseline = [{"kind": "agent.step", "payload": {"step_id": "one"}}]
    candidate = [
        {"kind": "agent.step", "payload": {"step_id": "before"}},
        {"kind": "agent.step", "payload": {"step_id": "one"}},
    ]
    report = compare_records(baseline, candidate)
    assert any(d.classification == "insertion" for d in report.differences)

    deleted_decision = {
        "event_id": "removed-decision",
        "kind": "agent.step",
        "payload": {"step_id": "decision"},
    }
    dependent_event = {
        "event_id": "dependent",
        "kind": "agent.step",
        "payload": {"step_id": "consume", "depends_on": "removed-decision"},
    }
    attributed = compare_records([deleted_decision, dependent_event], [dependent_event])
    assert attributed.differences[0].classification == "deletion"
    assert attributed.affected_candidate_indices == (0,)
    assert attributed.attribution is not None
    assert attributed.attribution["downstream_basis"] == "explicit_dependencies"


def test_reorder_detection_preserves_span_dependencies():
    parent = {
        "span_id": "span-a",
        "kind": "agent.step",
        "payload": {"step_id": "parent"},
    }
    child = {
        "span_id": "span-b",
        "parent_span_id": "span-a",
        "kind": "agent.step",
        "payload": {"step_id": "child"},
    }
    report = compare_records([parent, child], [child, parent])
    assert report.score > 0
    assert all(d.classification != "reordered" for d in report.differences)
