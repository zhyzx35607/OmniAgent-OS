from __future__ import annotations

import json

import pytest

from omniagent.capability_sandbox.policy import (
    Capability,
    CapabilityKind,
    Policy,
    PolicyRequest,
    PolicyRule,
)
from omniagent.capability_sandbox.records import ExecutionRecord


def _rule(rule_id: str, effect: str, resource: str, operation: str = "read") -> PolicyRule:
    return PolicyRule(
        id=rule_id,
        effect=effect,  # type: ignore[arg-type]
        capability=Capability(CapabilityKind.FILESYSTEM, resource, (operation,)),
        reason=f"{effect} {resource}",
    )


def test_default_deny_and_specific_deny_override_allow_deterministically() -> None:
    request = PolicyRequest("read", CapabilityKind.FILESYSTEM, "docs/secret.txt", "run-1")
    policy = Policy(
        (
            _rule("allow-docs", "allow", "docs/**"),
            _rule("deny-secret", "deny", "docs/secret.txt"),
        )
    )
    decision = policy.evaluate(request)

    assert not decision.allowed
    assert decision.rule_id == "deny-secret"
    assert policy.evaluate(request) == decision
    assert policy.fingerprint == Policy(tuple(reversed(policy.rules))).fingerprint
    assert not Policy().evaluate(request).allowed


def test_subtree_boundary_operation_scope_and_wildcards_are_explicit() -> None:
    policy = Policy((_rule("workspace-read", "allow", "workspace/**"),))
    assert policy.evaluate(
        PolicyRequest("read", CapabilityKind.FILESYSTEM, "workspace/a.txt")
    ).allowed
    assert not policy.evaluate(
        PolicyRequest("read", CapabilityKind.FILESYSTEM, "workspace-old/a.txt")
    ).allowed
    assert not policy.evaluate(
        PolicyRequest("write", CapabilityKind.FILESYSTEM, "workspace/a.txt")
    ).allowed

    with pytest.raises(ValueError, match="wildcards"):
        Capability(CapabilityKind.PROCESS, "python*", ("execute",))
    with pytest.raises(ValueError, match="wildcards"):
        Capability(CapabilityKind.NETWORK, "example.*", ("connect",))


def test_decision_and_execution_record_have_stable_json_friendly_shape() -> None:
    request = PolicyRequest(
        "execute", CapabilityKind.PROCESS, "python", "invoke-7", {"tool": "formatter"}
    )
    decision = Policy(
        (
            PolicyRule(
                "python-exec",
                "allow",
                Capability(CapabilityKind.PROCESS, "python", ("execute",)),
            ),
        )
    ).evaluate(request)
    record = ExecutionRecord(
        decision,
        "succeeded",
        10.0,
        10.25,
        {"exit_code": 0, "stdout_bytes": 12, "stdout_truncated": False},
    )

    assert json.loads(decision.to_json())["policy_fingerprint"] == decision.policy_fingerprint
    assert json.loads(record.to_json()) == record.to_dict()
    assert record.invocation_id == "invoke-7"
    assert record.duration_seconds == 0.25
    with pytest.raises(TypeError):
        record.details["exit_code"] = 1  # type: ignore[index]
