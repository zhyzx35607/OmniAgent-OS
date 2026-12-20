"""Behavioral coverage for durable handoff recovery and conflicts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omniagent.handoff_journal import Conflict, HandoffJournal, Manifest, replay

ROOT = Path(__file__).resolve().parents[1]


def prepare(journal, operation="op-1"):
    return journal.record(
        "prepare",
        operation_id=operation,
        task_id="task-1",
        from_agent="agent-a",
        to_agent="agent-b",
        expected_owner="agent-a",
        manifest=Manifest({"goal": "finish"}).to_dict(),
    )


def test_duplicate_delivery_interruption_and_exactly_one_committed_owner(tmp_path):
    path = tmp_path / "handoffs.jsonl"
    journal = HandoffJournal(path)
    prepare(journal)
    # Restart after prepare: ownership remains with sender until commit.
    assert replay(path).owners["task-1"] == "agent-a"
    restarted = HandoffJournal(path)
    restarted.record("accept", operation_id="op-1", task_id="task-1", agent_id="agent-b")
    restarted.record("accept", operation_id="op-1", task_id="task-1", agent_id="agent-b")
    restarted.record("commit", operation_id="op-1", task_id="task-1")
    restarted.record("commit", operation_id="op-1", task_id="task-1")
    restarted.record("accept", operation_id="op-1", task_id="task-1", agent_id="agent-b")
    state = replay(path)
    assert state.owners == {"task-1": "agent-b"}
    assert state.pending == {}
    assert state.sequence == 6


def test_stale_ownership_and_incomplete_commit_are_rejected(tmp_path):
    journal = HandoffJournal(tmp_path / "events.jsonl")
    with pytest.raises(Conflict, match="acceptance") as error:
        prepare(journal)
        journal.record("commit", operation_id="op-1", task_id="task-1")
    assert error.value.code == "not_accepted"
    with pytest.raises(Conflict) as stale:
        journal.record(
            "prepare",
            operation_id="op-2",
            task_id="task-1",
            from_agent="agent-c",
            to_agent="agent-d",
            expected_owner="agent-c",
            manifest=Manifest().to_dict(),
        )
    assert stale.value.code == "stale_owner"


def test_corrupt_record_and_manifest_bounds(tmp_path):
    path = tmp_path / "events.jsonl"
    journal = HandoffJournal(path)
    prepare(journal)
    path.write_text(path.read_text().replace('"agent-a"', '"agent-z"', 1))
    with pytest.raises(Conflict) as corrupt:
        replay(path)
    assert corrupt.value.code == "corrupt_journal"
    with pytest.raises(ValueError, match="byte limit"):
        Manifest("x" * 16_385)
    invalid_manifest = Manifest().to_dict()
    invalid_manifest["artifacts"] = None
    with pytest.raises(ValueError, match="artifact references must be an array"):
        Manifest.from_dict(invalid_manifest)


def test_cli_crash_restart_scenario(tmp_path):
    path = tmp_path / "cli.jsonl"
    commands = [
        [
            "prepare",
            "--operation-id",
            "stable-7",
            "--task-id",
            "job",
            "--from-agent",
            "a",
            "--to-agent",
            "b",
            "--expected-owner",
            "a",
            "--manifest",
            '{"inline":{"n":1}}',
        ],
        ["accept", "--operation-id", "stable-7", "--task-id", "job", "--agent-id", "b"],
        ["commit", "--operation-id", "stable-7", "--task-id", "job"],
    ]
    for command in commands:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "omniagent.handoff_journal.cli",
                "--journal",
                str(path),
                *command,
            ],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": "src"},
            check=True,
        )
        assert json.loads(result.stdout)["status"] == "ok"
    assert replay(path).owners == {"job": "b"}


def test_cli_rejects_non_object_artifact_as_json_error(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.handoff_journal.cli",
            "--journal",
            str(tmp_path / "invalid-artifact.jsonl"),
            "prepare",
            "--operation-id",
            "stable-8",
            "--task-id",
            "job",
            "--from-agent",
            "a",
            "--to-agent",
            "b",
            "--expected-owner",
            "a",
            "--artifact",
            "null",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src"},
        check=False,
    )

    assert result.returncode == 1
    assert result.stderr == ""
    response = json.loads(result.stdout)
    assert response["status"] == "error"
    assert response["error"]["code"] == "invalid_request"
    assert response["error"]["message"] == "artifact reference must be an object"


def _run_handoff_smoke(path: Path) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "PATH": str(path)}
    return subprocess.run(
        [sys.executable, "scripts/smoke_run_handoff.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )


def test_handoff_smoke_uses_source_module_when_console_script_is_missing(tmp_path):
    result = _run_handoff_smoke(tmp_path)

    assert result.returncode == 0, result.stderr
    assert "回退到源码模块" in result.stdout
    assert "-m omniagent.handoff_journal.cli" in result.stdout


def test_handoff_smoke_prefers_installed_console_script(tmp_path):
    executable = tmp_path / "omniagent-handoff"
    executable.write_text(
        f"#!{sys.executable}\n"
        "from omniagent.handoff_journal.cli import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)

    result = _run_handoff_smoke(tmp_path)

    assert result.returncode == 0, result.stderr
    assert f"已找到已安装的 omniagent-handoff 入口：{executable}" in result.stdout
    assert f"$ {executable} --journal" in result.stdout
