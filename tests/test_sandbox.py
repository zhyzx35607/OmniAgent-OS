import asyncio
import os
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest

from omniagent.sandbox import (
    ExecutionRequest,
    ExecutionStatus,
    FailureCode,
    FilesystemAccessGuard,
    FilesystemGrant,
    LocalExecutionBackend,
    SandboxPolicy,
    SandboxProfile,
    SubprocessExecutor,
)


def _process_is_running(pid):
    """Ignore zombies, which still pass ``kill(pid, 0)`` but no longer run."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    if sys.platform == "linux":
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return stat.rpartition(")")[2].split(maxsplit=1)[0] != "Z"
    return True


def _require_bubblewrap(tmp_path):
    """Skip integration checks when this runner cannot create user namespaces."""
    if not shutil.which("bwrap"):
        pytest.skip("bubblewrap is not installed")
    probe = SubprocessExecutor().execute(
        (sys.executable, "-c", "pass"),
        profile=SandboxProfile(str(tmp_path), timeout_seconds=2),
    )
    if probe.status != ExecutionStatus.SUCCESS:
        pytest.skip(f"bubblewrap cannot create an isolated namespace: {probe.reason}")


def test_namespace_denies_host_filesystem_and_limits_process(tmp_path):
    if not shutil.which("bwrap"):
        pytest.skip("bubblewrap is not installed")
    executor = SubprocessExecutor()
    profile = SandboxProfile(str(tmp_path), timeout_seconds=3, output_bytes=32)
    probe = executor.execute([sys.executable, "-c", "pass"], profile=profile)
    if probe.status != ExecutionStatus.SUCCESS:
        pytest.skip(f"bubblewrap cannot create an isolated namespace: {probe.reason}")

    denied_profile = SandboxProfile(str(tmp_path), timeout_seconds=3, output_bytes=512)
    denied = executor.execute(
        [sys.executable, "-c", "open('/etc/passwd').read()"], profile=denied_profile
    )
    assert denied.status == ExecutionStatus.EXITED
    assert "No such file" in denied.stderr

    loud = executor.execute([sys.executable, "-c", "print('x' * 1000)"], profile=profile)
    assert loud.output_truncated
    assert len(loud.stdout.encode()) + len(loud.stderr.encode()) <= 32

    pid_file = tmp_path / "child.pid"
    child_script = (
        "import subprocess,time; "
        f"p=subprocess.Popen(['sleep','30']); open({str(pid_file)!r},'w').write(str(p.pid)); "
        "time.sleep(30)"
    )
    # Keep the child's PID host-visible; bubblewrap uses a separate PID namespace.
    slow_profile = SandboxProfile(
        str(tmp_path), timeout_seconds=3, output_bytes=32, require_isolation=False
    )
    slow = executor.execute(
        [sys.executable, "-c", child_script],
        profile=slow_profile,
    )
    assert slow.status == ExecutionStatus.TIMEOUT
    child_pid = int(pid_file.read_text())
    deadline = time.monotonic() + 1
    while _process_is_running(child_pid):
        if time.monotonic() >= deadline:
            raise AssertionError("timed-out child process survived cleanup")
        time.sleep(0.02)


def test_local_backend_denies_path_and_environment_and_bounds_output(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    policy = SandboxPolicy(
        allowed_paths=(FilesystemGrant(str(workspace), read=True),),
        environment=("PATH",), allow_subprocess=True, wall_clock_seconds=2,
        output_bytes=12,
    )
    backend = LocalExecutionBackend()
    traversal = backend.execute(
        ExecutionRequest((sys.executable, "-c", "pass"), str(workspace),
                         requested_paths=(FilesystemGrant(str(tmp_path), read=True),)), policy
    )
    assert traversal.failure_code == FailureCode.POLICY_DENIED
    environment = backend.execute(
        ExecutionRequest((sys.executable, "-c", "pass"), str(workspace),
                         environment=(("HOME", "/tmp"),)), policy
    )
    assert environment.failure_code == FailureCode.POLICY_DENIED
    output = backend.execute(
        ExecutionRequest((sys.executable, "-c", "print('x' * 100)"), str(workspace)), policy
    )
    assert output.failure_code == FailureCode.OUTPUT_LIMIT
    assert output.resource_usage["output_bytes"] <= policy.output_bytes


def test_policy_version_and_filesystem_symlink_guard(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "escape").symlink_to(outside, target_is_directory=True)
    guard = FilesystemAccessGuard(workspace)
    with pytest.raises(PermissionError):
        guard.resolve("escape/secret")
    with pytest.raises(ValueError):
        SandboxPolicy.from_dict({"version": 2})


def test_subprocess_timeout_kills_process_group(tmp_path):
    pid_file = tmp_path / "child.pid"
    command = (
        sys.executable,
        "-c",
        "import subprocess,time; "
        f"child=subprocess.Popen(['sleep','30']); "
        f"open({str(pid_file)!r},'w').write(str(child.pid)); time.sleep(30)",
    )
    profile = SandboxProfile(
        str(tmp_path), timeout_seconds=1.0, output_bytes=128, require_isolation=False
    )
    outcome = SubprocessExecutor().execute(command, profile=profile)
    assert outcome.status == ExecutionStatus.TIMEOUT
    child_pid = int(pid_file.read_text())
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("timed-out child process survived cleanup")


def test_subprocess_output_limit_terminates_and_reports_usage(tmp_path):
    profile = SandboxProfile(
        str(tmp_path), timeout_seconds=3, output_bytes=32, require_isolation=False
    )
    result = SubprocessExecutor().execute(
        (sys.executable, "-c", "import time; print('x' * 100000, flush=True); time.sleep(30)"),
        profile=profile,
    )
    assert result.status == ExecutionStatus.RESOURCE_EXHAUSTED
    assert result.termination_reason == "output limit exceeded"
    assert result.resource_usage["output_bytes"] <= 32
    assert result.output_truncated


def test_concurrent_runs_have_execution_scoped_usage(tmp_path):
    profile = SandboxProfile(str(tmp_path), timeout_seconds=8, require_isolation=False)
    commands = [
        (sys.executable, "-c", "x=0\nwhile x < 5000000: x += 1"),
        (sys.executable, "-c", "x=0\nwhile x < 500000: x += 1"),
    ]
    results = [None, None]
    threads = [
        threading.Thread(
            target=lambda i=i: results.__setitem__(
                i, SubprocessExecutor().execute(commands[i], profile=profile)
            )
        )
        for i in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(result.status == ExecutionStatus.SUCCESS for result in results)
    assert results[0].resource_usage["cpu_ns"] > results[1].resource_usage["cpu_ns"] * 1.5


def test_cpu_limit_is_enforced(tmp_path):
    profile = SandboxProfile(
        str(tmp_path), timeout_seconds=10, cpu_seconds=2, require_isolation=False
    )
    result = SubprocessExecutor().execute(
        (sys.executable, "-c", "x=0\nwhile True: x += 1"), profile=profile
    )
    assert result.status == ExecutionStatus.RESOURCE_EXHAUSTED
    assert result.reason == "resource limit exceeded"
    assert result.resource_usage["cpu_ns"] >= 1_900_000_000


def test_subprocess_deadline_kills_descendant_after_parent_exits(tmp_path):
    pid_file = tmp_path / "orphan.pid"
    command = (
        sys.executable,
        "-c",
        "import subprocess; "
        f"child=subprocess.Popen(['sleep','30']); "
        f"open({str(pid_file)!r},'w').write(str(child.pid))",
    )
    profile = SandboxProfile(
        str(tmp_path), timeout_seconds=1.0, output_bytes=32, require_isolation=False
    )
    result = SubprocessExecutor().execute(command, profile=profile)
    assert result.status == ExecutionStatus.TIMEOUT
    child_pid = int(pid_file.read_text())
    deadline = time.monotonic() + 1
    while _process_is_running(child_pid):
        if time.monotonic() >= deadline:
            raise AssertionError("descendant holding output pipes survived deadline")
        time.sleep(0.02)


def test_local_backend_cannot_read_file_outside_filesystem_grants(tmp_path):
    _require_bubblewrap(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("host-secret-sentinel")
    policy = SandboxPolicy(
        allowed_paths=(FilesystemGrant(str(workspace), read=True),),
        allow_subprocess=True,
        wall_clock_seconds=2,
    )
    request = ExecutionRequest(
        (sys.executable, "-c", f"print(open({str(outside)!r}).read())"), str(workspace)
    )
    result = LocalExecutionBackend().execute(request, policy)
    assert result.status == ExecutionStatus.EXITED, result.reason
    assert "host-secret-sentinel" not in result.stdout


def test_local_backend_deadline_and_cancellation(tmp_path):
    _require_bubblewrap(tmp_path)
    policy = SandboxPolicy(allow_subprocess=True, wall_clock_seconds=0.1, output_bytes=16)
    backend = LocalExecutionBackend()
    timed = backend.execute(
        ExecutionRequest((sys.executable, "-c", "import time; time.sleep(2)"), str(tmp_path)),
        policy,
    )
    assert timed.failure_code == FailureCode.TIMEOUT

    event = threading.Event()
    event.set()
    cancelled = backend.execute(
        ExecutionRequest((sys.executable, "-c", "import time; time.sleep(2)"), str(tmp_path)),
        SandboxPolicy(allow_subprocess=True, wall_clock_seconds=2), cancellation=event,
    )
    assert cancelled.failure_code == FailureCode.CANCELLED


def test_local_backend_async_entrypoint(tmp_path):
    async def run():
        policy = SandboxPolicy(allow_subprocess=True, wall_clock_seconds=2)
        request = ExecutionRequest((sys.executable, "-c", "print('async-ok')"), str(tmp_path))
        return await LocalExecutionBackend().execute_async(request, policy)

    _require_bubblewrap(tmp_path)
    result = asyncio.run(run())
    assert result.status == ExecutionStatus.SUCCESS
    assert result.stdout == "async-ok\n"
