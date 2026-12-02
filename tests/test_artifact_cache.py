"""Behavioral coverage for cache identity, replay safety, and run events."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

from omniagent.artifact_cache import (
    ArtifactCache,
    Cacheability,
    CachedToolRunner,
    artifact_key,
)


def _key(inputs, *, version="1.0.0", policy=None):
    return artifact_key(
        inputs,
        tool={"name": "sum", "version": version, "contract": {"output": "integer"}},
        environment={"python": "3.12", "locale": "C"},
        policy=policy or {"network": "denied"},
    )


def test_cache_identity_replay_and_blob_corruption(tmp_path):
    cache = ArtifactCache(tmp_path)
    key = _key({"a": 2, "b": 3})
    calls = []
    events = []

    def tool(value):
        calls.append(value)
        return value["a"] + value["b"]

    runner = CachedToolRunner(cache, event_sink=events.append)
    def run(payload, selected, invocation):
        return asyncio.run(runner.run(
            tool, payload, key=selected, cacheability=Cacheability(), run_id="run-" + invocation,
            invocation_id=invocation, tool_provenance={"journal_id": invocation},
        ))

    assert run({"b": 3, "a": 2}, key, "one") == 5
    assert run({"a": 2, "b": 3}, _key({"a": 2, "b": 3}), "two") == 5
    assert len(calls) == 1
    assert [event["event"] for event in events] == ["miss", "hit"]
    assert events[1]["source_run_id"] == "run-one"
    assert events[1]["tool_provenance"] == {"journal_id": "one"}
    assert cache.lookup(_key({"a": 4, "b": 3})).reason == "cache_miss"
    assert cache.lookup(_key({"a": 2, "b": 3}, version="2.0.0")).reason == "cache_miss"
    changed_policy = _key({"a": 2, "b": 3}, policy={"network": "allowed"})
    assert cache.lookup(changed_policy).reason == "cache_miss"

    index = cache._index_path(key.digest)
    blob = cache._path(__import__("json").loads(index.read_bytes())["blob_digest"])
    blob.write_bytes(b"corrupted")
    assert cache.lookup(key).reason == "integrity_failure"
    assert run({"a": 2, "b": 3}, key, "three") == 5
    assert events[-1]["event"] == "integrity_failure"


def test_sensitive_and_nondeterministic_runs_bypass_cache(tmp_path):
    cache = ArtifactCache(tmp_path)
    events = []
    runner = CachedToolRunner(cache, event_sink=events.append)
    key = _key({"secret": "never-store"})
    calls = []

    def tool(value):
        calls.append(value)
        return "ok"

    for contract in (Cacheability(sensitive=True), Cacheability(deterministic=False)):
        assert asyncio.run(runner.run(
            tool, {"secret": "never-store"}, key=key, cacheability=contract,
            run_id="run", invocation_id=str(len(calls)), tool_provenance={"source": "journal"},
        )) == "ok"
    assert [event["reason"] for event in events] == ["sensitive_value", "nondeterministic_tool"]
    assert not list(cache.objects.iterdir())


def test_invalidation_environment_separation_and_concurrent_publish(tmp_path):
    cache = ArtifactCache(tmp_path)
    key = _key({"value": 9})
    changed_environment = artifact_key(
        {"value": 9}, tool={"name": "sum", "version": "1.0.0", "contract": {"output": "integer"}},
        environment={"python": "3.12", "locale": "C.UTF-8"}, policy={"network": "denied"},
    )
    assert changed_environment.digest != key.digest
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: cache.put(key, 9, provenance={"run_id": "stable"}), range(16)))
    assert cache.lookup(key).value == 9
    assert cache.invalidate(key)
    assert cache.lookup(key).outcome == "invalidation"


def test_metadata_and_reads_are_bounded(tmp_path):
    cache = ArtifactCache(tmp_path, max_artifact_bytes=1024)
    key = _key({"value": 1})
    import pytest

    with pytest.raises(ValueError, match="metadata"):
        cache.put(key, 1, provenance={"detail": "x" * 70_000})

    cache.put(key, 1, provenance={"run_id": "run"})
    index = cache._index_path(key.digest)
    blob = cache._path(__import__("json").loads(index.read_bytes())["blob_digest"])
    blob.write_bytes(b"x" * 1025)
    assert cache.lookup(key).outcome == "corruption"
