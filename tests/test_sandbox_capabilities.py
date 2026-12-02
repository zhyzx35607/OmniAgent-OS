import sys

from omniagent.policy import NetworkCapability
from omniagent.sandbox import (
    ExecutionRequest,
    ExecutionStatus,
    FilesystemGrant,
    LocalExecutionBackend,
    SandboxPolicy,
)


def test_capability_denials_are_audited_before_launch(tmp_path):
    python = sys.executable
    policy = SandboxPolicy(allow_subprocess=True, allowed_executables=(python,))
    backend = LocalExecutionBackend()
    traversal = backend.execute(
        ExecutionRequest((python, "-c", "pass"), str(tmp_path),
                         requested_paths=(FilesystemGrant("../escape", read=True),),
                         run_id="traversal"), policy
    )
    destination = backend.execute(
        ExecutionRequest((python, "-c", "pass"), str(tmp_path), run_id="egress",
                         network=(NetworkCapability("example.invalid", (443,)),)), policy
    )
    assert traversal.status == destination.status == ExecutionStatus.POLICY_DENIED
    for result, run_id in ((traversal, "traversal"), (destination, "egress")):
        assert all(event["run_id"] == run_id for event in result.audit_events)
        assert result.audit_events[-1]["event"] == "process_outcome"


def test_fixture_cli_results_and_audit_are_structured(tmp_path, monkeypatch):
    from omniagent.sandbox.cli import run_fixtures

    monkeypatch.chdir(tmp_path)
    results = run_fixtures()
    assert [item["run_id"] for item in results] == ["fixture-allowed", "fixture-denied"]
    assert results[1]["status"] == "policy_denied"
    assert results[1]["audit_events"][0]["reason"] == "network destination denied"


def test_policy_document_round_trip_has_typed_capabilities(tmp_path):
    executable = str(tmp_path / "tool")
    policy = SandboxPolicy.from_dict({
        "version": 1,
        "allow_subprocess": True,
        "allowed_executables": [executable],
        "allowed_network": [{"host": "example.invalid", "ports": [443]}],
        "memory_bytes": 1024,
        "cpu_seconds": 1,
    })
    assert policy.allowed_executables == (executable,)
    assert policy.allowed_network == (NetworkCapability("example.invalid", (443,)),)
