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
    QuotaExceededError,
    SizeLimitError,
    UnauthorizedArtifactError,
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


def test_quota_persists_across_reopen_and_authorization_is_run_scoped(tmp_path):
    store = FileArtifactStore(tmp_path, max_artifact_bytes=20, max_run_bytes=5)
    reference = store.publish(
        io.BytesIO(b"12345"), media_type="text/plain", producer_run="r", provenance={},
    )
    with pytest.raises(QuotaExceededError):
        store.publish(io.BytesIO(b"x"), media_type="text/plain", producer_run="r", provenance={})
    reopened = FileArtifactStore(tmp_path, max_artifact_bytes=20, max_run_bytes=5)
    with pytest.raises(QuotaExceededError):
        reopened.publish(
            io.BytesIO(b"x"), media_type="text/plain", producer_run="r", provenance={},
        )
    with pytest.raises(UnauthorizedArtifactError):
        b"".join(reopened.open(reference, authorized_runs=["other"]))
    assert b"".join(reopened.open(reference, authorized_runs=["r"])) == b"12345"


def test_interrupted_stream_leaves_no_published_object_or_temp_file(tmp_path):
    store = FileArtifactStore(tmp_path)

    def broken_stream():
        yield b"partial"
        raise OSError("stream interrupted")

    with pytest.raises(OSError, match="interrupted"):
        store.publish(broken_stream(), media_type="text/plain", producer_run="r", provenance={})
    assert list(store.objects.glob("**/*")) == []
    assert list(tmp_path.glob(".artifact-*")) == []


def test_metadata_verification_gc_and_active_run_retention(tmp_path):
    store = FileArtifactStore(tmp_path)
    payload = b"fixture payload"
    active = store.publish(io.BytesIO(payload), media_type="text/plain",
                           producer_run="active", provenance={})
    expired = store.publish(io.BytesIO(b"expired"), media_type="application/octet-stream",
                            producer_run="expired", provenance={})
    store.set_run_active("active", True)

    assert store.verify(active.digest)[0]["status"] == "ok"
    metadata = store.list_artifacts()
    assert [item["digest"] for item in metadata] == sorted(
        [active.digest, expired.digest]
    )
    assert store.garbage_collect() == {
        "removed": [expired.digest], "reclaimed_bytes": len(b"expired")
    }
    assert b"".join(store.open(active)) == payload
    assert not store._path(expired.digest).exists()
