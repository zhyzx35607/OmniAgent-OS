import json
import subprocess
import sys
from pathlib import Path

import pytest

from omniagent.run_diff import IdentityRules, compare_records, normalize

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


def test_normalization_extracts_semantics_and_rejects_non_finite_trace_data():
    action = normalize(
        [
            {
                "run_id": "run-1",
                "kind": "tool.call",
                "attributes": {
                    "agent_id": "agent-a",
                    "step_id": "lookup",
                    "tool_name": "search",
                    "query": "status",
                    "timestamp_ns": 10,
                    "duration_ms": 2,
                    "resources": {"input_tokens": 4},
                },
            }
        ]
    )[0]

    assert (action.agent, action.step, action.tool, action.kind) == (
        "agent-a",
        "lookup",
        "search",
        "tool.call",
    )
    assert action.inputs == {"query": "status"}
    assert action.elapsed == 0.002
    assert action.timestamp_offset == 0
    assert action.resources == {"input_tokens": 4}

    with pytest.raises(ValueError, match="finite"):
        normalize([{"kind": "agent.step", "timestamp": float("nan")}])


def test_alignment_respects_cell_budget():
    trace = [{"kind": "agent.step", "step_id": str(index)} for index in range(2)]

    with pytest.raises(ValueError, match="max_cells"):
        compare_records(trace, trace, max_cells=8)

    larger_trace = [
        {"kind": "agent.step", "step_id": str(index)} for index in range(50)
    ]
    with pytest.raises(ValueError, match="work budget"):
        compare_records(
            larger_trace,
            larger_trace,
            max_cells=51**2,
            reorder_window=50,
        )


def test_cli_reads_jsonl_and_returns_json_error_for_alignment_limit(tmp_path):
    baseline_path = tmp_path / "baseline.jsonl"
    candidate_path = tmp_path / "candidate.jsonl"
    records = [
        {"kind": "agent.step", "step_id": "first"},
        {"kind": "agent.step", "step_id": "second"},
    ]
    baseline_path.write_text("\n".join(json.dumps(record) for record in records) + "\n")
    candidate_path.write_text("\n".join(json.dumps(record) for record in records) + "\n")
    command = [
        sys.executable,
        "-m",
        "omniagent.run_diff.cli",
        str(baseline_path),
        str(candidate_path),
        "--max-cells",
        "8",
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )

    assert result.returncode == 2
    assert result.stdout == ""
    assert json.loads(result.stderr) == {"error": "trace alignment exceeds max_cells"}


def test_ignored_fields_and_inserted_timestamps_do_not_shift_matching_actions():
    baseline = [
        {
            "kind": "agent.step",
            "timestamp_ns": 100,
            "payload": {"step_id": "first", "value": "a", "debug": 1},
        },
        {"kind": "agent.step", "timestamp_ns": 200, "payload": {"step_id": "second"}},
    ]
    candidate = [
        {"kind": "trace.marker", "timestamp_ns": 50, "payload": {"label": "start"}},
        {
            "kind": "agent.step",
            "timestamp_ns": 100,
            "payload": {"step_id": "first", "value": "a", "debug": 2},
        },
        {"kind": "agent.step", "timestamp_ns": 200, "payload": {"step_id": "second"}},
    ]
    rules = IdentityRules(ignored_fields=IdentityRules().ignored_fields + ("debug",))

    report = compare_records(baseline, candidate, rules=rules)

    assert report.score == 1 / 3
    assert [difference.classification for difference in report.differences] == ["insertion"]


def test_trace_aliases_parent_objects_and_relative_timestamp_matching():
    baseline = [
        {"record_type": "tool_started", "timestamp_ns": 100, "payload": {"step_id": "call"}},
        {
            "record_type": "tool_finished",
            "timestamp_ns": 200,
            "span_id": "result-span",
            "payload": {"step_id": "result", "result": "ok"},
        },
    ]
    shifted_and_reordered = [
        {
            "record_type": "tool_finished",
            "timestamp_ns": 1_000_000_200,
            "span_id": "other-span",
            "payload": {"step_id": "result", "result": "ok"},
        },
        {
            "record_type": "tool_started",
            "timestamp_ns": 1_000_000_100,
            "payload": {"step_id": "call"},
        },
    ]
    parent = {"kind": "agent.step", "span_id": "parent", "payload": {"step_id": "root"}}
    child = {
        "kind": "agent.step",
        "parent_span_id": {"span_id": "parent"},
        "payload": {"step_id": "child"},
    }

    assert compare_records(baseline, shifted_and_reordered).score == 0
    report = compare_records(baseline, shifted_and_reordered)
    assert report.differences[0].classification == "reordered"
    assert compare_records([parent, child], [parent, child]).score == 0


def test_unsupported_timestamp_span_is_a_validation_error():
    trace = [
        {"kind": "agent.step", "timestamp_ns": 0},
        {"kind": "agent.step", "timestamp_ns": 10**400},
    ]

    with pytest.raises(ValueError, match="timestamp span"):
        compare_records(trace, trace)
