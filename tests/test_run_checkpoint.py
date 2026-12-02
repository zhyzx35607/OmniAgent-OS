import json
import os
import subprocess
import sys

import pytest

from omniagent.run_checkpoint import Checkpoint, CheckpointStore, RunTask, plan_restore


def sample_checkpoint():
    return Checkpoint(
        run_id="run-1",
        graph_fingerprint="graph-a",
        tasks=(
            RunTask("fetch", fingerprint="f1"),
            RunTask("parse", ("fetch",), fingerprint="f2"),
            RunTask("publish", ("parse",), fingerprint="f3"),
        ),
        completed_work=("fetch",),
        pending_dependencies={"parse": ("fetch",), "publish": ("parse",)},
        agent_state={"parse": {"offset": 12}},
    )


def test_store_restore_plan_migration_and_corruption(tmp_path):
    store = CheckpointStore(tmp_path / "store")
    digest = store.put(sample_checkpoint())
    restored = store.get(digest)
    for _ in range(2):
        decision = plan_restore(
            restored, run_id="run-1", graph_fingerprint="graph-a"
        )
        assert decision.to_dict() == {
            "accepted": True,
            "run_id": "run-1",
            "resume": ["parse"],
            "completed": ["fetch"],
            "diagnostics": [],
        }
    assert not plan_restore(
        restored, run_id="run-1", graph_fingerprint="graph-b"
    ).accepted

    old = restored.to_dict()
    old["schema_version"] = 0
    old.pop("completed_work")
    old.pop("pending_dependencies")
    old.pop("event_cursor")
    migrated = Checkpoint.from_dict(old)
    assert migrated.schema_version == 1 and migrated.completed_work == ()

    payload = tmp_path / "store" / f"{digest}.json"
    payload.write_bytes(payload.read_bytes() + b" ")
    with pytest.raises(ValueError, match="integrity digest mismatch"):
        store.get(digest)


def test_cli_validate_and_restore(tmp_path):
    document = tmp_path / "checkpoint.json"
    document.write_text(json.dumps(sample_checkpoint().to_dict()), encoding="utf-8")
    common = [sys.executable, "-m", "omniagent.run_checkpoint.cli"]
    environment = {**os.environ, "PYTHONPATH": "src"}
    validated = subprocess.run(
        [*common, "validate", str(document)], capture_output=True, text=True,
        check=True, env=environment,
    )
    assert json.loads(validated.stdout)["valid"] is True
    restored = subprocess.run(
        [*common, "restore", str(document), "--run-id", "run-1",
         "--graph-fingerprint", "graph-a"],
        capture_output=True, text=True, check=True, env=environment,
    )
    assert json.loads(restored.stdout)["resume"] == ["parse"]
