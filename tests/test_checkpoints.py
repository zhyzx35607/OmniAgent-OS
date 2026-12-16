import json

import pytest

from omniagent.checkpoints import (
    Checkpoint,
    CheckpointStore,
    RestoreCoordinator,
    TaskCheckpoint,
    plan_recovery,
)
from omniagent.checkpoints.core import FORMAT_VERSION, graph_fingerprint, task_fingerprint
from omniagent.cli import main
from omniagent.orchestration import OrchestrationPlan, TaskSpec


def interrupted_plan():
    return OrchestrationPlan(
        1,
        "run",
        (
            TaskSpec("a", "agent", input={"x": 1}),
            TaskSpec("b", "agent", ("a",), {"x": 2}),
            TaskSpec("c", "agent", ("b",), {"x": 3}),
        ),
    )


def test_store_deduplicates_and_recovery_invalidates_descendants(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (
            TaskCheckpoint(
                "a", "succeeded", task_fingerprint(plan.tasks[0]), (), ("artifact://a/result",)
            ),
            TaskCheckpoint("b", "succeeded", task_fingerprint(plan.tasks[1]), ("a",)),
            TaskCheckpoint("c", "pending", task_fingerprint(plan.tasks[2]), ("b",)),
        ),
        state={"outputs": {"a": {"result": 1}}},
        pending_work=("b", "c"),
        budget_counters={"tokens": 2, "cost": 1},
    )
    store = CheckpointStore(tmp_path)
    digest = store.put(checkpoint)
    assert store.put(checkpoint) == digest
    assert store.get(digest) == checkpoint

    changed = OrchestrationPlan(
        1, "run", (plan.tasks[0], plan.tasks[1], TaskSpec("c", "new-agent", ("b",), {"x": 3}))
    )
    recovery = plan_recovery(checkpoint, changed)
    assert recovery.resumable == ("a", "b")
    assert recovery.invalidated == ("c",)
    assert recovery.incompatible == ()


def test_store_rejects_corruption_and_unsupported_version(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
    )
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
    monkeypatch.setattr("sys.argv", ["omniagent", "checkpoint", "create", "--store", str(tmp_path)])
    main()
    digest = json.loads(capsys.readouterr().out)["digest"]
    checkpoint = CheckpointStore(tmp_path).get(digest)
    assert checkpoint.run_id == "synthetic-recovery"
    assert [task.state for task in checkpoint.tasks] == ["succeeded", "pending", "pending"]


def test_cli_checkpoint_validation_is_bounded_and_machine_readable(tmp_path, monkeypatch, capsys):
    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        tuple(
            TaskCheckpoint(t.task_id, "succeeded" if t.task_id == "a" else "pending",
                           task_fingerprint(t), tuple(t.depends_on))
            for t in plan.tasks
        ),
        pending_work=("b", "c"),
    )
    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps(checkpoint.to_dict()))
    monkeypatch.setattr("sys.argv", ["omniagent", "checkpoint", "validate", str(valid)])
    main()
    assert json.loads(capsys.readouterr().out) == {
        "valid": True, "run_id": "run", "format_version": FORMAT_VERSION
    }
    damaged = tmp_path / "damaged.json"
    damaged.write_text(json.dumps({**checkpoint.to_dict(), "run_id": ""}))
    monkeypatch.setattr("sys.argv", ["omniagent", "checkpoint", "validate", str(damaged)])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False


def test_recovery_requires_valid_dependency_outputs_and_artifacts():
    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (
            TaskCheckpoint(
                "a", "succeeded", task_fingerprint(plan.tasks[0]), (), ("artifact://a/result",)
            ),
            TaskCheckpoint("b", "succeeded", task_fingerprint(plan.tasks[1]), ("a",)),
            TaskCheckpoint("c", "succeeded", task_fingerprint(plan.tasks[2]), ("b",)),
        ),
    )
    recovery = plan_recovery(checkpoint, plan, available_artifacts=set())
    assert recovery.reusable == ()
    assert recovery.rerunnable == ("a", "b", "c")
    assert recovery.blocked == ()
    assert recovery.reasons["a"] == "artifact_missing"
    assert recovery.reasons["b"] == "task_or_dependency_changed"


