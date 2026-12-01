import json

import pytest

from omniagent.capability_tokens import (
    CapabilityAuthority,
    CapabilityError,
    CapabilityVerifier,
    ResourceScope,
    canonical_json,
)

KEY = b"test-key-material-that-is-at-least-32-bytes"


def test_parent_child_authorization_audit_and_escalation_are_deterministic():
    authority = CapabilityVerifier(KEY, max_delegation_depth=2)
    parent = authority.issue(token_id="parent", subject="coordinator", tools=["read"],
                             scopes=[ResourceScope("docs", "team/*")], ttl_seconds=100, now=10)
    child = authority.delegate(parent, token_id="child", subject="worker", tools=["read"],
                               scopes=[ResourceScope("docs", "team/brief.md")],
                               ttl_seconds=50, now=20)
    assert authority.invoke(child, subject="worker", tool="read",
                            resource=ResourceScope("docs", "team/brief.md"),
                            handler=lambda: "ok", now=21) == "ok"
    with pytest.raises(CapabilityError, match="delegation_scope_escalation"):
        authority.delegate(parent, token_id="bad", subject="worker", tools=["read"],
                           scopes=[ResourceScope("docs", "private/*")], ttl_seconds=10, now=20)
    with pytest.raises(CapabilityError, match="delegation_tool_escalation"):
        authority.delegate(parent, token_id="bad-tool", subject="worker", tools=["write"],
                           scopes=[ResourceScope("docs", "team/*")], ttl_seconds=10, now=20)
    assert authority.audit_jsonl() == (
        '{"allowed":true,"reason":"allowed","resource":{"path":"team/brief.md",'
        '"resource":"docs"},"sequence":0,"subject":"worker","token_id":"child",'
        '"tool":"read"}\n'
    )
    assert "test-key" not in authority.audit_jsonl()


def test_tampering_expiry_revocation_and_depth_are_rejected():
    authority = CapabilityAuthority(KEY, max_delegation_depth=1)
    root = authority.issue(token_id="root", subject="root-user", tools=["read"],
                           scopes=[ResourceScope("db", "records/*")], ttl_seconds=10, now=1)
    envelope = json.loads(root)
    envelope["payload"]["subject"] = "attacker"
    with pytest.raises(CapabilityError, match="invalid_signature"):
        authority.verify(canonical_json(envelope), now=2)
    with pytest.raises(CapabilityError, match="expired"):
        authority.verify(root, now=11)
    child = authority.delegate(root, token_id="child", subject="child-user", tools=["read"],
                               scopes=[ResourceScope("db", "records/a")], ttl_seconds=5, now=2)
    with pytest.raises(CapabilityError, match="delegation_depth_exceeded"):
        authority.delegate(child, token_id="grandchild", subject="g", tools=["read"],
                           scopes=[ResourceScope("db", "records/a")], ttl_seconds=2, now=3)
    authority.revoke("child")
    with pytest.raises(CapabilityError, match="revoked"):
        authority.verify(child, now=3)
