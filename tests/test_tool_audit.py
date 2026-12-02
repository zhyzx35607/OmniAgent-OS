"""Behavior tests for canonical, redacted tool audit chains and CLI evidence."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from omniagent.tool_audit import AuditChain, verify_chain
from omniagent.tool_audit.chain import canonical_line


def _fixture(path, records):
    path.write_bytes(b"".join(canonical_line(record) for record in records))


def test_redacted_chain_round_trips_and_cli_reports_integrity_evidence(tmp_path):
    chain = AuditChain()
    chain.append(run_id="run-1", parent_run_id="parent-1", tool_name="search",
                 inputs={"query": "private", "region": "west"},
                 policy={"decision": "allow"}, output={"count": 2},
                 redact={"inputs.query"})
    chain.append(run_id="run-1", parent_run_id="parent-1", tool_name="search",
                 inputs={"query": "next"}, policy={"decision": "allow"}, output={"count": 3})
    assert chain.records[0]["inputs"]["query"] == {"$redacted": True}
    assert verify_chain(chain.records).valid

    source = tmp_path / "valid.jsonl"
    _fixture(source, chain.records)
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    verified = subprocess.run([sys.executable, "-m", "omniagent.tool_audit.cli",
                               "verify", str(source)], capture_output=True, text=True,
                              env=environment)
    assert verified.returncode == 0
    assert json.loads(verified.stdout)["valid"] is True

    for name, records, broken_index in (
        ("reordered", list(reversed(chain.records)), 0),
        ("modified", [{**chain.records[0], "output": {"count": 99}}, chain.records[1]], 0),
        ("truncated", chain.records[:1], None),
    ):
        path = tmp_path / f"{name}.jsonl"
        _fixture(path, records)
        checked = subprocess.run([sys.executable, "-m", "omniagent.tool_audit.cli",
                                  "verify", str(path)], capture_output=True, text=True,
                                 env=environment)
        evidence = json.loads(checked.stdout)
        if name == "truncated":
            assert checked.returncode == 0 and evidence["valid"] is True
        else:
            assert checked.returncode == 2
            assert evidence["valid"] is False and evidence["broken_index"] == broken_index


def test_file_backed_append_reopens_verified_chain(tmp_path):
    path = tmp_path / "chain.jsonl"
    chain = AuditChain(path)
    chain.append(run_id="r", parent_run_id=None, tool_name="fetch", inputs={},
                 policy={"decision": "deny"}, output=None)
    reopened = AuditChain(path)
    assert reopened.verify().valid
    assert reopened.records == chain.records
