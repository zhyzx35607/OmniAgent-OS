import json

import pytest

from omniagent.saga_runtime import Compensation, IdempotencyKey, Saga, SagaLog, SagaStep


def plan():
    return Saga("order-1", tuple(
        SagaStep(name, name, {"item": name}, IdempotencyKey(f"key-{name}"),
                 Compensation(f"undo-{name}", {"item": name}))
        for name in ("reserve", "charge")
    ))


def test_interrupted_execution_replays_pending_recovery(tmp_path):
    path = tmp_path / "saga.jsonl"
    log = SagaLog(path)
    log.start(plan())
    log.transition("reserve", "executing")
    log.transition("reserve", "succeeded", {"reservation": "r1"})
    log.transition("charge", "executing")
    replay = SagaLog(path)
    assert replay.recovery_actions() == [{"step_id": "charge", "action": "execute"}]
    assert replay.state["steps"]["reserve"]["outcome"] == {"reservation": "r1"}


def test_failed_compensation_is_recoverable_and_invalid_history_rejected(tmp_path):
    path = tmp_path / "saga.jsonl"
    log = SagaLog(path)
    log.start(plan())
    for step in ("reserve", "charge"):
        log.transition(step, "executing")
        log.transition(step, "succeeded", {"ok": True})
    log.begin_compensation()
    log.transition("charge", "compensating")
    log.transition("charge", "compensation_failed", {"error": "offline"})
    assert SagaLog(path).recovery_actions() == [{"step_id": "charge", "action": "compensate"}]
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"version": 1, "sequence": 99, "kind": "step.transition",
                                "data": {"step_id": "reserve", "to": "compensated",
                                         "outcome": {}}}) + "\n")
    with pytest.raises(ValueError, match="invalid saga event"):
        SagaLog(path)


def test_cli_fixture_replay_is_byte_deterministic(tmp_path, capsys):
    from omniagent.saga_runtime.cli import main

    definition, log_path, outcomes = (tmp_path / name for name in
                                      ("plan.json", "events.jsonl", "outcomes.json"))
    definition.write_text(json.dumps(plan().to_dict()), encoding="utf-8")
    outcomes.write_text(json.dumps([
        {"step_id": "reserve", "status": "executing"},
        {"step_id": "reserve", "status": "succeeded", "result": {"ok": True}},
        {"step_id": "charge", "status": "executing"},
        {"step_id": "charge", "status": "retryable_failure", "result": {"error": "busy"}},
    ]), encoding="utf-8")
    import sys

    sys.argv = ["omniagent-saga", "start", str(log_path), str(definition)]
    main()
    sys.argv = ["omniagent-saga", "replay", str(log_path), "--outcomes", str(outcomes)]
    main()
    first = capsys.readouterr().out.splitlines()[-1]
    sys.argv = ["omniagent-saga", "replay", str(log_path)]
    main()
    second = capsys.readouterr().out.splitlines()[-1]
    assert first == second
    assert json.loads(first)["recovery_actions"] == [{"step_id": "charge", "action": "execute"}]


def test_replay_rejects_incomplete_start_and_non_reverse_compensation(tmp_path):
    path = tmp_path / "saga.jsonl"
    log = SagaLog(path)
    log.start(plan())
    for step in ("reserve", "charge"):
        log.transition(step, "executing")
        log.transition(step, "succeeded", {"ok": True})
    log.begin_compensation()
    with pytest.raises(ValueError, match="reverse order"):
        log.transition("reserve", "compensating")

    incomplete = tmp_path / "incomplete.jsonl"
    incomplete.write_text(path.read_text(encoding="utf-8").rsplit("\n", 2)[0] + "\n",
                          encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete event line"):
        incomplete.write_text(incomplete.read_text(encoding="utf-8").rstrip("\n"),
                              encoding="utf-8")
        SagaLog(incomplete)
