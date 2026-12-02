"""Behavioral coverage for durable handoff recovery and conflicts."""

import json
import os
import subprocess
import sys

import pytest

from omniagent.handoff_journal import Conflict, HandoffJournal, Manifest, replay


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
    state = replay(path)
    assert state.owners == {"task-1": "agent-b"}
    assert state.pending == {}
    assert state.sequence == 5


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
