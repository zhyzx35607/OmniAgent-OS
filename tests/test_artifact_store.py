"""High-signal behavior for streaming artifact storage and run integration."""

import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from omniagent.artifact_store import (
    ArtifactRef,
    ArtifactRunContext,
    ArtifactStoreError,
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


def test_verified_range_read_and_explicit_delete(tmp_path):
    store = FileArtifactStore(tmp_path)
    ref = store.publish(io.BytesIO(b"0123456789"), media_type="text/plain",
                        producer_run="r", provenance={})
    assert store.read_range(ref, 3, 7) == b"3456"
    with pytest.raises(ValueError):
        store.read_range(ref, 7, 11)
    store._path(ref.digest).write_bytes(b"012345678X")
    with pytest.raises(IntegrityError):
        store.read_range(ref, 0, 1)
    store._path(ref.digest).write_bytes(b"0123456789")
    assert store.delete(ref.digest) == 10
    assert store.list_artifacts() == []


def test_task_manifests_duplicate_ingest_and_stable_collection_plan(tmp_path):
    store = FileArtifactStore(tmp_path)
    parent = store.publish(io.BytesIO(b"parent"), media_type="text/plain",
                           producer_run="run-parent", task_id="source", provenance={})
    payload = b"same bytes"
    first = store.publish(io.BytesIO(payload), media_type="text/plain", producer_run="run-a",
                          task_id="task-a", provenance={})
    duplicate = store.publish(io.BytesIO(payload), media_type="text/plain", producer_run="run-b",
                              task_id="task-b", provenance={}, parent_digests=[parent.digest])
    orphan = store.publish(io.BytesIO(b"orphan"), media_type="text/plain",
                           producer_run="run-orphan", provenance={})
    assert first.digest == duplicate.digest
    details = store.inspect(first.digest)
    assert {item["task_id"] for item in details["manifests"]} == {"task-a", "task-b"}
    assert any(item["parent_digests"] == [parent.digest] for item in details["manifests"])
    store.set_run_active("run-b", True)
    assert store.collection_plan() == store.collection_plan()
    assert store.collection_plan() == {
        "removed": [orphan.digest], "reclaimed_bytes": len(b"orphan")
    }


def test_cli_ingest_fetch_verify_and_gc_end_to_end(tmp_path):
    store_root = tmp_path / "store"
    original = b"end-to-end fixture\x00payload"
    environment = dict(os.environ)
    source_root = str(Path(__file__).resolve().parents[1] / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (source_root, environment.get("PYTHONPATH")))
    )
    ingest = subprocess.run(
        [sys.executable, "-m", "omniagent.artifact_store.cli", "--store", str(store_root),
         "ingest", "--media-type", "application/octet-stream", "--producer-run", "fixture"],
        input=original, capture_output=True, check=True, env=environment,
    )
    ref = json.loads(ingest.stdout)["reference"]
    duplicate = subprocess.run(
        [sys.executable, "-m", "omniagent.artifact_store.cli", "--store", str(store_root),
         "ingest", "--media-type", "application/octet-stream", "--producer-run", "fixture"],
        input=original, capture_output=True, check=True, env=environment,
    )
    assert json.loads(duplicate.stdout)["reference"]["digest"] == ref["digest"]
    reference_file = tmp_path / "reference.json"
    reference_file.write_text(json.dumps(ref))
    store = FileArtifactStore(store_root)
    store.set_run_active("fixture", True)
    fetched = tmp_path / "fetched.bin"
    subprocess.run(
        [sys.executable, "-m", "omniagent.artifact_store.cli", "--store", str(store_root),
         "fetch", "--reference", str(reference_file), "--output", str(fetched)],
        capture_output=True, check=True, env=environment,
    )
    assert fetched.read_bytes() == original
    verified = subprocess.run(
        [sys.executable, "-m", "omniagent.artifact_store.cli", "--store", str(store_root),
         "verify", "--digest", ref["digest"]], capture_output=True, check=True, env=environment,
    )
    assert json.loads(verified.stdout)["artifacts"][0]["status"] == "ok"
    assert store.garbage_collect() == {"removed": [], "reclaimed_bytes": 0}
    store.set_run_active("fixture", False)
    assert store.garbage_collect() == {"removed": [ref["digest"]], "reclaimed_bytes": len(original)}


