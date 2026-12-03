"""Adapters from inbox decisions to run review and selective execution."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..trace import EventLedger
from .core import ApprovalItem, record_run_review


def record_decision(item: ApprovalItem, ledger_path: str | Path) -> None:
    """Record a human decision in the originating run's review stream."""
    record_run_review(EventLedger(ledger_path), item)


def apply_decision(item: ApprovalItem, ledger_path: str | Path) -> dict[str, Any] | None:
    """Record the decision, then resume the selective workflow when approved."""
    if item.run_context.get("workflow_name") == "folder_task":
        record_decision(item, item.run_context["ledger_path"])
        return {"folder_task_run_id": item.run_context["folder_run_id"]}
    record_decision(item, ledger_path)
    if item.decision != "approve":
        return None
    result = resume_approved(item)
    EventLedger(ledger_path).append(
        item.run_id,
        "run_resumed",
        time.time(),
        {
            "approval_id": item.item_id,
            "executed_steps": result["executed_steps"],
            "downstream_artifact": result["downstream_artifact"],
            "verified": result["verified"],
        },
    )
    return result


def resume_approved(item: ApprovalItem) -> dict[str, Any]:
    """Resume the bundled selective-reexecution workflow with the approved artifact.

    The workflow state is captured in the approval item so the local CLI can continue
    the same run after it has been reopened from disk.
    """
    if item.status != "approved" or item.decision != "approve":
        raise ValueError("only an approved item can resume execution")

    context = item.run_context
    workflow_data = context.get("selective_workflow")
    resume_data = context.get("resume")
    if not isinstance(workflow_data, dict) or not isinstance(resume_data, dict):
        raise ValueError("approval item has no selective workflow continuation")

    from selective_reexecution.planner import plan_reexecution
    from selective_reexecution.synthetic import (
        SyntheticStep,
        SyntheticWorkflow,
        digest_json,
        output_artifact_id,
    )

    steps = tuple(
        SyntheticStep(
            step_id=step["step_id"],
            dependencies=tuple(step.get("dependencies", ())),
            input_value=step["input_value"],
            tool_name=step.get("tool_name", "synthetic.transform"),
            tool_version=step.get("tool_version", "1.0"),
            policy=step.get("policy", "policy-v1"),
            determinism=step.get("determinism", "deterministic"),
            replay_contract=step.get("replay_contract"),
        )
        for step in workflow_data["steps"]
    )
    workflow = SyntheticWorkflow(steps)
    baseline_outputs = workflow_data["baseline_outputs"]
    step_id = resume_data["step_id"]
    artifact_id = resume_data["artifact_id"]
    artifact = next(
        (change for change in item.artifacts if change.artifact_id == artifact_id), None
    )
    if artifact is None:
        raise ValueError(f"approved artifact {artifact_id!r} is missing from the item")

    approved_value = artifact.proposed
    input_digest = digest_json({"value": approved_value})
    plan = plan_reexecution(
        workflow.manifests,
        external_artifacts=workflow.external_artifacts,
        input_digests={step_id: input_digest},
    )
    if not plan.valid:
        raise ValueError(f"cannot resume an invalid selective plan: {plan.diagnostics}")
    outputs = workflow.run_selective(
        plan,
        baseline_outputs,
        input_overrides={step_id: approved_value},
    )
    expected = workflow.run_full(input_overrides={step_id: approved_value})
    downstream_step = resume_data["downstream_step"]
    downstream_artifact = output_artifact_id(downstream_step)
    downstream_value = outputs[downstream_step][downstream_artifact]
    baseline_downstream_value = baseline_outputs[downstream_step][downstream_artifact]
    verified = outputs == expected and downstream_value != baseline_downstream_value
    if not verified:
        raise RuntimeError("selective resume did not match the approved full-run output")
    return {
        "status": "resumed",
        "run_id": item.run_id,
        "approval_id": item.item_id,
        "approved_artifact": {"id": artifact_id, "value": approved_value},
        "executed_steps": list(plan.reexecute_steps),
        "downstream_step": downstream_step,
        "downstream_artifact": downstream_value,
        "baseline_downstream_artifact": baseline_downstream_value,
        "outputs": outputs,
        "verified": verified,
    }
