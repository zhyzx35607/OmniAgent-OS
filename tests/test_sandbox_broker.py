import json
import shutil
import shutil
import sys
import threading

import pytest

from omniagent.sandbox_broker import (
    DecisionKind,
    ExecutionRequest,
    FilesystemCapability,
    LocalBackend,
    NetworkCapability,
    Policy,
    ProcessCapability,
    ReasonCode,
    ResourceLimits,
    SandboxBroker,
)


def policy(workspace, *, limits=None):
    return Policy(
        filesystem=(FilesystemCapability(str(workspace), read=True, write=True),),
        processes=(ProcessCapability(sys.executable),),
        network=(NetworkCapability("https", "example.org", (443,)),),
        limits=limits or ResourceLimits(wall_seconds=1, output_bytes=64),
    )


def request(workspace, *, command=None, paths=(), network=(), limits=None, run_id="run"):
    command = tuple(command or (sys.executable, "-c", "pass"))
    return ExecutionRequest(run_id, str(workspace), command, tuple(paths), tuple(network),
                            limits or ResourceLimits(wall_seconds=1, output_bytes=64))


def require_isolated_backend(workspace):
    if not shutil.which("bwrap"):
        pytest.skip("bubblewrap is not installed")
    probe = LocalBackend().execute(request(workspace))
    if probe.returncode != 0:
        pytest.skip(f"bubblewrap cannot isolate on this runner: {probe.stderr.strip()}")


def test_path_traversal_and_explicit_network_denials(tmp_path):
    broker = SandboxBroker(policy(tmp_path))
    escape = broker.execute(request(
        tmp_path, paths=(FilesystemCapability("../outside", read=True),)
    ))
    network = broker.execute(request(tmp_path, network=("https://example.org:444/",)))
    assert [record.reason_code for record in broker.decisions] == [
        ReasonCode.PATH_ESCAPE, ReasonCode.NETWORK_DESTINATION_DENIED]
    assert escape.returncode is None and network.returncode is None
    assert all(record.kind is DecisionKind.DENY for record in broker.decisions)


def test_resource_precedence_and_cancellation_are_audited(tmp_path):
    broker = SandboxBroker(policy(tmp_path))
    excessive = request(tmp_path, limits=ResourceLimits(wall_seconds=2, output_bytes=64))
    assert broker.execute(excessive).limited
    cancellation = threading.Event()
    cancellation.set()
    assert broker.execute(request(tmp_path), cancellation=cancellation).cancelled
    assert [record.reason_code for record in broker.decisions] == [
        ReasonCode.RESOURCE_LIMIT, ReasonCode.CANCELLED]


