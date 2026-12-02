import json

import pytest

from omniagent.policy_engine import Action, Policy, Resource, Subject, evaluate
from omniagent.policy_engine.cli import main


def test_deny_precedence_expiry_and_missing_capability_are_explained():
    policy = Policy.from_dict({"rules": [
        {"id": "grant", "effect": "allow", "actions": ["write"],
         "capabilities": ["storage.write"], "limits": {"cpu": 4}},
        {"id": "expired", "effect": "deny", "actions": ["write"], "expires_at": 10},
        {"id": "deny", "effect": "deny", "actions": ["write"], "subjects": ["alice"]},
    ]})
    args = dict(action=Action("write"), subject=Subject("alice", frozenset({"storage.write"})),
                resource=Resource("bucket"), now=10)
    first = evaluate(policy, **args)
    assert first == evaluate(policy, **args)
    assert not first.allowed
    assert first.matched_rules == ("grant", "deny")
    assert first.rejected_conditions == (
        {"rule_id": "expired", "condition": "grant expired"},
    )
    missing = evaluate(policy, action=Action("write"), subject=Subject("bob"),
                       resource=Resource("bucket"))
    assert {row["condition"] for row in missing.rejected_conditions} >= {
        "missing capabilities", "subject mismatch"
    }


def test_allow_limits_and_bounded_evaluation():
    policy = Policy.from_dict({"rules": [
        {"id": "a", "effect": "allow", "limits": {"cpu": 4, "timeout": 9}},
        {"id": "b", "effect": "allow", "limits": {"cpu": 2}},
        {"id": "d", "effect": "deny", "actions": ["blocked"]},
    ]})
    decision = evaluate(policy, action=Action("run"), subject=Subject("s"),
                        resource=Resource("r"))
    assert decision.allowed and decision.effective_limits == {"cpu": 2, "timeout": 9}
    bounded = evaluate(policy, action=Action("run"), subject=Subject("s"),
                       resource=Resource("r"), max_evaluations=2)
    assert bounded.allowed
    assert bounded.rejected_conditions[-1]["condition"] == "evaluation bound reached"


def test_json_cli_emits_machine_readable_decision(tmp_path, capsys):
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"rules": [{"id": "ok", "effect": "allow"}]}))
    scenarios = tmp_path / "scenarios.json"
    scenarios.write_text(json.dumps([{"action": {"name": "read"},
                                      "subject": {"id": "agent"},
                                      "resource": {"id": "doc"}}]))
    assert main(["--policy", str(policy), "--scenarios", str(scenarios)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["allowed"] is True
    assert output["matched_rules"] == ["ok"]


def test_direct_models_validate_and_explanations_include_all_failed_conditions():
    with pytest.raises(ValueError, match="action name"):
        Action("")
    with pytest.raises(ValueError, match="max_rules"):
        Policy((), max_rules=0)
    policy = Policy.from_dict({"rules": [{
        "id": "scoped", "effect": "allow", "actions": ["write"],
        "capabilities": ["storage.write"], "context": {"environment": "prod"},
    }]})
    decision = evaluate(policy, action=Action("read"), subject=Subject("agent"),
                        resource=Resource("bucket"))
    assert decision.rejected_conditions == (
        {"rule_id": "scoped", "condition": "action mismatch"},
        {"rule_id": "scoped", "condition": "missing capabilities"},
        {"rule_id": "scoped", "condition": "context mismatch"},
    )
