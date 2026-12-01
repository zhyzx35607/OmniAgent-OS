"""Behavioral tests for provenance-safe artifact reuse."""

import json

import pytest

from omniagent.artifacts import ArtifactCache, artifact_key


def test_deterministic_reuse_and_context_invalidation(tmp_path):
    cache = ArtifactCache(tmp_path)
    first = artifact_key({"b": 2, "a": 1}, tool_name="search", tool_version="3",
                         policy={"network": False})
    same = artifact_key({"a": 1, "b": 2}, tool_name="search", tool_version="3",
                        policy={"network": False})
    assert first == same
    cache.put(first, {"answer": [1, 2]}, provenance={"context": {"tenant": "team-a"}})

    assert cache.lookup(same, context={"tenant": "team-a"}).reason == "cache_hit"
    assert cache.get(same, context={"tenant": "team-a"}) == {"answer": [1, 2]}
    assert cache.lookup(same, context={"tenant": "team-b"}).reason == "execution_context_mismatch"
    assert artifact_key({"a": 2, "b": 2}, tool_name="search", tool_version="3",
                        policy={"network": False}) != first
    assert artifact_key({"a": 1, "b": 2}, tool_name="search", tool_version="4",
                        policy={"network": False}) != first
    assert artifact_key({"a": 1, "b": 2}, tool_name="search", tool_version="3",
                        policy={"network": True}) != first


def test_integrity_check_and_bounded_eviction(tmp_path):
    cache = ArtifactCache(tmp_path, max_entries=1)
    one = artifact_key(1, tool_name="t", tool_version="1", policy={})
    two = artifact_key(2, tool_name="t", tool_version="1", policy={})
    cache.put(one, "one", provenance={"context": {}})
    cache.put(two, "two", provenance={"context": {}})
    assert cache.lookup(one, context={}).reason == "cache_miss"
    assert cache.lookup(two, context={}).reason == "cache_hit"

    target = cache.objects / f"{two.digest}.json"
    data = json.loads(target.read_text())
    data["value"] = "tampered"
    target.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")))
    assert cache.lookup(two, context={}).reason == "value_digest_mismatch"


def test_non_json_and_nonfinite_inputs_rejected():
    with pytest.raises(ValueError, match="JSON-compatible"):
        artifact_key(float("nan"), tool_name="t", tool_version="1", policy={})
