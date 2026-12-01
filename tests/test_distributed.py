import json
import sys

from omniagent.cli import main
from omniagent.distributed import Coordinator, Message, worker
from omniagent.distributed.demo import run_demo
from omniagent.distributed.protocol import bounded_remaining_timeout_seconds, message


def test_versioned_protocol_round_trip_and_version_rejection():
    original = message("heartbeat", "task", "key", "worker", lease_until=12)
    assert Message.decode(original.encode()) == original
    invalid = json.loads(original.encode())
    invalid["version"] = 99
    try:
        Message.decode(json.dumps(invalid))
    except ValueError as error:
        assert "unsupported protocol version" in str(error)
    else:
        raise AssertionError("unsupported message version was accepted")


def test_deadline_wire_metadata_and_expired_worker_dispatch(tmp_path, monkeypatch, capsys):
    assert bounded_remaining_timeout_seconds(0.08, overhead_seconds=0.015) == 0.065
    coordinator = Coordinator(tmp_path / "deadline.sqlite", monotonic_clock=lambda: 10.0)
    coordinator.submit("task", {"operation": "add"}, remaining_timeout_seconds=0.065)
    assignment = coordinator.assign("worker")
    assert abs(assignment["remaining_timeout_seconds"] - 0.065) < 1e-12
    expired = message(
        "assignment",
        "task",
        assignment["idempotency_key"],
        "worker",
        spec=assignment["spec"],
        remaining_timeout_seconds=0,
    ).encode()
    monkeypatch.setattr("builtins.input", lambda: expired)
    monkeypatch.setattr(
        worker,
        "execute",
        lambda spec: (_ for _ in ()).throw(AssertionError("expired work dispatched")),
    )
    worker.worker_main()
    assert Message.decode(capsys.readouterr().out.strip()).payload["error_class"] == (
        "deadline_exceeded"
    )


def test_distributed_queue_wait_uses_monotonic_time(tmp_path):
    class Clock:
        now = 40.0

        def __call__(self):
            return self.now

    clock = Clock()
    coordinator = Coordinator(tmp_path / "queued.sqlite", monotonic_clock=clock)
    coordinator.submit("task", {"operation": "add"}, remaining_timeout_seconds=5)
    clock.now += 2
    assignment = coordinator.assign("worker", transport_overhead_seconds=1)
    assert assignment["remaining_timeout_seconds"] == 2


def test_distributed_deadline_rejects_late_commit(tmp_path):
    now = [3.0]
    coordinator = Coordinator(tmp_path / "late-commit.sqlite", monotonic_clock=lambda: now[0])
    key = coordinator.submit("task", {"operation": "add"}, remaining_timeout_seconds=1)
    assignment = coordinator.assign("worker")
    now[0] = 4.0
    assert not coordinator.commit("task", key, "worker", 42, fence=assignment["fence"])
    assert coordinator.state["task"]["error_class"] == "deadline_exceeded"


def test_distributed_late_worker_response_is_classified(tmp_path, monkeypatch, capsys):
    now = [0.0]

    class FakeDeadline:
        @classmethod
        def after(cls, timeout):
            return cls()

        def ensure_live(self):
            if now[0] >= 1:
                raise worker.DeadlineExceeded("expired")

    coordinator = Coordinator(tmp_path / "late.sqlite", monotonic_clock=lambda: 0.0)
    coordinator.submit("task", {"operation": "add"}, remaining_timeout_seconds=1)
    assignment = coordinator.assign("worker")
    monkeypatch.setattr(worker.DeadlineContext, "after", FakeDeadline.after)
    monkeypatch.setattr(worker, "execute", lambda spec: now.__setitem__(0, 1) or 42)
    monkeypatch.setattr(
        "builtins.input",
        lambda: message(
            "assignment",
            "task",
            assignment["idempotency_key"],
            "worker",
            spec=assignment["spec"],
            remaining_timeout_seconds=1,
        ).encode(),
    )
    worker.worker_main()
    result = Message.decode(capsys.readouterr().out.strip())
    assert result.payload["error_class"] == "deadline_exceeded"


def test_worker_echoes_fencing_token_with_result(monkeypatch, capsys):
    assignment = message(
        "assignment",
        "task",
        "stable-key",
        "worker",
        spec={"operation": "add", "value": 2, "add": 3},
        fence=9,
    )
    monkeypatch.setattr("builtins.input", lambda: assignment.encode())
    worker.worker_main()
    result = Message.decode(capsys.readouterr().out.strip())
    assert result.payload["result"] == 5
    assert result.payload["fence"] == 9


def test_expired_lease_replay_and_single_committed_result(tmp_path):
    store = tmp_path / "events.sqlite"
    coordinator = Coordinator(store, lease_seconds=5)
    key = coordinator.submit("task", {"operation": "add", "value": 40, "add": 2})
    first = coordinator.assign("worker-a", now=10)
    assert first is not None
    assert coordinator.commit("task", key, "worker-a", 42, now=15) is False
    second = coordinator.assign("worker-b", now=16)
    assert second is not None and second["attempt"] == 2
    assert coordinator.commit("task", key, "worker-b", 42, now=17)
    assert not coordinator.commit("task", key, "worker-a", 42, now=18)
    recovered = Coordinator(store)
    assert recovered.state["task"]["result"] == 42
    assert recovered.result_count(key) == 1
    assert [event["sequence"] for event in recovered.events()] == list(range(1, 6))


