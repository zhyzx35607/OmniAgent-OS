"""Behavioral coverage for exact capability authorization and the CLI contract."""

import json

import pytest

from omniagent.capability_broker import (
    Capability,
    CapabilityBroker,
    CapabilityDenied,
    Grant,
    InvocationRequest,
    Policy,
    PolicyError,
    evaluate,
)
from omniagent.capability_broker.cli import main


def _grant(effect="allow", expires=20, priority=0):
    return Grant("g1", effect, "worker", Capability("tool", "search", "invoke"), expires,
                 priority)


def test_precedence_expiry_and_exact_matching():
    capability = Capability("tool", "search", "invoke")
    policy = Policy((_grant(), Grant("deny", "deny", "worker", capability, 20, 0)))
    assert evaluate(policy, "worker", capability, 19).reason == "explicit_deny"
    assert evaluate(policy, "worker", capability, 20).reason == "grant_expired"
    assert evaluate(Policy((_grant(),)), "worker", Capability("tool", "searcher", "invoke"),
                    1).reason == "no_matching_grant"
    with pytest.raises(PolicyError, match="wildcards"):
        Capability("network", "*.example.com", "connect")


def test_broker_records_denial_without_dispatch(tmp_path):
    calls = []
    broker = CapabilityBroker(Policy(()), decision_log=tmp_path / "decisions.jsonl",
                              clock=lambda: 1)
    request = InvocationRequest("i-1", "worker", Capability("tool", "search", "invoke"), {})
    with pytest.raises(CapabilityDenied):
        broker.invoke(request, calls.append)
    assert calls == []
    record = broker.decisions[0]
    assert record.reason == "no_matching_grant"
    assert json.loads((tmp_path / "decisions.jsonl").read_text()) ["allowed"] is False


def test_cli_outputs_are_canonical_and_malformed_policy_fails(tmp_path, capsys):
    policy = {"version": 1, "grants": [{
        "id": "grant", "effect": "allow", "subject": "worker",
        "capability": {"kind": "tool", "resource": "search", "operation": "invoke"},
        "expires_at": 20,
    }]}
    request = {"version": 1, "subject": "worker", "now": 5,
               "capability": policy["grants"][0]["capability"]}
    policy_path, request_path = tmp_path / "policy.json", tmp_path / "request.json"
    policy_path.write_text(json.dumps(policy))
    request_path.write_text(json.dumps(request))
    assert main(["--policy", str(policy_path), "--request", str(request_path)]) == 0
    first = capsys.readouterr().out
    assert main(["--policy", str(policy_path), "--request", str(request_path)]) == 0
    assert capsys.readouterr().out == first
    policy_path.write_text('{"version": 1, "grants": [{"effect": "allow"}]}')
    assert main(["--policy", str(policy_path), "--request", str(request_path)]) == 2
    assert "failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("effect", "expiry", "now", "allowed", "reason"),
    [("allow", 20, 5, True, "allowed"), ("deny", 20, 5, False, "explicit_deny"),
     ("allow", 5, 5, False, "grant_expired")],
)
def test_cli_allow_deny_and_expiry_fixtures(tmp_path, capsys, effect, expiry, now, allowed,
                                            reason):
    policy = {"version": 1, "grants": [{
        "id": "fixture", "effect": effect, "subject": "worker",
        "capability": {"kind": "network", "resource": "api.example", "operation": "connect"},
        "expires_at": expiry,
    }]}
    request = {"version": 1, "subject": "worker", "now": now,
               "capability": policy["grants"][0]["capability"]}
    policy_path, request_path = tmp_path / "policy.json", tmp_path / "request.json"
    policy_path.write_text(json.dumps(policy))
    request_path.write_text(json.dumps(request))
    assert main(["--policy", str(policy_path), "--request", str(request_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["allowed"], result["reason"]) == (allowed, reason)
