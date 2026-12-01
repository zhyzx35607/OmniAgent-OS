import json
from pathlib import Path

import pytest

from omniagent.policy_replay import (
    DecisionRecord,
    PolicySnapshot,
    RecordedPolicy,
    ReplayError,
    ThresholdRoutePolicy,
    compare,
    replay_diff,
    stable_json,
)
from omniagent.policy_replay import load_events_jsonl as load_events
from omniagent.policy_replay import replay_events as replay_events
from omniagent.policy_replay import (
    replay_records as replay,
)


def snapshot(version, rules):
    return PolicySnapshot.from_dict({
        "schema_version": 1,
        "policy_id": "access",
        "policy_version": version,
        "policy": {"rules": rules},
    })


def record(decision_id="d-1", outcome="allow"):
    return DecisionRecord.from_dict({
        "schema_version": 1,
        "decision_id": decision_id,
        "policy_id": "access",
        "policy_version": "v1",
        "recorded_outcome": outcome,
        "inputs": {"tool": "read", "capabilities": [], "run_id": "run-1"},
    })


def test_replay_is_stable_and_obeys_first_match_precedence():
    policy = snapshot("v1", [
        {"effect": "require_review", "tools": ["read"]},
        {"effect": "allow", "tools": ["read"]},
    ])
    rows = [record()]
    first = stable_json(replay(rows, policy))
    assert first.encode() == stable_json(replay(rows, policy)).encode()
    assert json.loads(first)["results"][0]["replayed_outcome"] == "require_review"


def test_diff_reports_only_changed_decision_and_rule():
    rows = [record("d-1"), record("d-2", "deny")]
    baseline = snapshot("v1", [{"effect": "deny", "tools": ["read"]}])
    candidate = snapshot("v2", [{"effect": "allow", "tools": ["read"]}])
    report = replay_diff(rows, baseline, candidate)
    assert [item["decision_id"] for item in report["changes"]] == ["d-1", "d-2"]
    assert report["changes"][0]["before"]["outcome"] == "deny"
    assert report["changes"][0]["after"]["outcome"] == "allow"
    assert report["changes"][0]["changed_rules"]["before"] != \
        report["changes"][0]["changed_rules"]["after"]


def test_malformed_record_and_version_mismatch_fail_closed():
    malformed = {"schema_version": 1, "decision_id": "d", "policy_id": "access",
                 "policy_version": "v1", "recorded_outcome": "allow", "inputs": {}}
    with pytest.raises(ValueError, match="inputs"):
        DecisionRecord.from_dict(malformed)
    with pytest.raises(ValueError, match="version mismatch"):
        replay([record()], snapshot("v2", [{"effect": "allow"}]))
    with pytest.raises(ValueError, match="reason must be a string"):
        snapshot("v1", [{"effect": "allow", "reason": 4}])

FIXTURE = Path(__file__).parents[1] / "examples/policy-replay.jsonl"


def test_replay_and_candidate_comparison_are_deterministic():
    events = load_events(FIXTURE)
    reports = [json.dumps(replay_events(events, RecordedPolicy()), sort_keys=True)
               for _ in range(2)]
    assert reports[0] == reports[1]
    comparison = compare(events, RecordedPolicy(), ThresholdRoutePolicy(6))
    assert comparison["first_divergence"]["decision_id"] == "route-002"
    assert comparison["first_divergence"]["fields"][0]["field"] == "decision.target"


def test_schema_version_and_duplicate_ids_have_explicit_errors():
    events = load_events(FIXTURE)
    events[0]["schema_version"] = 99
    with pytest.raises(ReplayError, match="unsupported replay schema_version"):
        replay_events(events, RecordedPolicy())

    events = load_events(FIXTURE)
    events[2]["decision_id"] = events[1]["decision_id"]
    with pytest.raises(ReplayError, match="duplicate decision_id"):
        replay_events(events, RecordedPolicy())


def test_first_divergence_attributes_state_and_config(tmp_path):
    events = load_events(FIXTURE)
    events[2]["state"]["load"] = 3
    path = tmp_path / "bounded.jsonl"
    path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    assert load_events(path) == events

    class Changed:
        policy_id = "changed"

        def decide(self, kind, state, config):
            return {"target": "safe"}

    report = replay_events(events, Changed())
    assert report["first_divergence"]["decision_id"] == "route-001"
    assert report["first_divergence"]["state_id"] == "state-001"
    assert report["first_divergence"]["config_id"] == "router-v1"

