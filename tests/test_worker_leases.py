import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from omniagent.worker_leases import EventLog, Scheduler, SQLiteLeaseStore
from omniagent.worker_leases.scenario import read_scenario, render_jsonl


class Clock:
    now = 10.0

    def __call__(self):
        return self.now


def test_fencing_expiry_recovery_and_duplicate_commit(tmp_path):
    clock = Clock()
    path = tmp_path / "leases.jsonl"
    scheduler = Scheduler(EventLog(path), lease_seconds=4, clock=clock)
    scheduler.submit("task", {"value": 7})
    old = scheduler.poll("worker-a")
    assert old and old.fence == 1
    assert scheduler.poll("worker-duplicate") is None

    clock.now = old.expires_at
    recovered = Scheduler(EventLog(path), lease_seconds=4, clock=clock)
    current = recovered.poll("worker-b")
    assert current and current.fence == 2
    assert not recovered.complete("task", "worker-a", old.fence, "stale")
    assert recovered.complete("task", "worker-b", current.fence, "result")
    assert recovered.complete("task", "worker-b", current.fence, "result")
    assert not recovered.complete("task", "worker-b", current.fence, "conflict")
    assert recovered.state["completions"]["task"]["worker_id"] == "worker-b"


def test_concurrent_claims_are_serialized(tmp_path):
    path = tmp_path / "concurrent.jsonl"
    Scheduler(EventLog(path)).submit("task", {})
    schedulers = [Scheduler(EventLog(path)) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda item: item.poll(f"worker-{id(item)}"), schedulers))
    assert sum(claim is not None for claim in claims) == 1


def test_renewal_expiry_and_explicit_reassignment(tmp_path):
    clock = Clock()
    scheduler = Scheduler(EventLog(tmp_path / "leases.jsonl"), lease_seconds=4, clock=clock)
    scheduler.submit("task", {})
    first = scheduler.acquire("worker-a")
    assert first is not None
    renewed = scheduler.renew("task", "worker-a", first.fence)
    assert renewed is not None

    clock.now = renewed.expires_at
    assert scheduler.renew("task", "worker-a", first.fence) is None
    second = scheduler.reassign("task", "worker-b")
    assert second is not None and second.fence == first.fence + 1
    assert not scheduler.complete("task", "worker-a", first.fence, "stale")
    assert scheduler.complete("task", "worker-b", second.fence, "current")


def test_replay_rejects_stale_completion_event(tmp_path):
    path = tmp_path / "leases.jsonl"
    clock = Clock()
    scheduler = Scheduler(EventLog(path), lease_seconds=4, clock=clock)
    scheduler.submit("task", {})
    lease = scheduler.acquire("worker-a")
    assert lease is not None
    clock.now = lease.expires_at
    assert scheduler.reassign("task", "worker-b") is not None
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            '{"sequence":6,"kind":"task.completed","data":{"task_id":"task",'
            '"worker_id":"worker-a","fence":1,"result":"stale","completed_at":15}}\n'
        )
    try:
        EventLog(path).replay()
    except ValueError as error:
        assert "invalid worker lease event" in str(error)
    else:
        raise AssertionError("replay accepted a completion from an obsolete fencing token")


def test_bounded_jsonl_scenario_replays_deterministically(tmp_path):
    fixture = "examples/worker-leases/scenario.jsonl"
    actions = read_scenario(fixture)
    first = render_jsonl(actions)
    assert first == render_jsonl(read_scenario(fixture))
    rows = [json.loads(line) for line in first.splitlines()]
    assert all(row["version"] == 1 for row in rows)
    assert next(row for row in rows if row.get("op") == "complete" and row.get("rejected"))[
        "rejected"
    ] == "stale_fencing_token"
    assert next(row for row in rows if row["type"] == "replay")["successful"]
    assert {row["kind"] for row in rows if row["type"] == "lease_event"} >= {
        "lease.assigned",
        "lease.renewed",
        "lease.revoked",
        "lease.expired",
        "task.completed",
    }
    assert next(row for row in rows if row.get("op") == "complete" and row.get("rejected"))[
        "accepted"
    ] is False
    assert rows[-1]["tasks"]["task-1"]["owner"] == "worker-b"


def test_scenario_exercises_store_backed_lease_lifecycle():
    actions = [
        {"op": "submit", "task_id": "task"},
        {"op": "acquire", "worker_id": "worker-a", "as": "old"},
        {"op": "renew", "lease": "old"},
        {"op": "revoke", "lease": "old"},
        {"op": "acquire", "worker_id": "worker-b", "as": "current"},
        {"op": "complete", "lease": "old", "result": "stale"},
        {"op": "complete", "lease": "current", "result": "done"},
    ]
    for storage in ("jsonl", "sqlite"):
        rows = [json.loads(line) for line in render_jsonl(actions, storage=storage).splitlines()]
        transitions = [row for row in rows if row["type"] == "transition"]
        assert [row["accepted"] for row in transitions] == [
            True, True, True, True, True, False, True
        ]
        assert next(row for row in rows if row["type"] == "replay")["successful"]
        assert rows[-1]["tasks"]["task"] == {
            "status": "completed", "owner": "worker-b", "fence": 2
        }


