import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from omniagent.capability_sandbox.policy import (
    Capability,
    CapabilityKind,
    Policy,
    PolicyRule,
)
from omniagent.capability_sandbox.process import ProcessLimits, SubprocessRunner


def _policy(allowed: bool, *, workspace_access: bool = False) -> Policy:
    executable = SubprocessRunner.resolve_executable(sys.executable)
    rules = [
        PolicyRule(
            id="python-execute",
            effect="allow" if allowed else "deny",
            capability=Capability(
                kind=CapabilityKind.PROCESS,
                resource=executable,
                operations=("execute",),
            ),
        ),
    ]
    if workspace_access:
        rules.extend(
            PolicyRule(
                id=f"workspace-{action}",
                effect="allow",
                capability=Capability(
                    kind=CapabilityKind.FILESYSTEM,
                    resource="workspace",
                    operations=(action,),
                ),
            )
            for action in ("read", "write")
        )
    return Policy(rules=tuple(rules))


def _require_bubblewrap_isolation(tmp_path: Path) -> None:
    if not shutil.which("bwrap"):
        pytest.skip("bubblewrap is not installed")
    runner = SubprocessRunner(_policy(True), cwd_root=tmp_path)
    probe = runner.run([sys.executable, "-c", "print('isolated')"])
    if probe.returncode != 0:
        pytest.skip(f"bubblewrap cannot isolate on this runner: {probe.output_text.strip()}")


def test_approved_process_runs_in_bubblewrap_and_records_trace(tmp_path: Path) -> None:
    _require_bubblewrap_isolation(tmp_path)
    runner = SubprocessRunner(_policy(True), cwd_root=tmp_path)

    result = runner.run(
        [
            sys.executable,
            "-c",
            "import pathlib; print('sandboxed'); print(pathlib.Path('/bin/sh').exists())",
        ],
        invocation_id="run-allowed",
    )

    assert result.allowed is True
    assert result.isolated is True
    assert result.returncode == 0
    assert result.output_text.splitlines() == ["sandboxed", "False"]
    assert result.execution_record.outcome == "succeeded"
    assert result.execution_record.invocation_id == "run-allowed"
    assert result.to_dict()["execution_record"]["decision"]["allowed"] is True


def test_isolated_process_sees_only_explicit_read_only_data_root(tmp_path: Path) -> None:
    _require_bubblewrap_isolation(tmp_path)
    workspace = tmp_path / "workspace"
    data_root = tmp_path / "data"
    workspace.mkdir()
    data_root.mkdir()
    (data_root / "input.txt").write_text("provided", encoding="utf-8")
    runner = SubprocessRunner(
        _policy(True), cwd_root=workspace, read_only_roots=(data_root,)
    )
    code = (
        "from pathlib import Path; p=Path('"
        + str(data_root / "input.txt")
        + "'); print(p.read_text()); "
        "\ntry: p.write_text('changed')\nexcept OSError: print('readonly')\n"
    )

    result = runner.run([sys.executable, "-c", code])

    assert result.returncode == 0
    assert result.output_text.splitlines() == ["provided", "readonly"]
    assert (data_root / "input.txt").read_text(encoding="utf-8") == "provided"


def test_unapproved_process_returns_denial_without_execution(tmp_path: Path) -> None:
    runner = SubprocessRunner(Policy(), cwd_root=tmp_path)

    result = runner.run([sys.executable, "-c", "raise SystemExit(99)"])

    assert result.allowed is False
    assert result.returncode is None
    assert result.output == b""
    assert result.execution_record.outcome == "denied"


def test_process_grant_alone_cannot_read_or_modify_host_workspace(tmp_path: Path) -> None:
    _require_bubblewrap_isolation(tmp_path)
    marker = tmp_path / "marker.txt"
    marker.write_text("host value", encoding="utf-8")
    runner = SubprocessRunner(_policy(True), cwd_root=tmp_path)
    code = (
        "from pathlib import Path\n"
        "print(Path('marker.txt').exists())\n"
        "try:\n"
        " Path('marker.txt').write_text('changed')\n"
        "except OSError:\n"
        " print('blocked')\n"
    )

    result = runner.run([sys.executable, "-c", code])

    assert result.returncode == 0
    assert result.output_text.splitlines() == ["False", "blocked"]
    assert marker.read_text(encoding="utf-8") == "host value"
    assert result.filesystem_decisions["read"]["allowed"] is False
    assert result.filesystem_decisions["write"]["allowed"] is False


def test_explicit_workspace_read_and_write_grants_allow_host_modification(
    tmp_path: Path,
) -> None:
    _require_bubblewrap_isolation(tmp_path)
    marker = tmp_path / "marker.txt"
    marker.write_text("host value", encoding="utf-8")
    runner = SubprocessRunner(_policy(True, workspace_access=True), cwd_root=tmp_path)

    result = runner.run(
        [sys.executable, "-c", "from pathlib import Path; Path('marker.txt').write_text('changed')"]
    )

    assert result.returncode == 0
    assert marker.read_text(encoding="utf-8") == "changed"
    assert result.filesystem_decisions["read"]["allowed"] is True
    assert result.filesystem_decisions["write"]["allowed"] is True


def test_output_limit_terminates_process_and_caps_captured_bytes(tmp_path: Path) -> None:
    _require_bubblewrap_isolation(tmp_path)
    runner = SubprocessRunner(
        _policy(True),
        cwd_root=tmp_path,
        limits=ProcessLimits(timeout_seconds=5, output_bytes=2048),
    )

    result = runner.run(
        [sys.executable, "-c", "import os; os.write(1, b'x' * 1000000)"]
    )

    assert result.output_limited is True
    assert result.output_bytes_seen > 2048
    assert len(result.output) == 2048
    assert result.execution_record.outcome == "failed"


def test_timeout_kills_the_process_group_and_its_children(tmp_path: Path) -> None:
    # Disable namespace isolation here so the child PID written by the command
    # is directly observable from the test process. The production default is
    # isolated; this case targets the runner's process-tree cleanup primitive.
    runner = SubprocessRunner(
        _policy(True, workspace_access=True),
        cwd_root=tmp_path,
        limits=ProcessLimits(timeout_seconds=0.25, output_bytes=2048),
        isolate=False,
    )
    code = (
        "import pathlib, subprocess, sys, time; "
        "child=subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "pathlib.Path('child.pid').write_text(str(child.pid)); "
        "time.sleep(30)"
    )

    result = runner.run([sys.executable, "-c", code])

    assert result.timed_out is True
    assert result.execution_record.outcome == "timed_out"
    child_pid = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        # Some minimal container init processes leave a reaped zombie visible;
        # such a process is no longer executing and is safe to treat as dead.
        stat_path = Path(f"/proc/{child_pid}/stat")
        assert stat_path.exists()
        assert stat_path.read_text().split(")", 1)[1].split()[0] == "Z"


def test_workspace_escape_is_rejected_before_process_creation(tmp_path: Path) -> None:
    runner = SubprocessRunner(_policy(True), cwd_root=tmp_path)

    with pytest.raises(PermissionError):
        runner.run([sys.executable, "-c", "pass"], cwd="../")
