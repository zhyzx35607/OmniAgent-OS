import json
from concurrent.futures import ThreadPoolExecutor

from omniagent.worker_leases import EventLog, Scheduler
from omniagent.worker_leases.scenario import render_jsonl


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


def test_fault_scenario_output_is_byte_deterministic():
    first = render_jsonl(2026)
    assert first == render_jsonl(2026)
    rows = [json.loads(line) for line in first.splitlines()]
    assert next(row for row in rows if row["type"] == "stale_commit")["rejected"]
    assert rows[-1]["owner"] == "worker-b"
