import json

import pytest

from omniagent.capability_policy import Capability, EvaluationContext, Policy, Principal, evaluate
from omniagent.capability_policy.cli import main


def test_deny_default_scoped_grants_approval_and_stable_fingerprint():
    policy = Policy.from_dict(
        {
            "rules": [
                {
                    "id": "read-doc",
                    "effect": "allow",
                    "actions": ["read"],
                    "principals": ["agent-1"],
                    "resources": ["doc-1"],
                    "capabilities": [
                        {"name": "document", "resource": "doc-1", "operations": ["read"]}
                    ],
                    "limits": {"cpu": 2},
                }
            ]
        }
    )
    principal = Principal("agent-1", (Capability("document", "doc-1", ("read",)),))
    context = EvaluationContext("read", "doc-1", resources={"cpu": 1})
    first = evaluate(policy, principal=principal, context=context)
    assert first.outcome == "allow"
    assert (
        first.policy_fingerprint
        == evaluate(policy, principal=principal, context=context).policy_fingerprint
    )
    assert evaluate(policy, principal=Principal("other"), context=context).outcome == "deny"
    assert Policy.from_dict({"rules": [{"id": "review", "effect": "require_approval"}]})
    approval = Policy.from_dict({"rules": [{"id": "review", "effect": "require_approval"}]})
    assert (
        evaluate(approval, principal=Principal("agent-1"), context=context).outcome
        == "require_approval"
    )


def test_expiry_and_resource_ceiling_are_machine_readable():
    policy = Policy.from_dict(
        {
            "rules": [
                {"id": "expired", "effect": "allow", "expires_at": 10},
                {"id": "ceiling", "effect": "allow", "limits": {"memory_mb": 100}},
            ]
        }
    )
    decision = evaluate(
        policy,
        principal=Principal("agent"),
        context=EvaluationContext("run", resources={"memory_mb": 101}, now=10),
    )
    assert decision.outcome == "deny"
    assert decision.explanations == (
        {"rule_id": "expired", "condition": "grant expired"},
        {"rule_id": "ceiling", "condition": "resource ceiling exceeded"},
    )


def test_cli_emits_deterministic_json_lines(tmp_path, capsys):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({"rules": [{"id": "grant", "effect": "allow"}]}))
    scenario_path = tmp_path / "scenarios.json"
    scenario_path.write_text(
        json.dumps([{"principal": {"id": "agent"}, "context": {"action": "read"}}] * 2)
    )
    assert main(["--policy", str(policy_path), "--scenarios", str(scenario_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and lines[0] == lines[1]
    assert json.loads(lines[0])["outcome"] == "allow"


def test_bounded_models_reject_invalid_values():
    with pytest.raises(ValueError, match="timestamp"):
        EvaluationContext("run", now=float("nan"))
    with pytest.raises(ValueError, match="unique"):
        Policy.from_dict(
            {"rules": [{"id": "same", "effect": "deny"}, {"id": "same", "effect": "allow"}]}
        )


def test_evaluation_bound_truncation_fails_closed():
    policy = Policy.from_dict(
        {
            "rules": [
                {"id": "prefix", "effect": "allow"},
                {"id": "unseen-deny", "effect": "deny"},
            ]
        }
    )
    result = evaluate(
        policy,
        principal=Principal("agent"),
        context=EvaluationContext("run"),
        max_evaluations=1,
    )
    assert result.outcome == "deny"
    assert result.explanations[-1]["condition"] == "evaluation bound reached"
