import sys
import time

from omniagent.sandbox_quota import SandboxPolicy, TerminationReason, run_command, run_json


def policy(**overrides):
    values = {
        "cpu_time_ms": 3000,
        "memory_bytes": 256 * 1024 * 1024,
        "output_bytes": 128,
        "wall_time_ms": 2000,
    }
    values.update(overrides)
    return SandboxPolicy(**values)


def test_exit_and_bounded_output():
    result = run_command([sys.executable, "-c", "print('ok'); raise SystemExit(7)"], policy())
    assert result.termination_reason is TerminationReason.EXITED
    assert result.exit_code == 7
    assert result.stdout == "ok\n"
    assert result.resources["wall_time_ms"] >= 0


def test_output_overflow_is_capped():
    result = run_command([sys.executable, "-c", "print('x' * 10000)"], policy(output_bytes=32))
    assert result.termination_reason is TerminationReason.OUTPUT_LIMIT
    assert result.resources["output_bytes"] <= 32
    assert result.stdout_truncated


def test_timeout_kills_child_process_group(tmp_path):
    marker = tmp_path / "child-finished"
    child_code = f"import time; time.sleep(0.8); open({str(marker)!r}, 'w').close()"
    command = [
        sys.executable,
        "-c",
        "import subprocess,sys,time; "
        "subprocess.Popen([sys.executable,'-c',sys.argv[1]]); time.sleep(5)",
        child_code,
    ]
    result = run_command(command, policy(wall_time_ms=150))
    assert result.termination_reason is TerminationReason.TIMEOUT
    time.sleep(0.9)
    assert not marker.exists()


def test_launch_failure_and_versioned_json():
    failed = run_command(["/no/such/omniagent-tool"], policy())
    assert failed.termination_reason is TerminationReason.LAUNCH_FAILURE
    result = run_json(
        {
            "version": 1,
            "policy": policy().to_dict(),
            "command": [sys.executable, "-c", "print('json')"],
        }
    )
    assert result["version"] == 1
    assert result["policy"]["wall_time_ms"] == 2000
    assert result["termination_reason"] == "exited"
    assert "cpu_time_ms" in result["resources"]
