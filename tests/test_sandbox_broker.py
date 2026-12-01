import sys
import threading

from omniagent.sandbox_broker import (
    DecisionKind,
    ExecutionRequest,
    FilesystemCapability,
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
    broker = SandboxBroker(policy(workspace))
    outcome = broker.execute(request(workspace, command=(sys.executable, "-c",
                                                        "print('ok')")))
    assert outcome.returncode == 0 and outcome.stdout == "ok\n"
    assert broker.decisions[-1].kind is DecisionKind.ALLOW
    assert broker.decisions[-1].reason_code is ReasonCode.ALLOWED
    assert list(tmp_path.iterdir()) == [workspace]


def test_policy_deny_precedes_process_start(tmp_path):
    broker = SandboxBroker(Policy())
    result = broker.execute(request(tmp_path))
    assert result.returncode is None
    assert broker.decisions[0].reason_code is ReasonCode.NO_POLICY