def test_scenario_input_limits_are_enforced(tmp_path):
    path = tmp_path / "oversized.jsonl"
    path.write_text('{"op":"submit","task_id":"one"}\n', encoding="utf-8")
    try:
        read_scenario(path, max_bytes=4)
    except ValueError as error:
        assert "maximum input size" in str(error)
    else:
        raise AssertionError("scenario input limit was not enforced")


def test_sqlite_atomic_claims_and_bounded_renewal(tmp_path):
    clock = Clock()
    store_path = tmp_path / "leases.sqlite"
    scheduler = Scheduler(
        SQLiteLeaseStore(store_path), lease_seconds=4, max_lease_seconds=8, clock=clock
    )
    scheduler.submit("task", {})
    schedulers = [
        Scheduler(SQLiteLeaseStore(store_path), lease_seconds=4, max_lease_seconds=8, clock=clock)
        for _ in range(8)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(
            pool.map(lambda pair: pair[1].poll(f"worker-{pair[0]}"), enumerate(schedulers))
        )
    owner = next(claim for claim in claims if claim)
    assert sum(claim is not None for claim in claims) == 1
    clock.now = owner.expires_at - 1
    renewed = schedulers[0].renew(owner.task_id, owner.worker_id, owner.fence)
    assert renewed and renewed.expires_at <= owner.expires_at + 8
    clock.now = renewed.expires_at
    successor = schedulers[0].poll("recovery")
    assert successor and successor.fence == owner.fence + 1
    assert not schedulers[0].complete("task", owner.worker_id, owner.fence, "stale")


def test_duplicate_acquisition_request_returns_original_lease(tmp_path):
    scheduler = Scheduler(SQLiteLeaseStore(tmp_path / "requests.sqlite"))
    scheduler.submit("task", {})
    first = scheduler.poll("worker", request_id="delivery-1")
    duplicate = scheduler.poll("worker", request_id="delivery-1")
    assert first == duplicate
    assert scheduler.poll("different-worker", request_id="delivery-1") is None


def test_expiry_instant_rejects_commit_and_fences_successor(tmp_path):
    clock = Clock()
    scheduler = Scheduler(
        SQLiteLeaseStore(tmp_path / "boundary.sqlite"), lease_seconds=4, clock=clock
    )
    scheduler.submit("task", {})
    expired = scheduler.acquire("worker-a")
    assert expired is not None
    clock.now = expired.expires_at
    assert not scheduler.complete("task", "worker-a", expired.fence, "too late")
    successor = scheduler.acquire("worker-b")
    assert successor is not None and successor.fence == expired.fence + 1
    assert not scheduler.complete("task", "worker-a", expired.fence, "stale")
    assert scheduler.complete("task", "worker-b", successor.fence, "current")


def test_run_identity_is_durable_across_recovery_and_completion(tmp_path):
    clock = Clock()
    path = tmp_path / "run-identity.sqlite"
    scheduler = Scheduler(SQLiteLeaseStore(path), lease_seconds=4, clock=clock)
    scheduler.submit("task", {"value": 7}, run_id="run-42")
    first = scheduler.acquire("worker-a")
    assert first and first.run_id == "run-42"

    clock.now = first.expires_at
    recovered = Scheduler(SQLiteLeaseStore(path), lease_seconds=4, clock=clock)
    second = recovered.acquire("worker-b")
    assert second and second.fence == first.fence + 1 and second.run_id == "run-42"
    assert recovered.complete("task", "worker-b", second.fence, {"ok": True})
    assert recovered.state["completions"]["task"]["run_id"] == "run-42"


def test_bounded_jsonl_cli_is_deterministic_and_replay_verified():
    fixture = "examples/worker-leases/scenario.jsonl"
    command = [sys.executable, "-m", "omniagent.worker_leases.scenario", fixture]
    environment = {**os.environ, "PYTHONPATH": "src"}
    first = subprocess.check_output(command, env=environment)
    second = subprocess.check_output(command, env=environment)
    assert first == second
    rows = [json.loads(line) for line in first.splitlines()]
    assert next(row for row in rows if row["type"] == "replay")["successful"]
    stale = next(
        row
        for row in rows
        if row.get("op") == "complete" and row.get("rejected") == "stale_fencing_token"
    )
    assert stale["accepted"] is False
    assert rows[-1]["tasks"]["task-1"]["owner"] == "worker-b"


def test_reconciliation_and_revocation_fence_old_owner(tmp_path):
    clock = Clock()
    scheduler = Scheduler(
        SQLiteLeaseStore(tmp_path / "reconcile.sqlite"), lease_seconds=4, clock=clock
    )
    scheduler.submit("task", {})
    first = scheduler.acquire("worker-a")
    assert first is not None
    assert scheduler.revoke("task", "worker-a", first.fence)
    assert not scheduler.complete("task", "worker-a", first.fence, "partitioned result")
    second = scheduler.acquire("worker-b")
    assert second and second.fence == first.fence + 1
    clock.now = second.expires_at
    report = scheduler.reconcile()
    assert report == {"expired": ["task"], "pending": ["task"], "completed": [], "conflicts": []}
    assert scheduler.state["tasks"]["task"]["status"] == "pending"
