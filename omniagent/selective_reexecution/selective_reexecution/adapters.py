"""Read-only projections from existing trace records and capability decisions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from typing import Any

from .manifest import StepManifest, digest_json


def _record_dict(record: Any) -> dict[str, Any]:
    if isinstance(record, Mapping):
        return deepcopy(dict(record))
    for method_name in ("to_dict", "as_dict"):
        method = getattr(record, method_name, None)
        if callable(method):
            value = method()
            if isinstance(value, Mapping):
                return deepcopy(dict(value))
    if is_dataclass(record):
        value = asdict(record)
        if isinstance(value, Mapping):
            return deepcopy(dict(value))
    raise ValueError("trace record must be a mapping or expose to_dict/as_dict")


def trace_record_view(record: Any) -> dict[str, Any]:
    """Return a detached mapping view of a trace record without modifying it."""
    return _record_dict(record)


def capability_decision_view(decision: Any) -> dict[str, Any]:
    """Project an existing capability decision into JSON-compatible trace data."""
    value = _record_dict(decision)
    if "decision" in value and isinstance(value["decision"], Mapping):
        value = dict(value["decision"])
    allowed = value.get("allowed")
    if allowed is None and isinstance(value.get("outcome"), str):
        allowed = value["outcome"] in {"allow", "allowed", "permit"}
    return {
        "step_id": value.get("step_id"),
        "allowed": allowed,
        "reason": value.get("reason"),
        "policy_fingerprint": value.get("policy_fingerprint"),
        "token_id": value.get("token_id"),
        "matched_rules": list(value.get("matched_rules", ())),
    }


def manifests_from_trace_records(
    records: Sequence[Any], *, capability_decisions: Sequence[Any] = ()
) -> tuple[StepManifest, ...]:
    """Adapt rich trace manifests or conservatively represent trace-only steps.

    Existing event schemas often omit artifact and read-set declarations. Those steps
    remain explicitly undeclared and nondeterministic so a planner cannot reuse them.
    """
    decisions_by_step: dict[str, list[str]] = defaultdict(list)
    for decision in capability_decisions:
        view = capability_decision_view(decision)
        step_id, fingerprint = view["step_id"], view["policy_fingerprint"]
        if isinstance(step_id, str) and isinstance(fingerprint, str) and fingerprint:
            decisions_by_step[step_id].append(fingerprint)

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        value = _record_dict(record)
        embedded = value.get("step_manifest", value.get("manifest"))
        if isinstance(embedded, Mapping):
            manifest = StepManifest.from_dict(embedded)
            grouped[manifest.step_id].append({"manifest": manifest})
            continue
        step_id = value.get("step_id")
        if isinstance(step_id, str) and step_id:
            grouped[step_id].append(value)

    manifests = []
    for step_id, events in sorted(grouped.items()):
        embedded = next((event["manifest"] for event in events if "manifest" in event), None)
        if embedded is not None:
            manifests.append(embedded)
            continue
        event_ids = sorted(
            event[key]
            for event in events
            for key in ("event_id", "id")
            if isinstance(event.get(key), str)
        )
        inputs = next((event["inputs"] for event in events if "inputs" in event), None)
        reads = next(
            (event["reads"] for event in events if isinstance(event.get("reads"), Mapping)), {}
        )
        outputs = next(
            (event["outputs"] for event in events if isinstance(event.get("outputs"), Mapping)),
            {},
        )
        tool_name = next(
            (event["tool_name"] for event in events if isinstance(event.get("tool_name"), str)),
            "unknown",
        )
        fingerprints = sorted(set(decisions_by_step.get(step_id, ())))
        policy = next(
            (event["policy_fingerprint"] for event in events
             if isinstance(event.get("policy_fingerprint"), str) and event["policy_fingerprint"]),
            None,
        )
        if policy is None:
            policy = fingerprints[0] if len(fingerprints) == 1 else (
                digest_json(fingerprints) if fingerprints else "unknown"
            )
        full_manifest = next(
            (event for event in events
             if {"input_digest", "tool_version", "determinism"} <= event.keys()),
            None,
        )
        if full_manifest is not None:
            snapshot = {
                "schema_version": full_manifest.get("manifest_schema_version", 1),
                "step_id": step_id,
                "input_digest": full_manifest["input_digest"],
                "reads": full_manifest.get("reads", {}),
                "outputs": full_manifest.get("outputs", {}),
                "tool_name": full_manifest.get("tool_name", tool_name),
                "tool_version": full_manifest["tool_version"],
                "policy_fingerprint": full_manifest.get("policy_fingerprint", policy),
                "determinism": full_manifest["determinism"],
                "reads_declared": full_manifest.get("reads_declared", False),
                "replay_contract": full_manifest.get("replay_contract"),
            }
            if "inputs" in full_manifest:
                snapshot["inputs"] = full_manifest["inputs"]
            manifests.append(StepManifest.from_dict(snapshot))
            continue
        if inputs is None:
            inputs = {"trace_event_ids": event_ids, "step_id": step_id}
        manifests.append(StepManifest.create(
            step_id=step_id,
            inputs=inputs,
            reads=reads,
            outputs=outputs,
            tool_name=tool_name,
            tool_version="unknown",
            policy_fingerprint=policy,
            determinism="nondeterministic",
            reads_declared=False,
        ))
    return tuple(manifests)
