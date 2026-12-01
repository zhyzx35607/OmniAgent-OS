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


def test_resource_and_run_context_constraints_are_explained():
    policy = Policy.from_dict({"rules": [{
        "effect": "allow", "tools": ["compute"],
        "resources": {"cpu": 2, "memory_mb": 512, "timeout": 3},
        "context": {"tenant": "acme", "environment": "prod"},
    }]})
    base = dict(tool="compute", capabilities=set(), run_id="run-1",
                context={"tenant": "acme", "environment": "prod"})
    assert evaluate(policy, **base, resources=ResourceRequest(cpu=1, memory_mb=256,
                                                               timeout=2)).allowed
    resource_denial = evaluate(policy, **base,
                               resources=ResourceRequest(cpu=3, memory_mb=256, timeout=2))
    assert not resource_denial.allowed
    assert "cpu requested=3 limit=2" in resource_denial.trace[0]
    context_denial = evaluate(policy, **{**base, "context": {"tenant": "other"}})
    assert not context_denial.allowed
    assert "run context mismatch" in context_denial.trace[0]


def test_sandbox_enforces_context_and_resources_before_handler(tmp_path):
    calls = []
    policy = Policy.from_dict({"rules": [{"effect": "allow", "tools": ["compute"],
                                          "resources": {"timeout": 1},
                                          "context": {"tenant": "acme"}}]})
    ledger = EventLedger(tmp_path / "policy.db")
    sandbox = ToolSandbox([Tool("compute", "compute", {"type": "object"},
                                lambda args: calls.append("called"))],
                          policy=policy, ledger=ledger)
    with pytest.raises(PolicyDenied, match="context"):
        sandbox.execute("compute", {}, capabilities={"compute"}, run_id="r1",
                        context={"tenant": "other"})
    with pytest.raises(PolicyDenied, match="resource"):
        sandbox.execute("compute", {}, capabilities={"compute"}, run_id="r1",
                        timeout=2, context={"tenant": "acme"})
    assert calls == []
    decisions = [event.payload for event in ledger.events("r1")]
    assert "run context mismatch" in decisions[0]["trace"][0]
    assert "timeout requested=2 limit=1" in decisions[1]["trace"][0]


def test_policy_rejects_unknown_resources_and_nonfinite_values():
    with pytest.raises(ValueError, match="unknown resource"):
        Policy.from_dict({"rules": [{"effect": "allow", "resources": {"disk": 4}}]})
    with pytest.raises(ValueError, match="finite"):
        Policy.from_dict({"rules": [{"effect": "allow", "resources": {"cpu": float("inf")}}]})
