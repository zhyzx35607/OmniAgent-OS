from __future__ import annotations

import pytest

from omniagent.trace_graph import (
    TraceEvent,
    critical_path,
    deterministic_topological_order,
    dump_jsonl,
    failed_tool_attribution,
    fan_out,
    latency_decomposition,
    load_jsonl,
    make_event_id,
    validate_trace,
)


def event(
    sequence: int,
    event_type: str,
    monotonic_ns: int,
    *,
    wall_time_ns: int | None = None,
    **fields: object,
) -> TraceEvent:
    return TraceEvent.create(
        run_id="run-a",
        sequence=sequence,
        event_type=event_type,
        wall_time_ns=wall_time_ns if wall_time_ns is not None else monotonic_ns,
        monotonic_ns=monotonic_ns,
        **fields,
    )


def seeded_trace() -> list[TraceEvent]:
    return [
        event(0, "run_started", 0, wall_time_ns=1_000),
        event(1, "step_started", 1, step_id="step-a"),
        event(2, "span_started", 10, step_id="step-a", span_id="root"),
        event(
            3,
            "span_started",
            20,
            step_id="step-a",
            span_id="branch-a",
            parent_span_id="root",
        ),
        event(
            4,
            "tool_attempt_started",
            20,
            step_id="step-a",
            span_id="branch-a",
            attempt=1,
            tool_name="search",
        ),
        event(
            5,
            "tool_attempt_finished",
            40,
            step_id="step-a",
            span_id="branch-a",
            attempt=1,
            tool_name="search",
            terminal_state="failed",
            failure={"source": "tool", "message": "temporary failure", "code": "E_TEMP"},
        ),
        event(
            6,
            "tool_attempt_started",
            45,
            step_id="step-a",
            span_id="branch-a",
            attempt=2,
            tool_name="search",
        ),
        event(
            7,
            "tool_attempt_finished",
            60,
            step_id="step-a",
            span_id="branch-a",
            attempt=2,
            tool_name="search",
            terminal_state="succeeded",
        ),
        event(
            8,
            "span_started",
            25,
            step_id="step-a",
            span_id="branch-b",
            parent_span_id="root",
        ),
        event(
            9,
            "span_finished",
            55,
            step_id="step-a",
            span_id="branch-b",
            terminal_state="succeeded",
        ),
        event(
            10,
            "span_finished",
            80,
            step_id="step-a",
            span_id="branch-a",
            parent_span_id="root",
            terminal_state="succeeded",
        ),
        event(
            11,
            "span_finished",
            100,
            step_id="step-a",
            span_id="root",
            terminal_state="succeeded",
        ),
        event(12, "step_finished", 101, step_id="step-a", terminal_state="succeeded"),
        event(13, "run_finished", 102, wall_time_ns=500, terminal_state="succeeded"),
    ]


def test_queries_use_causal_durations_and_ignore_wall_clock_skew() -> None:
    trace = seeded_trace()

    validate_trace(trace)
    assert critical_path(trace).duration_ns == 90
    assert critical_path(trace).span_ids == ("branch-a", "root")
    assert fan_out(trace)[0].as_dict() == {
        "parent_span_id": "root",
        "child_count": 2,
        "child_span_ids": ["branch-a", "branch-b"],
    }
    failure = failed_tool_attribution(trace)[0].as_dict()
    assert failure["attempt"] == 1
    assert failure["retries_for_tool"] == 1
    assert failure["failure"]["source"] == "tool"
    timing = latency_decomposition(trace).as_dict()
    assert timing == {
        "run_elapsed_ns": 102,
        "wall_elapsed_ns": 0,
        "active_span_ns": 85,
        "tool_attempt_ns": 35,
        "retry_wait_ns": 5,
        "wall_clock_adjustment_ns": -602,
        "completed_span_count": 3,
        "completed_attempt_count": 2,
    }


def test_wire_round_trip_open_tail_and_stable_order() -> None:
    trace = seeded_trace()
    encoded = dump_jsonl(trace)
    decoded = load_jsonl(encoded)
    assert dump_jsonl(decoded) == encoded
    assert decoded[0].as_dict()["span_id"] is None
    assert decoded[0].as_dict()["causal_links"] == []
    assert [item.event_id for item in deterministic_topological_order(decoded)] == [
        item.event_id for item in deterministic_topological_order(reversed(decoded))
    ]
    validate_trace(decoded[:-1], allow_open=True)