def test_store_enforces_payload_bound(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
    )
    with pytest.raises(ValueError, match="size limit"):
        CheckpointStore(tmp_path, max_payload_bytes=8).put(checkpoint)


def test_restore_reconciles_committed_events_without_rerunning(tmp_path):
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    ledger = EventLedger(tmp_path / "events.sqlite", tmp_path / "events.jsonl")
    ledger.append(
        "run", "task.completed", 0,
        {"task_id": "a", "output": {"x": 1}, "tokens": 2, "tokens_count": 2,
         "token_count": 2, "access_token": "credential-secret", "cost": 1},
    )
    stored_event = ledger.events("run")[0]
    assert stored_event.payload["tokens"] == 2
    assert stored_event.payload["tokens_count"] == 2
    assert stored_event.payload["token_count"] == 2
    assert stored_event.payload["access_token"] == "[已脱敏]"
    logged_event = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8"))
    assert logged_event["payload"] == stored_event.payload
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (
            TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),
            TaskCheckpoint("b", "pending", task_fingerprint(plan.tasks[1]), ("a",)),
            TaskCheckpoint("c", "pending", task_fingerprint(plan.tasks[2]), ("b",)),
        ),
        state={"outputs": {"a": {"result": 1}}},
        pending_work=("b", "c"),
        budget_counters={"tokens": 0, "cost": 0},
    )
    store = CheckpointStore(tmp_path / "checkpoints")
    digest = store.put(checkpoint)
    result = RestoreCoordinator(store, ledger).restore(digest, plan)
    assert "a" in result.recovery.resumable
    assert result.state["outputs"]["a"] == {"x": 1}
    assert result.state["pending_work"] == ["b", "c"]
    assert result.state["budget_counters"] == {"tokens": 2, "cost": 1}


def test_restore_cli_resumes_partial_graph_deterministically(tmp_path, monkeypatch, capsys):
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (
            TaskCheckpoint("a", "succeeded", task_fingerprint(plan.tasks[0]), (),
                           ("artifact://a/result",)),
            TaskCheckpoint("b", "pending", task_fingerprint(plan.tasks[1]), ("a",)),
            TaskCheckpoint("c", "pending", task_fingerprint(plan.tasks[2]), ("b",)),
        ),
        state={"outputs": {"a": {"result": 1}}},
        pending_work=("b", "c"),
    )
    store = CheckpointStore(tmp_path / "store")
    digest = store.put(checkpoint)
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps({
        "version": plan.version,
        "run_id": plan.run_id,
        "tasks": [
            {"task_id": task.task_id, "agent": task.agent, "input": task.input,
             "depends_on": list(task.depends_on)} for task in plan.tasks
        ],
    }))
    events = tmp_path / "events.sqlite"
    EventLedger(events)
    monkeypatch.setattr("sys.argv", ["omniagent", "checkpoint", "recover", digest,
                                      "--store", str(tmp_path / "store"), "--plan", str(plan_file),
                                      "--events", str(events)])
    main()
    first = capsys.readouterr().out
    main()
    second = capsys.readouterr().out
    assert first == second
    recovery = json.loads(first)["recovery"]
    assert recovery["reusable"] == ["a"]
    assert recovery["rerunnable"] == ["b", "c"]


def test_restore_replays_post_checkpoint_tool_result_without_dispatch(tmp_path):
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    ledger = EventLedger(tmp_path / "events.sqlite")
    ledger.append(
        "run",
        "tool.completed",
        1,
        {"idempotency_key": "charge:1", "result": {"receipt": "r-1"}},
    )
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        tuple(
            TaskCheckpoint(t.task_id, "pending", task_fingerprint(t), t.depends_on)
            for t in plan.tasks
        ),
        tool_outcomes={"charge:0": {"receipt": "r-0"}},
    )
    store = CheckpointStore(tmp_path / "checkpoints")
    digest = store.put(checkpoint)
    restored = RestoreCoordinator(store, ledger).restore(digest, plan)
    assert restored.state["tool_outcomes"] == {
        "charge:0": {"receipt": "r-0"},
        "charge:1": {"receipt": "r-1"},
    }
    assert restored.replayed_events == 1
    assert "a" in restored.recovery.rerunnable


