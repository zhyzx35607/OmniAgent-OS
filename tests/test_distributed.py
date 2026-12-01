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


def test_trace_context_survives_lease_replay_and_worker_protocol(tmp_path):
    context = {"trace_id": "a" * 32, "span_id": "b" * 16}
    coordinator = Coordinator(tmp_path / "trace.sqlite")
    coordinator.submit("task", {"operation": "add", "value": 1, "add": 2},
                       trace_context=context)
    assignment = coordinator.assign("worker")
    assert assignment["trace_context"] == context
    assert Coordinator(tmp_path / "trace.sqlite").state["task"]["trace_context"] == context
    wire = message("assignment", "task", assignment["idempotency_key"], "worker",
                   spec=assignment["spec"], trace_context=assignment["trace_context"])
    decoded = Message.decode(wire.encode())
    assert decoded.payload["trace_context"] == context
    result = message("result", decoded.task_id, decoded.idempotency_key, decoded.worker_id,
                     result=3, trace_context=decoded.payload["trace_context"])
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
    assert not coordinator.commit("first", old["idempotency_key"], "worker", 1,
                                  now=4, fence=old["fence"])
    resumed = Coordinator(store)
    assert resumed.claim("worker", now=5) is None
    current = resumed.state["first"]
    assert current["fence"] == 2
    assert resumed.commit("first", current["idempotency_key"], "worker", 1,
                          now=5, fence=2)
    dependent = resumed.claim("worker", now=6)
    assert dependent and dependent["task_id"] == "second"
