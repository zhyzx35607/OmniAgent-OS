"""Read-only adapters from existing trace and capability decision records."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any

from .model import StepManifest, canonical_digest


def manifest_from_trace(
    trace_record: Any,
    manifest: StepManifest | Mapping[str, Any],
    capability_decisions: Iterable[Any] = (),
) -> StepManifest:
    """Validate completed trace identity and attach a fingerprint of its capability decisions.

    This adapter only reads existing records. It never invokes tools or alters trace objects.
    ``manifest`` supplies the artifact and determinism evidence absent from generic trace events.
    """
    step = StepManifest.from_dict(manifest)
    record = _record_dict(trace_record)
    step_id = record.get("step_id", record.get("agent_id"))
    if step_id != step.step_id:
        raise ValueError(f"trace record step {step_id!r} does not match manifest {step.step_id!r}")
    event_type = record.get("event_type")
    terminal_state = record.get("terminal_state")
    outcome = record.get("outcome")
    if event_type is not None:
        completed = event_type == "step_finished" and terminal_state == "succeeded"
    else:
        completed = outcome in {"success", "succeeded", "ok"}
    if not completed:
        raise ValueError("selective reexecution requires a successfully completed trace record")

    decisions = tuple(_decision_dict(item) for item in capability_decisions)
    if decisions:
        return replace(step, policy_fingerprint=canonical_digest(sorted(
            decisions, key=lambda item: canonical_digest(item)
        )))
    return step


def capability_decision_fingerprint(decisions: Iterable[Any]) -> str:
    """Hash stable decision outcomes together with the policy fingerprints that produced them."""
    normalized = [_decision_dict(item) for item in decisions]
    return canonical_digest(sorted(normalized, key=lambda item: canonical_digest(item)))


def _record_dict(record: Any) -> Mapping[str, Any]:
    if isinstance(record, Mapping):
        return record
    for method_name in ("as_dict", "to_dict"):
        method = getattr(record, method_name, None)
        if callable(method):
            value = method()
            if isinstance(value, Mapping):
                return value
    raise ValueError("trace record must be a mapping or expose as_dict()/to_dict()")


def _decision_dict(decision: Any) -> dict[str, Any]:
    if isinstance(decision, Mapping):
        values = decision
    else:
        method = getattr(decision, "to_dict", None)
        if callable(method):
            values = method()
        elif hasattr(decision, "__dataclass_fields__"):
            values = {name: getattr(decision, name) for name in decision.__dataclass_fields__}
        else:
            values = {
                name: getattr(decision, name)
                for name in ("allowed", "outcome", "reason", "policy_fingerprint", "rule_id")
                if hasattr(decision, name)
            }
    if not isinstance(values, Mapping):
        raise ValueError("capability decision must expose a mapping")
    fingerprint = values.get("policy_fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        raise ValueError("capability decision has no policy fingerprint")
    # Keep only decision provenance that affects authorization. Explanations may contain
    # timestamps or request-specific noise and should not destabilize a reusable plan.
    normalized: dict[str, Any] = {"policy_fingerprint": fingerprint}
    for key in ("allowed", "outcome", "rule_id", "reason"):
        if key in values:
            normalized[key] = values[key]
    return normalized
