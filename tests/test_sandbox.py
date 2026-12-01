import os
import shutil
import sys
import time

import pytest

from omniagent.sandbox import (
    ExecutionStatus,
    SandboxProfile,
    SubprocessExecutor,
)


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
    slow_profile = SandboxProfile(str(tmp_path), timeout_seconds=3, output_bytes=32)
    slow = executor.execute(
        [sys.executable, "-c", child_script],
        profile=slow_profile,
    )
    assert slow.status == ExecutionStatus.TIMEOUT
    group = int(pid_file.read_text())
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("timed-out process group survived cleanup")
