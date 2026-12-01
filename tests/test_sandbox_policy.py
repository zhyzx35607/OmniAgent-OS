import json

import pytest

from omniagent.sandbox_policy import Policy, PolicyError, compile_policy, evaluate


def sample_policy():
    return {
        "version": 1,
        "limits": {"cpu": 4, "memory_mb": 2048, "timeout_seconds": 30, "processes": 8},
        "rules": [
            {"id": "tools", "effect": "allow", "capabilities": ["read"], "tools": ["cat"],
             "filesystem": [{"path": "/data", "read": True}], "process": ["cat"],
             "network": [{"host": "EXAMPLE.com.", "ports": [443, 80]}],
             "limits": {"cpu": 2, "memory_mb": 1024}, "priority": 1},
            {"id": "deny-cat", "effect": "deny", "tools": ["cat"], "priority": 10},
        ],
    }


def test_compilation_is_normalized_and_fingerprint_stable():
    source = sample_policy()
    first = compile_policy(source)
    source["rules"].reverse()
    source["rules"][1]["network"][0]["ports"].reverse()
    second = compile_policy(source)
    assert first == second
    assert first["rules"][0]["id"] == "deny-cat"
    assert first["rules"][1]["network"] == [{"host": "example.com", "ports": [80, 443]}]


def test_decisions_enforce_precedence_capability_limits_and_typed_grants():
    policy = sample_policy()
    denied = evaluate(policy, {"tool": "cat", "capabilities": ["read"]})
    assert not denied.allowed and denied.rule_id == "deny-cat"
    policy["rules"].pop()
    request = {"tool": "cat", "capabilities": ["read"],
               "filesystem": [{"path": "/data", "read": True}],
               "process": ["cat"], "network": [{"host": "example.com", "ports": [443]}],
               "limits": {"cpu": 1, "memory_mb": 512}}
    allowed = evaluate(policy, request)
    assert allowed.allowed
    assert allowed.limits.cpu == 1 and allowed.limits.memory_mb == 512
    assert len(allowed.fingerprint) == 64
    missing = evaluate(policy, {**request, "capabilities": []})
    assert not missing.allowed and "missing" in missing.explanation[0]
    over_limit = evaluate(policy, {**request, "limits": {"cpu": 3}})
    assert not over_limit.allowed and "resource limit exceeded" in over_limit.explanation[0]


def test_schema_reports_invalid_version_unknown_fields_and_bad_resource_values():
    with pytest.raises(PolicyError, match="version"):
        Policy.from_dict({"version": 2})
    with pytest.raises(PolicyError, match="unknown fields"):
        Policy.from_dict({"version": 1, "surprise": True})
    with pytest.raises(PolicyError, match="finite positive"):
        Policy.from_dict({"version": 1, "limits": {"cpu": 0}})


def test_cli_validate_compile_evaluate_json_and_deny_default(tmp_path, monkeypatch, capsys):
    from omniagent.cli import main

    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps({"version": 1, "rules": []}))
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps({"tool": "unlisted"}))
    monkeypatch.setattr("sys.argv", ["omniagent", "sandbox-policy", "validate", str(policy_file)])
    main()
    assert json.loads(capsys.readouterr().out)["valid"]
    monkeypatch.setattr("sys.argv", ["omniagent", "sandbox-policy", "compile", str(policy_file)])
    main()
    fingerprint = json.loads(capsys.readouterr().out)["fingerprint"]
    monkeypatch.setattr("sys.argv", ["omniagent", "sandbox-policy", "compile", str(policy_file)])
    main()
    assert json.loads(capsys.readouterr().out)["fingerprint"] == fingerprint
    monkeypatch.setattr("sys.argv", ["omniagent", "sandbox-policy", "evaluate", str(policy_file),
                                       str(request_file)])
    with pytest.raises(SystemExit) as exit_code:
        main()
    assert exit_code.value.code == 1
    denied = json.loads(capsys.readouterr().out)
    assert denied["effect"] == "deny" and denied["reason"] == "default deny"
