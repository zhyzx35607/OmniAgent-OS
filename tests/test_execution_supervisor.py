import os
import sys
import threading
import time

from omniagent.execution_supervisor import (
    CancellationToken,
    ExecutionRequest,
    LifecycleState,
    ResourceLimits,
    TerminationReason,
    execute,
)
from omniagent.execution_supervisor.cli import run_record


def py(code, **kwargs):
    return ExecutionRequest((sys.executable, "-c", code), **kwargs)


def test_success_nonzero_and_output_are_explicit():
    success = execute(py("print('ready')"))
    assert (success.state, success.reason, success.stdout.strip()) == (
        LifecycleState.SUCCEEDED, TerminationReason.EXITED, "ready"
    )
    failed = execute(py("raise SystemExit(7)"))
    assert failed.state == LifecycleState.FAILED
    assert failed.exit_code == 7
    limited = execute(py("import sys; sys.stdout.write('x' * 200000)",
                         limits=ResourceLimits(output_bytes=1024)))
    assert limited.reason == TerminationReason.OUTPUT_LIMIT
    assert limited.output_bytes <= 1024
    assert len(limited.stdout.encode()) <= 1024


def test_timeout_cancellation_and_descendant_cleanup():
    timed = execute(py("import time; time.sleep(5)", limits=ResourceLimits(
        wall_time_seconds=0.1, termination_grace_seconds=0.05
    )))
    assert timed.reason == TerminationReason.TIMEOUT
    assert timed.state == LifecycleState.TIMED_OUT

    token = CancellationToken()
    timer = threading.Timer(0.05, token.cancel)
    timer.start()
    cancelled = execute(py("import time; time.sleep(5)"), cancellation=token)
    timer.join()
    assert cancelled.reason == TerminationReason.CANCELLED

    if os.name == "posix":
        child = (
            "import subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(10)']); "
            "print(p.pid, flush=True); time.sleep(10)"
        )
        outcome = execute(py(child, limits=ResourceLimits(wall_time_seconds=2,
                                                          termination_grace_seconds=0.05)))
        child_pid = int(outcome.stdout.strip())
        for _ in range(30):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            # A killed orphan can remain briefly as a zombie until init reaps it.
            stat = open(f"/proc/{child_pid}/stat", encoding="utf-8").read()
            assert stat.split()[2] == "Z"


def test_versioned_cli_reports_bounded_deterministic_outcome():
    request = {"version": 1, "request_id": "smoke", "command": [sys.executable, "-c",
               "import sys; print('z' * 10000)"], "limits": {"output_bytes": 16}}
    first = run_record(request)
    second = run_record(request)
    for result in (first, second):
        outcome = result["outcome"]
        assert outcome["reason"] == "output_limit"
        assert outcome["output_bytes"] <= 16
        assert len(outcome["stdout"].encode()) <= 16
    assert first["outcome"]["state"] == second["outcome"]["state"]
