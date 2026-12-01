import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from omniagent.scheduler import ResourceBudget, TaskSpec, simulate
from omniagent.tenant_quotas import QuotaLedger, QuotaPolicy, replay_jsonl


def test_concurrent_reservations_commits_and_stale_fences(tmp_path):
    path = tmp_path / "quota.jsonl"
    ledger = QuotaLedger(path)
    other_instance = QuotaLedger(path)
    ledger.set_policy("tenant-a", QuotaPolicy(10))
    with ThreadPoolExecutor(max_workers=8) as workers:
        def reserve(number):
            store = ledger if number % 2 else other_instance
            return store.reserve("tenant-a", f"run-{number}", 2, f"reserve-{number}")

        results = list(workers.map(reserve, range(8)))
    admitted = [result for result in results if result.admitted]
    assert len(admitted) == 5
    accepted = admitted[0]
    assert ledger.commit("tenant-a", accepted.run_id, accepted.fence, 2, "commit-once")
    assert ledger.commit("tenant-a", accepted.run_id, accepted.fence, 2, "commit-once")
    assert not ledger.commit("tenant-a", accepted.run_id, accepted.fence + 1, 1, "stale")
    assert ledger.summary()["tenant-a"] == {"committed": 2, "reserved": 8, "limit": 10}


def test_seeded_jsonl_replay_is_deterministic_and_isolated(tmp_path):
    source = "examples/tenant-quota-seeded.jsonl"
    stream = Path(source).read_bytes()
    paths = [tmp_path / f"replay-{number}.jsonl" for number in range(2)]
    outputs = [replay_seed(stream, path) for path in paths]
    assert outputs[0] == outputs[1]
    assert paths[0].read_bytes() == paths[1].read_bytes()
    first = QuotaLedger(paths[0])
    assert QuotaLedger(paths[0]).state == first.state
    assert first.summary() == {"alpha": {"committed": 3, "reserved": 5, "limit": 8},
                               "beta": {"committed": 2, "reserved": 0, "limit": 5}}
    assert first.summary()["alpha"]["committed"] <= 8


def replay_seed(stream, destination):
    first = QuotaLedger(destination)
    for line in stream.decode().splitlines():
        event = json.loads(line)
        data = {key: value for key, value in event.items() if key != "kind"}
        if event["kind"] == "policy.set":
            first.set_policy(data["tenant_id"], QuotaPolicy(data["limit"], data["version"]))
        elif event["kind"] == "run.reserved":
            assert first.reserve(data["tenant_id"], data["run_id"], data["amount"],
                                 data["idempotency_key"]).admitted
        elif event["kind"] == "run.committed":
            assert first.reconcile(data["tenant_id"], data["run_id"], data["fence"],
                                   data["actual"], data["idempotency_key"])
    return json.dumps(replay_jsonl(destination), sort_keys=True, separators=(",", ":")).encode()


def test_scheduler_obeys_tenant_quota(tmp_path):
    ledger = QuotaLedger(tmp_path / "schedule.jsonl")
    ledger.set_policy("acme", QuotaPolicy(3))
    result = simulate([TaskSpec("one", 1, 2), TaskSpec("two", 1, 2)],
                      ResourceBudget(10, 10, 2), quota_ledger=ledger, tenant_id="acme")
    assert result.metrics["completed_tasks"] == 1
    assert ledger.summary()["acme"]["committed"] == 2
