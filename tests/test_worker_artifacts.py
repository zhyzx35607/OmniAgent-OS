"""Behavioral coverage for validated worker artifact exchange."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omniagent.artifact_store import (
    FileArtifactStore,
    IntegrityError,
    SizeLimitError,
)
from omniagent.worker_artifacts import ArtifactManifest, TransferBudget, WorkerArtifactExchange


def test_worker_publish_fetch_identity_and_aggregate_budget(tmp_path):
    store = FileArtifactStore(tmp_path, max_artifact_bytes=64)
    exchange = WorkerArtifactExchange(store, max_transfer_bytes=32)
    manifest = exchange.publish(
        [b"first", b"-artifact"],
        media_type="application/octet-stream",
        producer_run="worker-a",
        provenance={"task": "tool-output"},
        provenance_links=("sha256:" + "a" * 64,),
    )
    budget = TransferBudget(24)
    assert b"".join(exchange.fetch(manifest, budget=budget, chunk_size=3)) == b"first-artifact"
    assert budget.transferred == manifest.byte_length
    with pytest.raises(ValueError, match="aggregate"):
        b"".join(exchange.fetch(manifest, budget=budget))
    restored = ArtifactManifest.from_dict(manifest.to_dict())
    assert restored == manifest
    tampered = manifest.to_dict()
    tampered["byte_length"] += 1
    with pytest.raises(IntegrityError, match="length"):
        b"".join(exchange.fetch(ArtifactManifest.from_dict(tampered)))


def test_worker_fetch_detects_corrupt_blob_and_configured_limits(tmp_path):
    store = FileArtifactStore(tmp_path, max_artifact_bytes=8)
    exchange = WorkerArtifactExchange(store, max_transfer_bytes=8)
    with pytest.raises(SizeLimitError):
        exchange.publish(
            [b"1234", b"56789"], media_type="text/plain", producer_run="r", provenance={}
        )
    manifest = exchange.publish(
        [b"12345678"], media_type="text/plain", producer_run="r", provenance={}
    )
    store._path(manifest.digest).write_bytes(b"87654321")
    with pytest.raises(IntegrityError, match="digest"):
        b"".join(exchange.fetch(manifest))


def test_jsonl_cli_round_trip_is_canonical_and_repeatable(tmp_path):
    store = tmp_path / "store"
    manifest_path = tmp_path / "manifest.json"
    payload = b"deterministic payload" * 5
    base = [sys.executable, "-m", "omniagent.worker_artifacts.cli", "--store", str(store)]

    # The source checkout is available through pytest's configured pythonpath.
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}

    def invoke(command, *, input_bytes=None):
        return subprocess.run(
            [*base, *command], input=input_bytes, capture_output=True, check=True, env=env
        ).stdout

    ingest_args = [
        "ingest",
        "--media-type",
        "text/plain",
        "--producer-run",
        "cli-run",
        "--provenance",
        '{"task":"roundtrip"}',
    ]
    first_report = invoke(ingest_args, input_bytes=payload)
    second_report = invoke(ingest_args, input_bytes=payload)
    assert first_report == second_report
    record = json.loads(first_report)
    manifest = ArtifactManifest.from_dict(record["manifest"])
    manifest_path.write_text(json.dumps(manifest.to_dict(), sort_keys=True))
    expected_verify = invoke(["verify", "--manifest", str(manifest_path)])
    assert json.loads(expected_verify)["status"] == "ok"
    assert invoke(["verify", "--manifest", str(manifest_path)]) == expected_verify
    inspect = json.loads(invoke(["inspect", "--manifest", str(manifest_path)]))
    assert inspect["manifest"] == manifest.to_dict()
