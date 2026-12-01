import random

import pytest

from omniagent.distributed_execution import EventLog, Scheduler, Task


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_expiry_worker_loss_duplicate_completion_and_replay(tmp_path):
    clock = Clock()
    path = tmp_path / "scheduler.jsonl"
    scheduler = Scheduler(EventLog(path), lease_seconds=5, clock=clock)
    scheduler.submit("task", {"op": "sum", "value": 42})
    old = scheduler.poll("lost-worker")
    assert old and old.fence == 1
    clock.now = 5
    current = scheduler.poll("worker-b")
    assert current and current.fence == 2
    assert not scheduler.complete("task", "lost-worker", old.fence, 42)
    assert scheduler.complete("task", "worker-b", current.fence, 42)
    assert not scheduler.complete("task", "worker-b", current.fence, 42)
    recovered = Scheduler(EventLog(path), lease_seconds=5, clock=clock)
    assert recovered.state == scheduler.state
    assert recovered.state["tasks"]["task"]["status"] == "completed"
    assert [__import__("json").loads(line)["sequence"]
            for line in path.read_text().splitlines()] == list(range(1, 8))


def _simulation(seed, path):
    rng, clock = random.Random(seed), Clock()
    scheduler = Scheduler(EventLog(path), lease_seconds=3, clock=clock)
    for n in range(12):
        scheduler.submit(f"task-{n:02}", {"n": n})
    assignments = []
    while any(t["status"] != "completed" for t in scheduler.state["tasks"].values()):
        worker = f"worker-{rng.randrange(4)}"
        lease = scheduler.poll(worker)
        if lease:
            assignments.append((lease.task_id, lease.worker_id, lease.fence))
            clock.now += rng.randrange(1, 4)
            renewed = scheduler.renew(lease.task_id, lease.worker_id, lease.fence)
            if renewed:
                assert scheduler.complete(lease.task_id, lease.worker_id, lease.fence,
                                          lease.task_id)
        else:
            clock.now += 1
    return assignments, scheduler.state["tasks"]


def test_seeded_multi_worker_simulation_is_repeatable(tmp_path):
    first = _simulation(2026, tmp_path / "a.jsonl")
    second = _simulation(2026, tmp_path / "b.jsonl")
    assert first == second
    assert all(task["status"] == "completed" for task in first[1].values())


def test_record_roundtrip_and_validation():
    task = Task("task", {"nested": [1, 2]}, 0)
    assert Task.decode(task.encode()) == task
    with pytest.raises(ValueError):
        Task("", {}, 0)
