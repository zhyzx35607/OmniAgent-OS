import pytest

from omniagent.policy import (
    FilesystemCapability,
    NetworkCapability,
    Policy,
    ResourceRequest,
    evaluate,
)
from omniagent.sandbox import PolicyDenied, Tool, ToolSandbox
from omniagent.trace import EventLedger


def test_precedence_constraints_and_deny_by_default():
    policy = Policy.from_dict({"rules": [
        {"effect": "deny", "tools": ["delete"], "reason": "blocked"},
        {"effect": "grant", "tools": ["read"], "capabilities": ["fs.read"],
         "run_id": "r1", "resources": {"timeout": 2}},
    ]})
    assert not evaluate(policy, tool="delete", capabilities=set(), run_id="r1").allowed
    assert evaluate(policy, tool="read", capabilities={"fs.read"}, run_id="r1",
                    resources=ResourceRequest(timeout=1)).allowed
    assert not evaluate(policy, tool="read", capabilities={"fs.read"}, run_id="r2").allowed
    assert not evaluate(policy, tool="other", capabilities=set(), run_id="r1").allowed


def test_sandbox_checks_before_handler_and_records_both_outcomes(tmp_path):
    calls = []
    policy = Policy.from_dict({"rules": [{"effect": "allow", "tools": ["ok"],
                                          "capabilities": ["data.read"]}]})
    ledger = EventLedger(tmp_path / "trace.db")
    sandbox = ToolSandbox([
        Tool("ok", "data.read", {"type": "object"}, lambda args: calls.append("ok") or 1),
        Tool("no", "data.read", {"type": "object"}, lambda args: calls.append("no") or 1),
    ], policy=policy, ledger=ledger)
    assert sandbox.execute("ok", {}, capabilities={"data.read"}, run_id="run") == 1
    with pytest.raises(PolicyDenied):
        sandbox.execute("no", {}, capabilities={"data.read"}, run_id="run")
    assert calls == ["ok"]
    decisions = [e.payload["allowed"] for e in ledger.events("run")]
    assert decisions == [True, False]


def test_typed_filesystem_and_network_capabilities_are_required():
    policy = Policy.from_dict({"rules": [{
        "effect": "allow", "tools": ["fetch"],
        "filesystem": [{"path": "/data", "read": True}],
        "network": [{"host": "api.example", "ports": [443]}],
    }]})
    request = dict(tool="fetch", capabilities=set(), run_id="r1",
                   filesystem=(FilesystemCapability("/data", read=True),),
                   network=(NetworkCapability("api.example", (443,)),))
    assert evaluate(policy, **request).allowed
    assert not evaluate(policy, **{**request, "filesystem": (
        FilesystemCapability("/secrets", read=True),
    )}).allowed
    assert not evaluate(policy, **{**request, "network": (
        NetworkCapability("api.example", (80,)),
    )}).allowed


def test_evaluation_bound_is_enforced_and_reported():
    policy = Policy.from_dict({"rules": [
        {"effect": "deny", "tools": ["other"]},
        {"effect": "allow", "tools": ["read"]},
    ]})
    decision = evaluate(policy, tool="read", capabilities=set(), run_id="r1",
                        max_evaluations=1)
    assert not decision.allowed
    assert decision.trace == ("evaluation bound reached",)
