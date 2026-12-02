import json
from concurrent.futures import ThreadPoolExecutor

from omniagent.task_leases import LeaseCoordinator, SQLiteLeaseStore
from omniagent.task_leases.cli import render_jsonl


class Clock:
    now = 10.0

    def __call__(self):
        return self.now


def test_sqlite_contention_expiry_fencing_and_bounded_renewal(tmp_path):
    clock = Clock()
    path = tmp_path / "leases.sqlite"
    coordinator = LeaseCoordinator(
        SQLiteLeaseStore(path), lease_seconds=4, max_lease_seconds=8, clock=clock
    )
    coordinator.submit("task", {"value": 7})
    workers = [
        LeaseCoordinator(SQLiteLeaseStore(path), lease_seconds=4, clock=clock) for _ in range(8)
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(
            pool.map(lambda pair: pair[1].acquire(f"worker-{pair[0]}"), enumerate(workers))
        )
    claims = [claim for claim in claims if claim is not None]
    assert len(claims) == 1
    first = claims[0]
    clock.now = first.expires_at - 1
    renewed = coordinator.renew(first.task_id, first.worker_id, first.fence)
    assert renewed and renewed.expires_at <= first.expires_at + 8
    clock.now = renewed.expires_at
    second = coordinator.acquire("recovery")
    assert second and second.fence == first.fence + 1
    assert not coordinator.validate_commit("task", first.worker_id, first.fence)
    assert not coordinator.commit("task", first.worker_id, first.fence, "stale")
    assert coordinator.validate_commit("task", "recovery", second.fence)
    assert coordinator.commit("task", "recovery", second.fence, {"value": 7})


def test_request_retries_expiry_boundary_and_versioned_scenario():
    clock = Clock()
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as directory:
        coordinator = LeaseCoordinator(SQLiteLeaseStore(Path(directory) / "db.sqlite"), clock=clock)
        coordinator.submit("task", {})
        first = coordinator.acquire("worker", "request")
        assert first == coordinator.acquire("worker", "request")
        assert coordinator.acquire("impostor", "request") is None
        clock.now = first.expires_at
        assert coordinator.acquire("worker", "request") is None
        second = coordinator.acquire("successor", "new-request")
        assert second and second.fence == first.fence + 1
    output = render_jsonl(2026)
    assert output == render_jsonl(2026)
    records = [json.loads(line) for line in output.splitlines()]
    assert all(record["version"] == 1 for record in records)
    assert next(row for row in records if row["type"] == "stale_commit")["accepted"] is False
    leases = [row for row in records if row["type"] == "lease"]
    assert [(row["worker_id"], row["fence"]) for row in leases] == [
        ("worker-a", 1),
        ("worker-b", 2),
    ]
