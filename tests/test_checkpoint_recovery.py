"""Behavioral proof for checkpoint crash/restart semantics."""

from __future__ import annotations

import pytest

from omniagent.checkpoint_recovery.scenario import run_scenario
from omniagent.checkpoints import Checkpoint, CheckpointStore


def test_crash_restart_skips_committed_side_effect_and_is_deterministic(tmp_path):
    first = run_scenario(tmp_path / "first")
    second = run_scenario(tmp_path / "second")

    assert first == second
    assert first["calls"] == ["receipt"]
    assert first["committed_tasks"] == ["charge", "receipt"]
    assert first["outputs"] == {
        "charge": {"transaction": "tx-001"},
        "receipt": {"sent_for": "tx-001"},
    }
    assert first["tokens"] == 3
    assert first["cost"] == 1.0


def test_store_rejects_tampered_checkpoint_content(tmp_path):
    store = CheckpointStore(tmp_path)
    plan = run_scenario(tmp_path / "scenario")
    assert plan["checkpoint"]
    path = tmp_path / f"{plan['checkpoint']}.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="content hash"):
        store.get(plan["checkpoint"])


def test_checkpoint_document_rejects_unknown_fields():
    with pytest.raises(ValueError, match="invalid checkpoint document"):
        Checkpoint.from_dict({"format_version": 3, "tasks": [], "extra": True})
