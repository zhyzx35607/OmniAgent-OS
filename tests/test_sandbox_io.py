import json

import pytest

from omniagent.sandbox_io import (
    CapabilityManifest,
    FileGrant,
    IORequest,
    NetworkGrant,
    SandboxIOBroker,
    replay_jsonl,
)


def test_broker_mediates_files_and_rejects_escape_and_symlink(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    target = root / "data.txt"
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (root / "escape").symlink_to(outside)
    manifest = CapabilityManifest(1, read=(FileGrant(str(root), read=True),),
                                  write=(FileGrant(str(target), write=True),))
    broker = SandboxIOBroker(manifest)
    broker.write_bytes("run-1", str(target), b"ok")
    assert broker.read_bytes("run-1", str(target)) == b"ok"
    assert not broker.authorize(IORequest("run-1", "read", str(root / "escape"))).allowed
    assert not broker.authorize(IORequest("run-1", "read", str(root / "../outside.txt"))).allowed
    assert [row.allowed for row in broker.records] == [True, True, False, False]


def test_network_matching_is_normalized_and_boundary_safe():
    manifest = CapabilityManifest(3, network=(NetworkGrant("example.org", (443,), "https",
                                                            subdomains=True),))
    broker = SandboxIOBroker(manifest)
    assert broker.authorize_network("r", "https://API.example.org/path").allowed
    assert not broker.authorize_network("r", "https://notexample.org/").allowed
    assert not broker.authorize_network("r", "https://example.org:444/").allowed


def test_replay_is_stable_and_reports_policy_revision(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    requests = tmp_path / "requests.jsonl"
    records = [
        {"run_id": "allowed", "operation": "read", "target": str(root / "a"),
         "policy_version": 1},
        {"run_id": "denied", "operation": "write", "target": str(root / "b"),
         "policy_version": 1},
        {"run_id": "traversal", "operation": "read", "target": str(root / "../out"),
         "policy_version": 1},
    ]
    requests.write_text("".join(json.dumps(row) + "\n" for row in records))
    baseline = CapabilityManifest(1, read=(FileGrant(str(root), read=True),))
    candidate = CapabilityManifest(2, read=(), write=(FileGrant(str(root), write=True),))
    first = replay_jsonl(requests, baseline, candidate)
    assert replay_jsonl(requests, baseline, candidate) == first
    report = json.loads(first)
    assert [item["baseline"]["allowed"] for item in report["results"]] == [True, False, False]
    assert report["changes"] == 3
    assert report["results"][2]["baseline"]["reason"] == "path_traversal"


def test_replay_rejects_wrong_policy_version(tmp_path):
    request_file = tmp_path / "requests.jsonl"
    request_file.write_text('{"run_id":"r","operation":"read","target":"/tmp/a",'
                            '"policy_version":2}\n')
    with pytest.raises(ValueError, match="policy_version"):
        replay_jsonl(request_file, CapabilityManifest(1))
