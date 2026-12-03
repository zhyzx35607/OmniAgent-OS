import json

import pytest

from omniagent.capability_policy import EvaluationContext, Policy, PolicyRule, Principal, evaluate
from omniagent.capability_policy.cli import main


def test_direct_models_reject_wrong_collection_types():
    with pytest.raises(ValueError, match="actions"):
        PolicyRule("read", "allow", actions="read")
    with pytest.raises(ValueError, match="principal attributes"):
        Principal("agent", attributes=[])


def test_policy_copies_mutable_source_maps_before_fingerprinting():
    source = {
        "rules": [
            {
                "id": "tenant-read",
                "effect": "allow",
                "context": {"tenant": "blue"},
                "limits": {"cpu": 2},
            }
        ]
    }
    policy = Policy.from_dict(source)
    fingerprint = policy.fingerprint()

    source["rules"][0]["context"]["tenant"] = "red"
    source["rules"][0]["limits"]["cpu"] = 9

    assert policy.fingerprint() == fingerprint
    assert policy.rules[0].context == {"tenant": "blue"}
    assert policy.rules[0].limits == {"cpu": 2}


def test_principal_attributes_and_run_id_scope_a_grant():
    policy = Policy.from_dict(
        {
            "rules": [
                {
                    "id": "blue-run",
                    "effect": "allow",
                    "principal_attributes": {"team": "blue"},
                    "run_id": "run-1",
                }
            ]
        }
    )
    matching_principal = Principal("agent", attributes={"team": "blue"})
    matching_context = EvaluationContext("read", run_id="run-1")

    assert (
        evaluate(policy, principal=matching_principal, context=matching_context).outcome == "allow"
    )
    assert (
        evaluate(
            policy,
            principal=Principal("agent", attributes={"team": "red"}),
            context=matching_context,
        ).outcome
        == "deny"
    )
    assert (
        evaluate(
            policy,
            principal=matching_principal,
            context=EvaluationContext("read", run_id="run-2"),
        ).outcome
        == "deny"
    )


def test_cli_evaluation_bound_denial_does_not_reuse_allow_reason(tmp_path, capsys):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "rules": [
                    {"id": "visible", "effect": "allow", "reason": "visible grant reason"},
                    {"id": "unseen", "effect": "deny"},
                ]
            }
        ),
        encoding="utf-8",
    )
    scenarios_path = tmp_path / "scenarios.json"
    scenarios_path.write_text(
        json.dumps({"principal": {"id": "agent"}, "context": {"action": "read"}}),
        encoding="utf-8",
    )

    assert (
        main(
            [
                "--policy",
                str(policy_path),
                "--scenarios",
                str(scenarios_path),
                "--max-evaluations",
                "1",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "deny"
    assert result["reason"] != "visible grant reason"
    assert result["explanations"][-1]["condition"] == "evaluation bound reached"


def test_extremely_large_numbers_are_validation_errors_without_partial_cli_output(tmp_path, capsys):
    with pytest.raises(ValueError, match="timestamp"):
        EvaluationContext("read", now=10**1000)
    with pytest.raises(ValueError, match="resource limits"):
        Policy.from_dict(
            {"rules": [{"id": "large", "effect": "allow", "limits": {"cpu": 10**1000}}]}
        )

    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps({"rules": [{"id": "grant", "effect": "allow"}]}))
    scenarios_path = tmp_path / "scenarios.json"
    scenarios_path.write_text(
        json.dumps(
            [
                {"principal": {"id": "agent"}, "context": {"action": "read"}},
                {
                    "principal": {"id": "agent"},
                    "context": {"action": "read"},
                    "now": 10**1000,
                },
            ]
        )
    )

    assert main(["--policy", str(policy_path), "--scenarios", str(scenarios_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "finite timestamp" in captured.err
    assert "OverflowError" not in captured.err
