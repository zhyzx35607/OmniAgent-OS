from __future__ import annotations

import pytest
from selective_reexecution import (
    StepManifest,
    canonical_digest,
    capability_decision_fingerprint,
    manifest_from_trace,
    plan_reexecution,
)

from omniagent.capability_sandbox.policy import (
    Capability,
    CapabilityKind,
    Policy,
    PolicyRequest,
    PolicyRule,
)
from omniagent.trace_graph.model import TraceEvent


def manifest(step_id: str, output: str, *, reads=None, determinism="deterministic",
             replay_contract=None) -> StepManifest:
    return StepManifest(
        step_id=step_id,
        input_digest=canonical_digest({"input": step_id}),
        read_set={} if reads is None else reads,
        output_artifacts={f"artifact:{output}": canonical_digest({"output": output})},
        tool_identity="tool@1",
        policy_fingerprint=canonical_digest({"policy": "allow"}),
        determinism=determinism,
        replay_contract=replay_contract,
    )


def test_change_invalidates_only_declared_artifact_descendants() -> None:
    root = manifest("root", "root")
    child = manifest("child", "child", reads={
        "artifact:root": root.output_artifacts["artifact:root"]
    })
    independent = manifest("independent", "independent")
    plan = plan_reexecution(
        [root, child, independent],
        input_digests={"root": canonical_digest({"input": "changed"})},
    )

    assert plan.invalidation_frontier == ("root",)
    assert plan.invalidated_steps == ("root", "child")
    assert plan.reusable_steps == ("independent",)
    assert plan.reexecute_steps == ("root", "child")


def test_cycles_missing_artifacts_and_unsafe_cache_entries_are_reported() -> None:
    left = manifest("left", "left", reads={
        "artifact:right": canonical_digest({"output": "right"})
    })
    right = manifest("right", "right", reads={
        "artifact:left": canonical_digest({"output": "left"})
    })
    blocked = manifest("blocked", "blocked", reads={
        "artifact:left": left.output_artifacts["artifact:left"]
    })
    missing = manifest("missing", "missing", reads={
        "artifact:absent": canonical_digest({"output": "absent"})
    })
    nondeterministic = manifest("random", "random", determinism="nondeterministic")
    side_effecting = manifest("side-effect", "side-effect", determinism="side_effecting")
    safe_nondeterministic = manifest(
        "safe-random", "safe-random", determinism="nondeterministic",
        replay_contract="verified-output-v1",
    )
    plan = plan_reexecution(
        [left, right, blocked, missing, nondeterministic, side_effecting, safe_nondeterministic]
    )

    codes = {item["code"] for item in plan.diagnostics}
    assert {"dependency_cycle", "missing_artifact"} <= codes
    cycle = next(item for item in plan.diagnostics if item["code"] == "dependency_cycle")
    assert cycle["step_ids"] == ["left", "right"]
    assert cycle["blocked_steps"] == ["blocked"]
    assert "random" in plan.reexecute_steps
    assert "side-effect" in plan.reexecute_steps
    assert "safe-random" in plan.reusable_steps
    assert not plan.valid


def test_undeclared_reads_force_conservative_workflow_invalidation() -> None:
    source = manifest("source", "source")
    undeclared = manifest("unknown", "unknown").as_dict()
    undeclared["read_set"] = None
    plan = plan_reexecution(
        [source, undeclared],
        input_digests={"source": canonical_digest({"input": "changed"})},
    )

    assert set(plan.invalidated_steps) == {"source", "unknown"}
    assert "workflow_has_undeclared_reads" in plan.direct_changes["source"]


def test_read_only_trace_and_capability_adapters_fingerprint_decisions() -> None:
    step = manifest("step", "output")
    policy = Policy((PolicyRule(
        "allow-read", "allow", Capability(CapabilityKind.FILESYSTEM, "/tmp/**", ("read",))
    ),))
    decision = policy.evaluate(PolicyRequest("read", CapabilityKind.FILESYSTEM, "/tmp/data"))
    trace = TraceEvent.create(
        run_id="run", sequence=0, event_type="step_finished", wall_time_ns=0,
        monotonic_ns=0, step_id="step", terminal_state="succeeded",
    )

    adapted = manifest_from_trace(trace, step, [decision])
    assert adapted.policy_fingerprint == capability_decision_fingerprint([decision])
    assert adapted.output_artifacts == step.output_artifacts
    with pytest.raises(ValueError, match="successfully completed"):
        manifest_from_trace({**trace.as_dict(), "terminal_state": "failed"}, step)
