import json

import pytest

from omniagent.checkpoints import Checkpoint, CheckpointStore, TaskCheckpoint, plan_recovery
from omniagent.checkpoints.core import FORMAT_VERSION, graph_fingerprint, task_fingerprint
from omniagent.cli import main
from omniagent.orchestration import OrchestrationPlan, TaskSpec


def interrupted_plan():
    return OrchestrationPlan(1, "run", (
        TaskSpec("a", "agent", input={"x": 1}),
        TaskSpec("b", "agent", ("a",), {"x": 2}),
        TaskSpec("c", "agent", ("b",), {"x": 3}),
    ))


def test_store_deduplicates_and_recovery_invalidates_descendants(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(FORMAT_VERSION, plan.run_id, graph_fingerprint(plan), (
        TaskCheckpoint("a", "succeeded", task_fingerprint(plan.tasks[0]), (),
                       ("artifact://a/result",)),
        TaskCheckpoint("b", "succeeded", task_fingerprint(plan.tasks[1]), ("a",)),
        TaskCheckpoint("c", "pending", task_fingerprint(plan.tasks[2]), ("b",)),
    ))
    store = CheckpointStore(tmp_path)
    digest = store.put(checkpoint)
    assert store.put(checkpoint) == digest
    assert store.get(digest) == checkpoint

    changed = OrchestrationPlan(1, "run", (plan.tasks[0], plan.tasks[1],
                                             TaskSpec("c", "new-agent", ("b",), {"x": 3})))
    recovery = plan_recovery(checkpoint, changed)
    assert recovery.resumable == ("a", "b")
    assert recovery.invalidated == ("c",)
    assert recovery.incompatible == ()


def test_store_rejects_corruption_and_unsupported_version(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(FORMAT_VERSION, plan.run_id, graph_fingerprint(plan), (
        TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),
    ))
    store = CheckpointStore(tmp_path)
    digest = store.put(checkpoint)
    document = json.loads((tmp_path / f"{digest}.json").read_text())
    document["format_version"] = FORMAT_VERSION + 1
    (tmp_path / f"{digest}.json").write_text(json.dumps(document))
    with pytest.raises(ValueError, match="content hash mismatch"):
        store.get(digest)

    with pytest.raises(ValueError, match="unsupported checkpoint format version"):
        Checkpoint.from_dict({**checkpoint.to_dict(), "format_version": FORMAT_VERSION + 1})


def test_checkpoint_cli_creates_inspectable_synthetic_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["omniagent", "checkpoint", "create", "--store",
                                     str(tmp_path)])
    main()
    digest = json.loads(capsys.readouterr().out)["digest"]
    checkpoint = CheckpointStore(tmp_path).get(digest)
    assert checkpoint.run_id == "synthetic-recovery"
    assert [task.state for task in checkpoint.tasks] == ["succeeded", "pending", "pending"]


def test_recovery_requires_valid_dependency_outputs_and_artifacts():
    plan = interrupted_plan()
    checkpoint = Checkpoint(FORMAT_VERSION, plan.run_id, graph_fingerprint(plan), (
        TaskCheckpoint("a", "succeeded", task_fingerprint(plan.tasks[0]), (),
                       ("artifact://a/result",)),
        TaskCheckpoint("b", "succeeded", task_fingerprint(plan.tasks[1]), ("a",)),
        TaskCheckpoint("c", "succeeded", task_fingerprint(plan.tasks[2]), ("b",)),
    ))
    recovery = plan_recovery(checkpoint, plan, available_artifacts=set())
    assert recovery.reusable == ()
    assert recovery.rerunnable == ("a", "b", "c")
    assert recovery.blocked == ()
    assert recovery.reasons["a"] == "artifact_missing"
    assert recovery.reasons["b"] == "task_or_dependency_changed"


def test_store_enforces_payload_bound(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(FORMAT_VERSION, plan.run_id, graph_fingerprint(plan), (
        TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),
    ))
    with pytest.raises(ValueError, match="size limit"):
        CheckpointStore(tmp_path, max_payload_bytes=8).put(checkpoint)