def test_causal_links_reorder_parallel_completion_deterministically() -> None:
    trace = [
        event(0, "run_started", 0),
        event(1, "step_started", 1, step_id="step-a"),
        event(2, "span_started", 10, step_id="step-a", span_id="branch-a"),
        event(3, "span_started", 20, step_id="step-a", span_id="branch-b"),
    ]
    finish_a = event(
        5,
        "span_finished",
        30,
        step_id="step-a",
        span_id="branch-a",
        terminal_state="succeeded",
    )
    finish_b = event(
        4,
        "span_finished",
        40,
        step_id="step-a",
        span_id="branch-b",
        terminal_state="succeeded",
        causal_links=(finish_a.event_id,),
    )
    trace.extend(
        [
            finish_b,
            finish_a,
            event(6, "step_finished", 41, step_id="step-a", terminal_state="succeeded"),
            event(7, "run_finished", 42, terminal_state="succeeded"),
        ]
    )

    ordered = deterministic_topological_order(trace)
    positions = {item.event_id: index for index, item in enumerate(ordered)}
    assert positions[finish_a.event_id] < positions[finish_b.event_id]


def test_invalid_references_and_failure_provenance_are_rejected() -> None:
    trace = seeded_trace()
    with pytest.raises(ValueError, match="requires one run_started"):
        validate_trace(trace[1:], allow_open=True)

    trace[12] = event(
        12,
        "step_finished",
        101,
        step_id="step-a",
        terminal_state="succeeded",
        causal_links=("missing-event",),
    )
    with pytest.raises(ValueError, match="missing event"):
        validate_trace(trace, allow_open=True)

    with pytest.raises(ValueError, match="source and message"):
        TraceEvent.create(
            run_id="run-a",
            sequence=0,
            event_type="tool_attempt_finished",
            wall_time_ns=-1,
            monotonic_ns=1,
            step_id="step-a",
            span_id="span-a",
            attempt=1,
            tool_name="search",
            terminal_state="failed",
            failure={"source": "tool"},
        )

    with pytest.raises(ValueError, match="non-finite"):
        TraceEvent.create(
            run_id="run-a",
            sequence=1,
            event_type="tool_attempt_finished",
            wall_time_ns=1,
            monotonic_ns=1,
            step_id="step-a",
            span_id="span-a",
            attempt=1,
            tool_name="search",
            terminal_state="failed",
            failure={"source": "tool", "message": "bad number", "value": float("nan")},
        )

    own_id = make_event_id("run-a", 2, "run_started")
    with pytest.raises(ValueError, match="cannot causally link to itself"):
        TraceEvent.create(
            run_id="run-a",
            sequence=2,
            event_type="run_started",
            wall_time_ns=1,
            monotonic_ns=1,
            causal_links=(own_id,),
        )

    nested_failure = {"source": "tool", "message": "failed", "detail": {"code": "E"}}
    failed = TraceEvent.create(
        run_id="run-a",
        sequence=3,
        event_type="tool_attempt_finished",
        wall_time_ns=1,
        monotonic_ns=1,
        step_id="step-a",
        span_id="span-a",
        attempt=1,
        tool_name="search",
        terminal_state="failed",
        failure=nested_failure,
    )
    nested_failure["detail"]["code"] = "changed"
    with pytest.raises(TypeError):
        failed.failure["detail"]["code"] = "also changed"
    output = failed.as_dict()
    output["failure"]["detail"]["code"] = "also changed"
    assert failed.failure["detail"]["code"] == "E"

    missing_version = trace[0].as_dict()
    missing_version.pop("schema_version")
    with pytest.raises(ValueError, match="invalid trace event fields"):
        TraceEvent.from_dict(missing_version)

    retry_start = TraceEvent.create(
        run_id="run-a",
        sequence=6,
        event_type="tool_attempt_started",
        wall_time_ns=45,
        monotonic_ns=30,
        step_id="step-a",
        span_id="branch-a",
        attempt=2,
        tool_name="search",
    )
    invalid_retry = [retry_start if item.sequence == 6 else item for item in seeded_trace()]
    with pytest.raises(ValueError, match="overlap or reverse monotonic time"):
        validate_trace(invalid_retry)

