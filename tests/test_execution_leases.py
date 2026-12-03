from concurrent.futures import ThreadPoolExecutor

from omniagent.execution_leases import LeaseAuthority, ResultAdmission
from omniagent.execution_leases.results import AdmissionStatus
from omniagent.execution_leases.worker import LeaseContext, WorkerLeaseAdapter


class Clock:
    def __init__(self, now=10.0):
        self.now = now

    def __call__(self):
        return self.now


class Transport:
    def __init__(self, authority, admission):
        self.authority = authority
        self.admission = admission

    def heartbeat(self, request):
        lease = request.lease
        return self.authority.renew(
            lease.task_id,
            lease.attempt_id,
            lease.worker_id,
            lease.fencing_epoch,
            request.ttl_seconds,
        )

    def publish_result(self, request):
        lease = request.lease
        return self.admission.publish(
            lease.task_id,
            lease.attempt_id,
            lease.worker_id,
            lease.fencing_epoch,
            request.payload,
        )


def test_restart_expiry_fences_delayed_worker_and_publication_is_idempotent(tmp_path):
    clock = Clock()
    path = tmp_path / "leases.sqlite"
    authority = LeaseAuthority(path, clock=clock)
    admission = ResultAdmission(path, clock)
    first = authority.acquire("task", "attempt-1", "worker-a", 3)
    assert first and first.epoch == 1
    old_worker = WorkerLeaseAdapter(
        LeaseContext(first.task_id, first.attempt_id, first.worker_id, first.epoch),
        Transport(authority, admission),
    )

    clock.now = first.expires_at
    restarted = LeaseAuthority(path, clock=clock)
    current = restarted.acquire("task", "attempt-2", "worker-b", 3)
    assert current and current.epoch == 2
    assert old_worker.heartbeat(3) is None
    assert old_worker.publish_result("late").status is AdmissionStatus.STALE

    winner = WorkerLeaseAdapter(
        LeaseContext(current.task_id, current.attempt_id, current.worker_id, current.epoch),
        Transport(restarted, admission),
    )
    assert winner.publish_result({"value": 7}).status is AdmissionStatus.ACCEPTED
    assert winner.publish_result({"value": 7}).status is AdmissionStatus.IDEMPOTENT
    assert winner.publish_result({"value": 8}).status is AdmissionStatus.CONFLICT
    assert old_worker.publish_result({"value": 7}).status is AdmissionStatus.STALE
    assert admission.ledger()[0]["payload"] == {"value": 7}


def test_concurrent_conflicting_publications_commit_exactly_one_payload(tmp_path):
    clock = Clock()
    path = tmp_path / "race.sqlite"
    authority = LeaseAuthority(path, clock=clock)
    admission = ResultAdmission(path, clock)
    lease = authority.acquire("task", "attempt", "worker", 5)
    assert lease is not None

    def publish(value):
        return admission.publish("task", "attempt", "worker", lease.epoch, {"value": value})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, (1, 2)))
    assert sorted(result.status for result in results) == [
        AdmissionStatus.ACCEPTED,
        AdmissionStatus.CONFLICT,
    ]
    assert len(admission.ledger()) == 1


def test_active_ownership_transfer_advances_fence_and_retains_epoch(tmp_path):
    clock = Clock()
    path = tmp_path / "transfer.sqlite"
    authority = LeaseAuthority(path, clock=clock)
    admission = ResultAdmission(path, clock)
    first = authority.acquire("task", "attempt-1", "worker-a", 5)
    assert first is not None

    successor = authority.transfer("task", "attempt-2", "worker-b", 5)
    assert successor.epoch == first.epoch + 1
    assert admission.publish("task", "attempt-1", "worker-a", first.epoch, "stale").status is (
        AdmissionStatus.STALE
    )
    assert admission.publish(
        "task", "attempt-2", "worker-b", successor.epoch, "current"
    ).status is AdmissionStatus.ACCEPTED
