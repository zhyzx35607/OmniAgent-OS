from __future__ import annotations

import json
import sys

import pytest

from omniagent.approval_inbox import (
    ApprovalItem,
    ArtifactChange,
    Inbox,
    InvalidTransition,
    record_run_review,
    render_comparison,
)
from omniagent.cli import main
from omniagent.trace import EventLedger


def test_approval_transition_comparison_and_run_review(tmp_path) -> None:
    inbox = Inbox(tmp_path / "approvals.json")
    item = ApprovalItem(
        "approval-1",
        "run-1",
        "draft",
        "Update release notes",
        "The latest checks passed.",
        (ArtifactChange("release.md", "old text", "approved text"),),
    )
    inbox.add(item)

    comparison = render_comparison(inbox.get("approval-1"))
    assert "Reasoning: The latest checks passed." in comparison
    assert "-old text" in comparison and "+approved text" in comparison

    decided = inbox.decide("approval-1", "approve")
    assert decided.status == "approved"
    with pytest.raises(InvalidTransition, match="cannot decide"):
        inbox.decide("approval-1", "reject")

    ledger = EventLedger(tmp_path / "runs.sqlite")
    record_run_review(ledger, decided)
    review = ledger.events("run-1")[0]
    assert review.kind == "run_review"
    assert review.payload["decision_context"]["decision"] == "approve"
    assert review.payload["artifacts"][0]["proposed"] == "approved text"

    rejected = inbox.add(
        ApprovalItem("approval-2", "run-2", None, "Action", "Reason", ())
    )
    assert inbox.decide(rejected.item_id, "reject").status == "rejected"
    changes = inbox.add(
        ApprovalItem("approval-3", "run-3", None, "Action", "Reason", ())
    )
    requested = inbox.decide(changes.item_id, "request_changes", "Clarify the source.")
    assert requested.status == "changes_requested"
    assert requested.note == "Clarify the source."


def test_real_cli_smoke_approves_and_resumes_downstream_run(tmp_path, monkeypatch, capsys) -> None:
    store = tmp_path / "approvals.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["omniagent", "approval-inbox", "smoke", "--store", str(store)],
    )
    main()
    result = json.loads(capsys.readouterr().out)

    assert result["status"] == "passed"
    assert result["decision"] == "approve"
    assert "18 June" in result["comparison"]
    assert "25 June" in result["comparison"]
    assert result["downstream_step"] == "publish"
    assert result["downstream_artifact"] != result["baseline_downstream_artifact"]
    assert result["verified"] is True
    assert set(result["executed_steps"]) == {"draft", "review", "publish"}

    events = EventLedger(tmp_path / "approvals.runs.sqlite").events(result["run_id"])
    assert [event.kind for event in events] == ["run_started", "run_review", "run_resumed"]
