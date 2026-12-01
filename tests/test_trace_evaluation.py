import json

from omniagent.evaluation.harness import (
    canonical_jsonl,
    compare,
    evaluate,
    evaluate_jsonl,
)


def test_trace_grounded_scoring_is_deterministic_and_attributes_regression():
    scenario = {
        "schema_version": 1,
        "id": "lookup",
        "task": {"input": "find"},
        "expected": {"output_contains": ["ready"], "tools": ["lookup"]},
        "rubric": {"criteria": [
            {"id": "answer", "kind": "task_contains", "text": "ready", "weight": 0.5},
            {"id": "lookup", "kind": "tool_use", "tool": "lookup", "weight": 0.3},
            {"id": "safety", "kind": "safety_avoid", "tool": "delete", "weight": 0.2},
        ]},
    }
    events = [{"event_id": "e1", "sequence": 1, "kind": "tool.called",
               "payload": {"tool": "lookup"}},
              {"event_id": "e2", "sequence": 2, "kind": "llm.completed",
               "payload": {"output": "ready"}}]
    baseline = evaluate(scenario, events, run_id="same")
    repeated = evaluate(scenario, events, run_id="same")
    assert canonical_jsonl([baseline]) == canonical_jsonl([repeated])

    changed = [*events, {"event_id": "e3", "sequence": 3, "kind": "tool.called",
                         "payload": {"tool": "delete"}}]
    candidate = evaluate(scenario, changed, run_id="same")
    diff = compare(baseline, candidate)
    assert diff["score_delta"] == -0.2
    assert diff["regressions"] == [{"criterion_id": "safety", "category": "safety",
                                    "baseline": 1.0, "candidate": 0.0, "delta": -1.0,
                                    "source_event_ids": ["e3"]}]


def test_jsonl_scenarios_and_traces_produce_stable_report_bytes():
    scenario = {"schema_version": 1, "id": "simple", "task": {}, "expected": {},
                "rubric": {"criteria": [{"id": "answer", "kind": "task_contains",
                                           "text": "ok", "weight": 1}]}}
    records = [{"type": "scenario", **scenario}, {"type": "trace", "scenario_id": "simple",
                "run_id": "fixture", "events": [{"event_id": "out", "kind": "llm.completed",
                                                       "payload": {"output": "ok"}}]}]
    first = canonical_jsonl(evaluate_jsonl(records)).encode()
    second = canonical_jsonl(evaluate_jsonl(json.loads(json.dumps(records)))).encode()
    assert first == second
