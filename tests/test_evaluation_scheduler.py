import json

from omniagent.evaluation.scheduler import (
    EvaluationCase,
    ResourceBudget,
    compare_paired,
    load_cases,
    run_cases,
    run_record,
    write_jsonl,
)


def test_budget_scheduler_and_paired_comparison(tmp_path):
    cases = load_cases("examples/eval-scheduler.jsonl")
    budget = ResourceBudget(max_tokens=8, max_time_ms=30, max_concurrency=2)
    outcomes = {"alpha": (True, 1.0), "beta": (False, 0.0), "gamma": (True, 0.8)}

    def run():
        return run_cases(cases, lambda case: {"passed": outcomes[case.id][0],
                                               "score": outcomes[case.id][1],
                                               "tokens": 4, "duration_ms": 10},
                         variant="candidate", run_id="fixed", budget=budget)

    first, second = run_record(run()), run_record(run())
    first_path, second_path = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    write_jsonl(first_path, [first])
    write_jsonl(second_path, [second])
    assert first_path.read_bytes() == second_path.read_bytes()
    assert first["used_tokens"] == 8
    assert [item.get("reason") for item in first["outcomes"]] == [None, None, "token_budget"]
    baseline = json.loads(json.dumps(first))
    baseline["outcomes"][0]["score"] = 1.0
    first["outcomes"][0]["score"] = 0.5
    comparison = compare_paired(first, baseline)
    assert comparison["paired_cases"] == 2
    assert comparison["regressions"][0]["case_id"] == "alpha"


def test_case_model_is_usable_directly():
    case = EvaluationCase("one", {"input": "x"}, token_estimate=1)
    assert case.task == {"input": "x"}
