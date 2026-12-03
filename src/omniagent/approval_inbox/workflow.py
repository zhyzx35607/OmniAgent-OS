"""Approval-gated example that resumes the existing selective DAG runner."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from ..trace import EventLedger
from .adapters import apply_decision
from .core import ApprovalItem, ArtifactChange, Inbox, render_comparison

CURRENT_DRAFT = "# Launch brief\n\nThe service opens to customers on 18 June.\n"
PROPOSED_DRAFT = "# Launch brief\n\nThe service opens to customers on 25 June.\n"


def create_demo_item(
    inbox: Inbox,
    *,
    ledger_path: str | Path | None = None,
    item_id: str | None = None,
    run_id: str | None = None,
) -> ApprovalItem:
    """Persist a pending draft change with its three-step run context."""
    from selective_reexecution.synthetic import SyntheticStep, SyntheticWorkflow

    workflow = SyntheticWorkflow(
        (
            SyntheticStep("draft", (), CURRENT_DRAFT),
            SyntheticStep("review", ("draft",), 2),
            SyntheticStep("publish", ("review",), 3),
        )
    )
    outputs = workflow.run_full()
    created_run = run_id or f"approval-demo-{uuid.uuid4().hex[:12]}"
    steps = [
        {
            "step_id": step.step_id,
            "dependencies": list(step.dependencies),
            "input_value": step.input_value,
            "tool_name": step.tool_name,
            "tool_version": step.tool_version,
            "policy": step.policy,
            "determinism": step.determinism,
            "replay_contract": step.replay_contract,
        }
        for step in workflow.steps
    ]
    context = {
        "workflow_name": "approval-inbox-report-publish",
        "completed_steps": ["draft"],
        "pending_steps": ["review", "publish"],
        "selective_workflow": {"steps": steps, "baseline_outputs": outputs},
        "resume": {
            "step_id": "draft",
            "artifact_id": "input:draft",
            "downstream_step": "publish",
        },
    }
    item = ApprovalItem(
        item_id=item_id or f"approval-{uuid.uuid4().hex[:12]}",
        run_id=created_run,
        step_id="draft",
        action="Update the launch brief before publication",
        reason=(
            "The launch date changed. Review the proposed draft before the review and "
            "publication steps continue."
        ),
        artifacts=(ArtifactChange("input:draft", CURRENT_DRAFT, PROPOSED_DRAFT),),
        run_context=context,
    )
    inbox.add(item)
    if ledger_path is not None:
        EventLedger(ledger_path).append(
            created_run,
            "run_started",
            time.time(),
            {
                "workflow": context["workflow_name"],
                "completed_steps": context["completed_steps"],
                "pending_steps": context["pending_steps"],
                "baseline_outputs": outputs,
            },
        )
    return item


def run_smoke(
    store_path: str | Path,
    *,
    ledger_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create, inspect, approve, and resume a local example run end to end."""
    inbox = Inbox(store_path)
    ledger = ledger_path or f"{store_path}.runs.sqlite"
    item = create_demo_item(inbox, ledger_path=ledger)
    pending = inbox.pending()
    if item not in pending:
        raise RuntimeError("new proposal did not appear in the pending inbox")
    item = inbox.get(item.item_id)
    comparison = render_comparison(item)
    if "18 June" not in comparison or "25 June" not in comparison:
        raise RuntimeError("approval comparison did not include current and proposed content")
    approved = inbox.decide(item.item_id, "approve", "Reviewed the revised launch date.")
    result = apply_decision(approved, ledger)
    if result is None:
        raise RuntimeError("approval did not resume the workflow")
    return {
        "comparison": comparison,
        "pending_count_at_review": len(pending),
        "decision": approved.decision,
        **result,
    }
