import json

import pytest

from omniagent.policy_replay import (
    DecisionRecord,
    PolicySnapshot,
    replay,
    replay_diff,
    stable_json,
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