def test_crash_restart_reuses_committed_tool_effect_and_replays_only_after_cursor(tmp_path):
    """A durable tool result after the snapshot is restored without dispatching it again."""
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    ledger = EventLedger(tmp_path / "events.sqlite")
    effects = []

    def commit_tool(key):
        effects.append(key)
        ledger.append(
            "run", "tool.completed", 0, {"idempotency_key": key, "result": {"receipt": "r-1"}}
        )

    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        tuple(
            TaskCheckpoint(t.task_id, "pending", task_fingerprint(t), t.depends_on)
            for t in plan.tasks
        ),
        state={"outputs": {}},
        pending_work=("a", "b", "c"),
        budget_counters={"tokens": 0, "cost": 0},
    )
    store = CheckpointStore(tmp_path / "checkpoints")
    digest = store.put(checkpoint)
    commit_tool("charge:1")  # effect committed, process fails before recording local state

    restored = RestoreCoordinator(store, ledger).restore(digest, plan)
    assert restored.state["tool_outcomes"]["charge:1"] == {"receipt": "r-1"}
    assert restored.replayed_events == 1
    assert restored.recovery.rerunnable == ("a", "b", "c")
    # Recovery consumes the committed outcome; it never calls commit_tool for that key.
    assert effects == ["charge:1"]


def test_resume_skips_committed_work_and_produces_deterministic_result(tmp_path):
    from omniagent.checkpoints import RestoreCoordinator
    from omniagent.orchestration import AgentResult
    from omniagent.trace import EventLedger

    def scenario(root):
        plan = interrupted_plan()
        ledger = EventLedger(root / "events.sqlite")
        store = CheckpointStore(root / "checkpoints")
        effects = []

        def agent(inputs, dependencies):
            effects.append(inputs["x"])
            return AgentResult(True, {"value": inputs["x"]})

        # Model a worker crash after a side effect and its committed completion event.
        ledger.append("run", "task.completed", 0,
                      {"task_id": "a", "output": {"value": 1}, "tokens": 1, "cost": 0})
        checkpoint = Checkpoint(
            FORMAT_VERSION, plan.run_id, graph_fingerprint(plan),
            tuple(TaskCheckpoint(t.task_id, "pending", task_fingerprint(t), t.depends_on)
                  for t in plan.tasks),
            state={"outputs": {}}, pending_work=("a", "b", "c"),
            budget_counters={"tokens": 0, "cost": 0},
        )
        digest = store.put(checkpoint)
        result = RestoreCoordinator(store, ledger).resume(
            digest, plan, {"agent": agent}
        )
        return result, effects

    first, effects1 = scenario(tmp_path / "first")
    second, effects2 = scenario(tmp_path / "second")
    for result in (first, second):
        result.pop("events")
        result.pop("replayed_events")
    assert first == second
    assert effects1 == effects2 == [2, 3]
    assert first["outputs"] == {"a": {"value": 1}, "b": {"value": 2}, "c": {"value": 3}}


def test_checkpoint_v2_migrates_without_losing_payload(tmp_path):
    plan = interrupted_plan()
    task = TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ())
    v2 = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (task,),
        state={"outputs": {"a": {}}},
        pending_work=("a",),
        budget_counters={"tokens": 3},
    ).to_dict()
    v2["format_version"] = 2
    v2.pop("tool_outcomes")
    v2.pop("causal_frontier")
    v2.pop("causal_event_count")
    v2.pop("causal_digest")
    v2["tasks"][0]["dependencies"] = []
    v2["tasks"][0]["artifact_refs"] = []
    migrated = Checkpoint.from_dict(v2)
    assert migrated.format_version == FORMAT_VERSION
    assert migrated.state == {"outputs": {"a": {}}}
    assert migrated.pending_work == ("a",)
    assert migrated.budget_counters == {"tokens": 3}
    assert migrated.tool_outcomes is None