def test_trace_context_survives_lease_replay_and_worker_protocol(tmp_path):
    context = {"trace_id": "a" * 32, "span_id": "b" * 16}
    coordinator = Coordinator(tmp_path / "trace.sqlite")
    coordinator.submit("task", {"operation": "add", "value": 1, "add": 2}, trace_context=context)
    assignment = coordinator.assign("worker")
    assert assignment["trace_context"] == context
    assert Coordinator(tmp_path / "trace.sqlite").state["task"]["trace_context"] == context
    wire = message(
        "assignment",
        "task",
        assignment["idempotency_key"],
        "worker",
        spec=assignment["spec"],
        trace_context=assignment["trace_context"],
    )
    decoded = Message.decode(wire.encode())
    assert decoded.payload["trace_context"] == context
    result = message(
        "result",
        decoded.task_id,
        decoded.idempotency_key,
        decoded.worker_id,
        result=3,
        trace_context=decoded.payload["trace_context"],
    )
    assert Message.decode(result.encode()).payload["trace_context"] == context
    assert Coordinator(tmp_path / "trace.sqlite").assign("other") is None


def test_fault_injection_demo_restarts_and_replays(tmp_path):
    result = run_demo(tmp_path / "demo.sqlite")
    assert result["status"] == "completed"
    assert result["result"] == 42
    assert result["attempts"] == 2
    assert result["committed_result_count"] == 1
    assert result["replay_matches"]
    assert "lease.expired" in result["event_kinds"]


def test_fencing_capabilities_and_dependencies_survive_recovery(tmp_path):
    store = tmp_path / "fenced.sqlite"
    coordinator = Coordinator(store, lease_seconds=2)
    coordinator.register_worker("limited", {"other"})
    coordinator.register_worker("worker", {"math"})
    coordinator.submit("first", {"operation": "add"}, capability="math")
    coordinator.submit("second", {"operation": "add"}, depends_on=("first",))
    assert coordinator.claim("limited", now=1) is None
    old = coordinator.claim("worker", now=1)
    assert old and old["fence"] == 1
    assert coordinator.claim("worker", now=4)["fence"] == 2
    assert not coordinator.commit(
        "first", old["idempotency_key"], "worker", 1, now=4, fence=old["fence"]
    )
    resumed = Coordinator(store)
    assert resumed.claim("worker", now=5) is None
    current = resumed.state["first"]
    assert current["fence"] == 2
    assert resumed.commit("first", current["idempotency_key"], "worker", 1, now=5, fence=2)
    dependent = resumed.claim("worker", now=6)
    assert dependent and dependent["task_id"] == "second"


def test_versioned_event_log_replays_through_cli_and_rejects_stale_fence(
    tmp_path, capsys, monkeypatch
):
    store = tmp_path / "versioned.sqlite"
    coordinator = Coordinator(store, lease_seconds=2)
    key = coordinator.submit("task", {"operation": "add"})
    old_claim = coordinator.claim("worker-a", now=10)
    assert old_claim and coordinator.heartbeat("task", "worker-a", now=11, fence=old_claim["fence"])
    new_claim = coordinator.claim("worker-b", now=14)
    assert new_claim and new_claim["fence"] == old_claim["fence"] + 1
    assert not coordinator.commit("task", key, "worker-a", 41, now=14, fence=old_claim["fence"])
    assert coordinator.commit("task", key, "worker-b", 42, now=15, fence=new_claim["fence"])
    assert all(event["payload"]["version"] == 1 for event in coordinator.events())

    monkeypatch.setattr(sys, "argv", ["omniagent", "distributed", "replay", "--store", str(store)])
    main()
    replayed = json.loads(capsys.readouterr().out)
    assert replayed["tasks"]["task"]["result"] == 42
    assert replayed["tasks"]["task"]["fence"] == new_claim["fence"]
    assert [event["kind"] for event in replayed["events"]] == [
        "task.submitted",
        "task.assigned",
        "worker.heartbeat",
        "lease.expired",
        "task.assigned",
        "task.result_committed",
    ]


def test_worker_jsonl_replays_through_distributed_cli(tmp_path, capsys, monkeypatch):
    events = [
        {
            "version": 1,
            "kind": "task.submitted",
            "task_id": "task",
            "worker_id": None,
            "timestamp": 0,
            "payload": {"idempotency_key": "key"},
        },
        {
            "version": 1,
            "kind": "lease.claimed",
            "task_id": "task",
            "worker_id": "old",
            "timestamp": 1,
            "payload": {"attempt": 1, "fence": 1, "expires_at": 2},
        },
        {
            "version": 1,
            "kind": "lease.expired",
            "task_id": "task",
            "worker_id": "old",
            "timestamp": 2,
            "payload": {"fence": 1},
        },
        {
            "version": 1,
            "kind": "lease.claimed",
            "task_id": "task",
            "worker_id": "new",
            "timestamp": 3,
            "payload": {"attempt": 2, "fence": 2, "expires_at": 5},
        },
        {
            "version": 1,
            "kind": "result.submitted",
            "task_id": "task",
            "worker_id": "new",
            "timestamp": 4,
            "payload": {"fence": 2, "result": 42},
        },
        {
            "version": 1,
            "kind": "result.submitted",
            "task_id": "task",
            "worker_id": "old",
            "timestamp": 4,
            "payload": {"fence": 1, "result": 41},
        },
    ]
    path = tmp_path / "workers.jsonl"
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["omniagent", "distributed", "replay", "--input", str(path)])

    main()

    report = json.loads(capsys.readouterr().out)
    commit_kinds = [
        entry["kind"] for entry in report["lease_history"] if entry["kind"].startswith("commit.")
    ]
    assert commit_kinds == [
        "commit.accepted",
        "commit.rejected",
    ]
    assert report["tasks"]["task"]["result"] == 42
    assert report["tasks"]["task"]["status"] == "completed"
    assert report["stale_commit_rejections"] == 1