def test_index_updates_are_serialized_across_store_instances(tmp_path):
    stores = [FileArtifactStore(tmp_path) for _ in range(2)]
    payloads = [f"payload-{index}".encode() for index in range(12)]

    def publish(index):
        return stores[index % 2].publish(
            io.BytesIO(payloads[index]), media_type="text/plain", producer_run=f"run-{index}",
            provenance={},
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        references = list(pool.map(publish, range(len(payloads))))
    listed = stores[0].list_artifacts()
    assert {item["digest"] for item in listed} == {ref.digest for ref in references}
    assert all(
        stores[index % 2].verify(reference.digest)[0]["status"] == "ok"
        for index, reference in enumerate(references)
    )


def test_sqlite_index_keeps_distinct_run_step_provenance_and_deterministic_lineage(tmp_path):
    store = FileArtifactStore(tmp_path)
    root = store.publish(io.BytesIO(b"root"), media_type="text/plain",
                         producer_run="run-root", task_id="source", provenance={})
    shared_a = store.publish(io.BytesIO(b"shared"), media_type="text/plain",
                             producer_run="run-a", task_id="produce", provenance={"n": 1},
                             parent_digests=[root.digest])
    shared_b = store.publish(io.BytesIO(b"shared"), media_type="text/plain",
                             producer_run="run-b", task_id="produce", provenance={"n": 2},
                             parent_digests=[root.digest])
    leaf = store.publish(io.BytesIO(b"leaf"), media_type="application/json",
                         producer_run="run-c", task_id="consume", provenance={},
                         parent_digests=[shared_a.digest])

    assert shared_a.digest == shared_b.digest
    details = store.inspect(shared_a.digest)
    assert {(item["producer_run"], item["step_id"], item["provenance"]["n"])
            for item in details["manifests"]} == {
                ("run-a", "produce", 1), ("run-b", "produce", 2)
            }
    lineage = store.lineage(leaf.digest)
    assert [item["digest"] for item in lineage["artifacts"]] == [shared_a.digest, root.digest]
    assert lineage["paths"] == {
        shared_a.digest: [leaf.digest, shared_a.digest],
        root.digest: [leaf.digest, shared_a.digest, root.digest],
    }
    with sqlite3.connect(store.index_path) as database:
        tables = {row[0] for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables >= {"artifacts", "runs", "artifact_references", "artifact_parents"}
    shared_lineage = store.lineage(shared_a.digest)
    assert [item["digest"] for item in shared_lineage["artifacts"]] == [root.digest]
    assert shared_lineage["paths"] == {root.digest: [shared_a.digest, root.digest]}
    assert root.digest != shared_a.digest


def test_lineage_rejects_missing_parent_and_cycles(tmp_path):
    store = FileArtifactStore(tmp_path)
    parent = store.publish(io.BytesIO(b"parent"), media_type="text/plain",
                           producer_run="r", provenance={})
    child = store.publish(io.BytesIO(b"child"), media_type="text/plain",
                          producer_run="r", provenance={}, parent_digests=[parent.digest])
    with pytest.raises(ValueError, match="cycle"):
        store.publish(io.BytesIO(b"parent"), media_type="text/plain",
                      producer_run="r-retry", provenance={},
                      parent_digests=[child.digest])
    with pytest.raises(ArtifactStoreError, match="parent artifact not found"):
        store.publish(io.BytesIO(b"unlinked"), media_type="text/plain",
                      producer_run="r", provenance={},
                      parent_digests=["sha256:" + "e" * 64])

    with sqlite3.connect(store.index_path) as database:
        database.execute("PRAGMA foreign_keys = OFF")
        database.execute(
            "INSERT INTO artifact_parents(reference_id, parent_digest, ordinal) "
            "SELECT reference_id, ?, 1 FROM artifact_references WHERE digest = ?",
            (child.digest, child.digest),
        )
    with pytest.raises(IntegrityError, match="cycle"):
        store.lineage(child.digest)

    with sqlite3.connect(store.index_path) as database:
        database.execute("DELETE FROM artifact_parents WHERE parent_digest = ?", (child.digest,))
        database.execute("PRAGMA foreign_keys = OFF")
        database.execute(
            "INSERT INTO artifact_parents(reference_id, parent_digest, ordinal) "
            "SELECT reference_id, ?, 1 FROM artifact_references WHERE digest = ?",
            ("sha256:" + "f" * 64, child.digest),
        )
    with pytest.raises(IntegrityError, match="missing parent"):
        store.lineage(child.digest)


def test_legacy_json_index_migrates_run_step_and_parent_metadata(tmp_path):
    original = FileArtifactStore(tmp_path)
    parent = original.publish(io.BytesIO(b"legacy parent"), media_type="text/plain",
                              producer_run="legacy-run", task_id="source", provenance={})
    child = original.publish(io.BytesIO(b"legacy child"), media_type="text/plain",
                             producer_run="legacy-run", task_id="derive", provenance={},
                             parent_digests=[parent.digest])
    state = original._read_index()
    (tmp_path / "index.json").write_text(json.dumps({
        "schema_version": 1, "artifacts": state["artifacts"], "runs": state["runs"]
    }))
    original.index_path.unlink()

    migrated = FileArtifactStore(tmp_path)
    assert migrated.index_path.exists()
    assert migrated.inspect(child.digest)["manifests"][0]["step_id"] == "derive"
    assert migrated.lineage(child.digest)["artifacts"][0]["digest"] == parent.digest


def test_cli_two_run_duplicate_ingest_and_gc_dry_run_preserves_active_references(tmp_path):
    store_root = tmp_path / "store"
    payload = b"shared across agent runs"
    source_root = str(Path(__file__).resolve().parents[1] / "src")
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(
        filter(None, (source_root, os.environ.get("PYTHONPATH")))
    )}

    def invoke(arguments, input_bytes):
        return subprocess.run(
            [sys.executable, "-m", "omniagent.artifact_store.cli", "--store",
             str(store_root), *arguments], input=input_bytes, capture_output=True, check=True,
            env=environment,
        ).stdout

    first = json.loads(invoke(
        ["ingest", "--media-type", "text/plain", "--producer-run", "run-a",
         "--step-id", "write-a", "--provenance", '{"origin":"run-a"}'], payload
    ))["reference"]
    second = json.loads(invoke(
        ["ingest", "--media-type", "text/plain", "--producer-run", "run-b",
         "--step-id", "write-b", "--provenance", '{"origin":"run-b"}'], payload
    ))["reference"]
    assert first["digest"] == second["digest"]

    child = json.loads(invoke(
        ["ingest", "--media-type", "text/plain", "--producer-run", "run-c",
         "--step-id", "derive", "--parent-digest", first["digest"]], b"derived"
    ))["reference"]
    store = FileArtifactStore(store_root)
    assert {(item["producer_run"], item["provenance"]["origin"])
            for item in store.inspect(first["digest"])["manifests"]} == {
                ("run-a", "run-a"), ("run-b", "run-b")
    }
    lineage = json.loads(invoke(["lineage", "--digest", child["digest"]], b""))
    assert [item["digest"] for item in lineage["artifacts"]] == [first["digest"]]
    store.set_run_active("run-c", True)
    dry_run = subprocess.run(
        [sys.executable, "-m", "omniagent.artifact_store.cli", "--store", str(store_root),
         "gc", "--dry-run"], capture_output=True, check=True, env=environment,
    )
    plan = json.loads(dry_run.stdout)
    assert plan["dry_run"] is True
    assert plan["removed"] == []
    assert plan["reclaimed_bytes"] == 0
    assert store.verify(first["digest"])[0]["status"] == "ok"
