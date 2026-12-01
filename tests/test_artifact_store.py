"""High-signal behavior for streaming artifact storage and run integration."""

import hashlib
import io
from concurrent.futures import ThreadPoolExecutor

import pytest

from omniagent.artifact_store import (
    ArtifactRef,
    ArtifactRunContext,
    FileArtifactStore,
    IntegrityError,
    SizeLimitError,
)


def test_streaming_publish_resolve_and_stable_run_provenance(tmp_path):
    store = FileArtifactStore(tmp_path, max_artifact_bytes=4096)
    events = []
    producer = ArtifactRunContext(store, "run-producer", event_sink=events.append)
    expected = b"large-ish output" * 100
    reference = producer.publish(
        iter((expected[:71], expected[71:])),
        media_type="application/octet-stream",
        provenance={"task": "export", "source_run": "run-input"},
    )

    dependent = ArtifactRunContext(store, "run-consumer", input_references={"input": reference})
    assert b"".join(dependent.resolve("input")) == expected
    restored = ArtifactRef.from_dict(events[0]["payload"]["artifact_ref"])
    assert restored == reference
    assert restored.producer_run == "run-producer"
    assert restored.provenance == {
        "task": "export", "source_run": "run-input", "producer_run": "run-producer"
    }
    assert hashlib.sha256(b"".join(store.open(restored))).hexdigest() == reference.digest[7:]


def test_size_truncation_and_digest_mismatch_are_detected(tmp_path):
    store = FileArtifactStore(tmp_path, max_artifact_bytes=8)
    with pytest.raises(SizeLimitError):
        store.publish(
            io.BytesIO(b"123456789"), media_type="text/plain", producer_run="r", provenance={}
        )

    ref = store.publish(
        io.BytesIO(b"abcdefgh"), media_type="text/plain", producer_run="r", provenance={}
    )
    path = store._path(ref.digest)
    path.write_bytes(b"abc")
    with pytest.raises(IntegrityError, match="length"):
        b"".join(store.open(ref))

    path.write_bytes(b"abcdEFGH")
    with pytest.raises(IntegrityError, match="digest"):
        b"".join(store.open(ref))


def test_competing_writers_publish_one_valid_blob_and_orphan_scan(tmp_path):
    store = FileArtifactStore(tmp_path, max_artifact_bytes=4096)
    payload = b"same immutable content" * 25

    def publish(run_id):
        return store.publish(
            io.BytesIO(payload), media_type="application/octet-stream", producer_run=run_id,
            provenance={"writer": run_id},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        references = list(pool.map(publish, [f"run-{index}" for index in range(8)]))
    assert {ref.digest for ref in references} == {references[0].digest}
    assert all(b"".join(store.open(ref)) == payload for ref in references)
    assert store.inspect_orphans(references[:1]) == []
    another = store.publish(
        io.BytesIO(b"other"), media_type="text/plain", producer_run="r", provenance={}
    )
    assert store.inspect_orphans(references[:1]) == [another.digest]
