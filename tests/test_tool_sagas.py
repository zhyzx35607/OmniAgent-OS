import json

import pytest

from omniagent.tool_sagas.scenario import run_scenario


def test_failure_scenario_is_deterministic_and_reaches_terminal_state(tmp_path):
    first = run_scenario(31, tmp_path / "first")
    second = run_scenario(31, tmp_path / "second")
    assert first["events"] == second["events"]
    assert first["recovery_plan"] == second["recovery_plan"] == [
        {"step_id": "charge", "action": "compensate"}
    ]
    assert first["final_state"] == second["final_state"]
    assert first["final_state"]["terminal"] is True
    assert len(first["events"]) == len({event["sequence"] for event in first["events"]})


def test_idempotency_replay_and_terminal_stale_completion_rejected(tmp_path):
    report = run_scenario(1, tmp_path)
    event_path = tmp_path / "tool-saga.jsonl"
    log_events = event_path.read_text(encoding="utf-8").splitlines()
    assert sum(json.loads(line)["kind"] == "step.transition" for line in log_events) == 10

    from omniagent.tool_sagas import SagaLog

    log = SagaLog(event_path)
    with pytest.raises(ValueError, match="terminal saga"):
        log.transition("reserve", "executing", idempotency_key="stale-completion")
    assert log.replay() == report["final_state"]
