import asyncio

import pytest

from omniagent.run_recovery import CheckpointStore, RunCheckpoint, Step
from omniagent.run_recovery.planner import plan_recovery
from omniagent.run_recovery.runner import RecoverableRun

STEPS = (Step("fetch", "fetch-v1"), Step("transform", "transform-v1"),
         Step("publish", "publish-v1"))


def test_committed_boundary_resumes_without_replaying_and_rejects_bad_checkpoints(tmp_path):
    store = CheckpointStore(tmp_path / "store")
    now = [100.0]
    runner = RecoverableRun(store, clock=lambda: now[0])
    calls = []

    def fetch(state):
        calls.append("fetch")
        return {**state, "value": 4, "artifact_refs": ["sha256:source"]}

    crashed = [False]

    def transform(state):
        calls.append("transform")
        if not crashed[0]:
            crashed[0] = True
            raise RuntimeError("simulated process loss")
        return {**state, "transformed": True}

    def publish(state):
        calls.append("publish")
        return {**state, "published": True}

    handlers = {"fetch": fetch, "transform": transform, "publish": publish}
    with pytest.raises(RuntimeError, match="simulated process loss"):
        asyncio.run(runner.run(run_id="r1", graph_fingerprint="g1", steps=STEPS,
                               handlers=handlers))
    digests = [path.stem for path in (tmp_path / "store").glob("*.json")]
    assert len(digests) == 1
    resumed = asyncio.run(runner.run(run_id="r1", graph_fingerprint="g1", steps=STEPS,
                                      handlers=handlers, checkpoint_digest=digests[0]))
    assert resumed["status"] == "completed"
    assert calls == ["fetch", "transform", "transform", "publish"]
    assert resumed["state"]["artifact_refs"] == ["sha256:source"]

    checkpoint = store.get(resumed["checkpoint_digest"])
    assert plan_recovery(checkpoint, run_id="r1", graph_fingerprint="g1", steps=STEPS,
                         now=100).status == "resumable"
    assert plan_recovery(checkpoint, run_id="r1", graph_fingerprint="changed", steps=STEPS,
                         now=100).status == "incompatible"
    assert plan_recovery(checkpoint, run_id="r1", graph_fingerprint="g1", steps=STEPS,
                         now=1000, max_age=10).status == "stale"
    raw = tmp_path / "store" / f"{resumed['checkpoint_digest']}.json"
    raw.write_bytes(raw.read_bytes() + b" ")
    rejected = asyncio.run(runner.run(run_id="r1", graph_fingerprint="g1", steps=STEPS,
                                      handlers=handlers,
                                      checkpoint_digest=resumed["checkpoint_digest"]))
    assert rejected["status"] == "corrupt"
    assert calls == ["fetch", "transform", "transform", "publish"]


def test_checkpoint_store_bounds_payload_and_requires_commit(tmp_path):
    store = CheckpointStore(tmp_path / "small", max_payload_bytes=8)
    checkpoint = RunCheckpoint("r", "g", (Step("a", "v1"),), committed_at=1)
    with pytest.raises(ValueError, match="maximum payload"):
        store.put(checkpoint)
    other = CheckpointStore(tmp_path / "normal")
    digest = other.put(checkpoint)
    (tmp_path / "normal" / f"{digest}.commit").unlink()
    with pytest.raises(ValueError, match="uncommitted"):
        other.get(digest)