def test_allow_executes_only_in_workspace_and_returns_bounded_output(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    require_isolated_backend(workspace)
    broker = SandboxBroker(policy(workspace))
    outcome = broker.execute(request(workspace, command=(sys.executable, "-c",
                                                        "print('ok')")))
    assert outcome.returncode == 0 and outcome.stdout == "ok\n"
    assert broker.decisions[-1].kind is DecisionKind.ALLOW
    assert broker.decisions[-1].reason_code is ReasonCode.ALLOWED
    assert list(tmp_path.iterdir()) == [workspace]


def test_subprocess_cannot_read_host_file_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    require_isolated_backend(workspace)
    outside = tmp_path / "outside.txt"
    outside.write_text("host-secret-sentinel")
    broker = SandboxBroker(policy(workspace))
    result = broker.execute(request(workspace, command=(sys.executable, "-c",
                                f"import pathlib; p=pathlib.Path({str(outside)!r}); "
                                "print('blocked' if not p.exists() else p.read_text())")))
    assert result.returncode == 0
    assert "host-secret-sentinel" not in result.stdout


def test_policy_deny_precedes_process_start(tmp_path):
    broker = SandboxBroker(Policy())
    result = broker.execute(request(tmp_path))
    assert result.returncode is None
    assert broker.decisions[0].reason_code is ReasonCode.NO_POLICY


def test_directory_grant_and_audit_log_are_append_only(tmp_path):
    workspace = tmp_path / "workspace"
    (workspace / "nested").mkdir(parents=True)
    require_isolated_backend(workspace)
    log = tmp_path / "decisions.jsonl"
    configured = policy(workspace)
    broker = SandboxBroker(Policy(
        filesystem=(FilesystemCapability("nested", read=True),),
        processes=configured.processes, network=configured.network, limits=configured.limits,
    ), decision_log=log)
    allowed = request(workspace, paths=(FilesystemCapability("nested/file", read=True),))
    denied = request(workspace, paths=(FilesystemCapability("nested/file", write=True),),
                     run_id="denied")
    broker.execute(allowed)
    first = log.read_bytes()
    broker.execute(denied)
    second = log.read_bytes()
    assert second.startswith(first) and second.count(b"\n") == 2
    assert broker.decisions[0].kind is DecisionKind.ALLOW
    assert broker.decisions[1].reason_code is ReasonCode.CAPABILITY_DENIED


def test_running_process_cancellation_reaches_child(tmp_path):
    require_isolated_backend(tmp_path)
    broker = SandboxBroker(policy(tmp_path))
    cancellation = threading.Event()
    timer = threading.Timer(0.05, cancellation.set)
    timer.start()
    try:
        result = broker.execute(request(tmp_path, command=(sys.executable, "-c",
                                                           "import time; time.sleep(10)")),
                                cancellation=cancellation)
    finally:
        timer.cancel()
    assert result.cancelled
    assert broker.decisions[-1].reason_code is ReasonCode.CANCELLED


def test_timeout_and_output_limits_are_enforced(tmp_path):
    require_isolated_backend(tmp_path)
    broker = SandboxBroker(policy(tmp_path))
    timed_out = request(tmp_path, command=(sys.executable, "-c", "import time; time.sleep(3)"),
                        limits=ResourceLimits(wall_seconds=0.1, output_bytes=64))
    assert broker.execute(timed_out).limited
    noisy = request(tmp_path, command=(sys.executable, "-c", "print('x' * 1000)"))
    output = broker.execute(noisy)
    assert output.limited and len(output.stdout.encode()) <= 64
    assert [item.reason_code for item in broker.decisions[-2:]] == [
        ReasonCode.WALL_TIMEOUT, ReasonCode.OUTPUT_LIMIT]


def test_timeout_resource_limit_and_success_have_distinct_results(tmp_path):
    require_isolated_backend(tmp_path)
    broker = SandboxBroker(policy(tmp_path))
    timeout = broker.execute(request(tmp_path, command=(sys.executable, "-c",
        "import time; time.sleep(2)"), limits=ResourceLimits(wall_seconds=0.08, output_bytes=64)))
    capped = broker.execute(request(tmp_path, command=(sys.executable, "-c",
        "print('z' * 200)")))
    normal = broker.execute(request(tmp_path, command=(sys.executable, "-c", "print('ok')")))
    records = [json.loads(line) for line in broker.decision_jsonl().splitlines()]
    assert timeout.termination == "wall_timeout" and timeout.limited
    assert capped.termination == "output_limit" and capped.limited
    assert normal.returncode == 0 and normal.termination == "exited" and not normal.limited
    assert [record["reason_code"] for record in records] == [
        "wall_timeout", "output_limit", "allowed"]


def test_filesystem_byte_limit_terminates_and_is_audited(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    require_isolated_backend(workspace)
    configured = policy(workspace, limits=ResourceLimits(
        wall_seconds=1, filesystem_bytes=4096, output_bytes=64))
    broker = SandboxBroker(configured)
    result = broker.execute(request(workspace, command=(sys.executable, "-c",
        "from pathlib import Path; Path('large').write_bytes(b'x' * 8192)"),
        limits=ResourceLimits(wall_seconds=1, filesystem_bytes=1024, output_bytes=64)))
    assert result.limited and result.termination == "filesystem_limit"
    assert broker.decisions[-1].reason_code is ReasonCode.FILESYSTEM_LIMIT
    assert broker.decisions[-1].requested["limits"]["filesystem_bytes"] == 1024


def test_backend_reports_available_controls():
    capabilities = LocalBackend.capabilities()
    assert capabilities.backend and capabilities.detail
    assert capabilities.cpu_limit and capabilities.memory_limit


def test_backend_fails_closed_without_bubblewrap(tmp_path, monkeypatch):
    monkeypatch.setattr("omniagent.sandbox_broker.broker.shutil.which", lambda _: None)
    result = LocalBackend().execute(request(tmp_path))
    assert result.termination == "backend_unavailable"
    assert result.returncode == 127