def test_restore_rejects_stale_cursor_and_run_mismatch(tmp_path):
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
        event_cursor=2,
    )
    store = CheckpointStore(tmp_path / "checkpoints")
    digest = store.put(checkpoint)
    ledger = EventLedger(tmp_path / "events.sqlite")
    with pytest.raises(ValueError, match="stale checkpoint event cursor"):
        RestoreCoordinator(store, ledger).restore(digest, plan)
    with pytest.raises(ValueError, match="run identity mismatch"):
        RestoreCoordinator(store, ledger).restore(digest, OrchestrationPlan(1, "other", plan.tasks))


def test_restore_rejects_plan_mismatch_and_checkpoint_damage(tmp_path):
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    store = CheckpointStore(tmp_path / "checkpoints")
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
    )
    digest = store.put(checkpoint)
    with pytest.raises(ValueError, match="plan fingerprint mismatch"):
        changed = OrchestrationPlan(1, "run", (TaskSpec("a", "changed"),))
        RestoreCoordinator(store, EventLedger(tmp_path / "events.sqlite")).restore(digest, changed)

    path = tmp_path / "checkpoints" / f"{digest}.json"
    path.write_bytes(path.read_bytes()[:-3])
    with pytest.raises(ValueError, match="content hash mismatch"):
        store.get(digest)


def test_store_rejects_truncated_and_unsupported_schema(tmp_path):
    plan = interrupted_plan()
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
    )
    store = CheckpointStore(tmp_path)
    digest = store.put(checkpoint)
    path = tmp_path / f"{digest}.json"
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ValueError, match="content hash mismatch"):
        store.get(digest)
    with pytest.raises(ValueError, match="unsupported checkpoint format version"):
        Checkpoint.from_dict({**checkpoint.to_dict(), "format_version": FORMAT_VERSION + 1})


def test_checkpoint_schema_migrates_v1_and_validates_resume_counters():
    plan = interrupted_plan()
    old = {
        "format_version": 1,
        "run_id": plan.run_id,
        "graph_fingerprint": graph_fingerprint(plan),
        "tasks": [
            {
                "task_id": "a",
                "state": "pending",
                "fingerprint": task_fingerprint(plan.tasks[0]),
                "dependencies": [],
                "artifact_refs": [],
            }
        ],
        "event_cursor": 0,
        "state": None,
    }
    migrated = Checkpoint.from_dict(old)
    assert migrated.format_version == FORMAT_VERSION
    assert migrated.pending_work == () and migrated.budget_counters is None
    with pytest.raises(ValueError, match="budget counters"):
        Checkpoint(
            FORMAT_VERSION,
            plan.run_id,
            graph_fingerprint(plan),
            migrated.tasks,
            budget_counters={"tokens": -1},
        ).validate()


def test_restore_rejects_non_run_cursor_and_duplicate_commits(tmp_path):
    from omniagent.trace import EventLedger

    plan = interrupted_plan()
    ledger = EventLedger(tmp_path / "events.sqlite")
    ledger.append("other", "unrelated", 0, {})
    store = CheckpointStore(tmp_path / "checkpoints")
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
        event_cursor=1,
    )
    digest = store.put(checkpoint)
    with pytest.raises(ValueError, match="belongs to a different run"):
        RestoreCoordinator(store, ledger).restore(digest, plan)

    ledger.append("run", "task.completed", 0, {"task_id": "a", "output": {}})
    ledger.append("run", "task.completed", 0, {"task_id": "a", "output": {}})
    checkpoint = Checkpoint(
        FORMAT_VERSION,
        plan.run_id,
        graph_fingerprint(plan),
        (TaskCheckpoint("a", "pending", task_fingerprint(plan.tasks[0]), ()),),
    )
    digest = store.put(checkpoint)
    with pytest.raises(ValueError, match="duplicate committed task event"):
        RestoreCoordinator(store, ledger).restore(digest, plan)
