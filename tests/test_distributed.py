import json

from omniagent.distributed import Coordinator, Message
from omniagent.distributed.demo import run_demo
from omniagent.distributed.protocol import message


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


def test_fault_injection_demo_restarts_and_replays(tmp_path):
    result = run_demo(tmp_path / "demo.sqlite")
    assert result["status"] == "completed"
    assert result["result"] == 42
    assert result["attempts"] == 2
    assert result["committed_result_count"] == 1
    assert result["replay_matches"]
    assert "lease.expired" in result["event_kinds"]
