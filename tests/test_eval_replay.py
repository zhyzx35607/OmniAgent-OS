import json
from pathlib import Path

import pytest

from omniagent.eval.replay import compare_runs, evaluate_case, evaluate_corpus


def test_trace_corpus_evaluation_and_threshold_regression(tmp_path):
    root = Path(__file__).parents[1]
    cases = root / "examples/eval-cases.json"
    traces = root / "examples/eval-traces.json"
    result = evaluate_corpus(cases, traces)
    assert result == evaluate_corpus(cases, traces)
    assert result["results"][0]["metrics"] == {
        "passed": 1, "tool_calls": 1, "latency_ms": 500.0, "input_tokens": 3,
        "output_tokens": 4, "total_tokens": 7,
    }
    changed = json.loads(json.dumps(result))
    changed["results"][0]["metrics"]["latency_ms"] = 750
    comparison = compare_runs(changed, result, {"latency_ms": 100})
    assert comparison["regressed"]
    assert comparison["diagnostics"][0]["kind"] == "threshold_exceeded"


def test_case_validation_rejects_unknown_metric():
    with pytest.raises(ValueError, match="unsupported metric"):
        evaluate_case({"schema_version": 1, "id": "x", "task": {}, "metrics": {"magic": 0}},
                      [], "trace")
