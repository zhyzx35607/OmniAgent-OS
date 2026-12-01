import json
import os
import subprocess
import sys

import pytest

from omniagent.sandbox_syscalls import DecisionLedger, Request, SyscallPolicy, evaluate


def test_path_traversal_and_deny_precedence():
    policy = SyscallPolicy.from_dict(
        {
            "version": 1,
            "filesystem": [
                {"path": "/workspace/private", "access": "read", "effect": "allow"},
                {"path": "/workspace", "access": "read", "effect": "deny", "reason": "blocked"},
            ],
        }
    )
    traversal = Request.from_dict(
        {"version": 1, "run_id": "r1", "operation": "read", "path": "/workspace/../etc/passwd"}
    )
    private = Request.from_dict(
        {"version": 1, "run_id": "r1", "operation": "read", "path": "/workspace/private/key"}
    )
    assert not evaluate(policy, traversal).allowed
    decision = evaluate(policy, private)
    assert (decision.outcome.value, decision.rule, decision.reason) == (
        "deny",
        "filesystem[1]",
        "blocked",
    )


def test_fixture_cli_is_deterministic_redacted_and_fails_closed(tmp_path):
    policy = tmp_path / "policy.json"
    fixture = tmp_path / "requests.jsonl"
    policy.write_text(json.dumps({"version": 1, "process": ["spawn"], "limits": {"timeout": 2}}))
    fixture.write_text(
        json.dumps(
            {
                "version": 1,
                "run_id": "stable-run",
                "operation": "spawn",
                "arguments": ["secret-argument"],
                "resources": {"timeout": 1},
            }
        )
        + "\n"
    )
    command = [
        sys.executable,
        "-m",
        "omniagent.sandbox_syscalls.cli",
        "--policy",
        str(policy),
        "--input",
        str(fixture),
    ]
    env = {**os.environ, "PYTHONPATH": str(__import__("pathlib").Path(__file__).parents[1] / "src")}
    first = subprocess.run(command, capture_output=True, check=True, env=env).stdout
    second = subprocess.run(command, capture_output=True, check=True, env=env).stdout
    assert first == second
    report = json.loads(first)
    assert report["decision"]["outcome"] == "constrained_allow"
    assert report["redacted"]["arguments"] == "<redacted>"
    assert "secret-argument" not in first.decode()
    fixture.write_text("{malformed}\n")
    assert subprocess.run(command, capture_output=True, env=env).returncode != 0
    fixture.write_bytes(b" " * (1_048_577))
    assert subprocess.run(command, capture_output=True, env=env).returncode != 0


def test_policy_and_request_reject_oversized_or_malformed_documents():
    with pytest.raises(ValueError):
        SyscallPolicy.loads(b" " * (1_048_577))
    with pytest.raises(ValueError):
        Request.from_dict({"version": 2, "run_id": "r", "operation": "read", "path": "/tmp/x"})


def test_ledger_appends_redacted_records_with_stable_run_correlation():
    request = Request.from_dict(
        {
            "version": 1,
            "run_id": "audit-run",
            "operation": "spawn",
            "arguments": ["private-value"],
        }
    )
    decision = evaluate(SyscallPolicy.from_dict({"version": 1}), request)
    ledger = DecisionLedger("audit-run")
    record = ledger.append(request, decision)
    assert record.sequence == 1
    assert ledger.records == (record,)
    assert record.to_dict()["redacted"] == {
        "arguments": "<redacted>",
        "count": 1,
        "bytes": len("private-value"),
    }
    with pytest.raises(ValueError, match="run_id mismatch"):
        ledger.append(
            Request.from_dict({"version": 1, "run_id": "other-run", "operation": "spawn"}),
            evaluate(
                SyscallPolicy.from_dict({"version": 1}),
                Request.from_dict({"version": 1, "run_id": "other-run", "operation": "spawn"}),
            ),
        )


def test_cli_rejects_policy_and_requests_both_using_stdin():
    command = [
        sys.executable,
        "-m",
        "omniagent.sandbox_syscalls.cli",
        "--policy",
        "-",
    ]
    env = {**os.environ, "PYTHONPATH": str(__import__("pathlib").Path(__file__).parents[1] / "src")}
    result = subprocess.run(command, input=b'{"version":1}\n', capture_output=True, env=env)
    assert result.returncode != 0
    assert b"cannot both read from stdin" in result.stderr
