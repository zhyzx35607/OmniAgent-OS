"""Typed trace normalization and stable report models for run comparisons."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any


def canonical(value: object) -> str:
    """Encode JSON values deterministically, rejecting values JSON cannot represent."""
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError("trace values must contain finite JSON data") from error


@dataclass(frozen=True, slots=True)
class IdentityRules:
    """Choose stable record fields used to match events between runs.

    By default, agent, tool, event kind, and action inputs identify an event. The
    `identity_fields` option replaces action-input inference with an explicit list
    of fields. Field names may be dotted paths into payloads or record envelopes.
    """

    ignored_fields: tuple[str, ...] = (
        "run_id",
        "timestamp",
        "timestamp_ns",
        "sequence",
        "event_id",
        "causal_id",
    )
    agent_field: str = "agent"
    step_field: str | None = "step_id"
    tool_field: str = "tool"
    identity_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for label, value in (
            ("agent_field", self.agent_field),
            ("tool_field", self.tool_field),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{label} must be a non-empty field name")
        if self.step_field is not None and (
            not isinstance(self.step_field, str) or not self.step_field
        ):
            raise ValueError("step_field must be a non-empty field name or None")
        if any(not isinstance(field, str) or not field for field in self.ignored_fields):
            raise ValueError("ignored_fields must contain non-empty field names")
        if any(not isinstance(field, str) or not field for field in self.identity_fields):
            raise ValueError("identity_fields must contain non-empty field names")


@dataclass(frozen=True, slots=True)
class NormalizedAction:
    index: int
    identity: str
    agent: str
    step: str
    tool: str | None
    kind: str
    outcome: Any
    elapsed: float | None
    timestamp_ns: int | None
    timestamp_offset: float | None
    inputs: dict[str, Any]
    resources: dict[str, Any]
    dependencies: tuple[str, ...]
    raw: dict[str, Any]
    semantic_key: str


_AGENT_ALIASES = ("agent", "agent_id", "worker_id")
_STEP_ALIASES = ("step_id", "step", "task_step")
_TOOL_ALIASES = ("tool", "tool_name")
_OUTCOME_FIELDS = (
    "result",
    "tool_result",
    "tool_output",
    "outcome",
    "status",
    "error",
    "response",
    "output",
    "observation",
    "decision",
)
_RESOURCE_CONTAINER_FIELDS = ("resources", "metrics", "usage")
_ACTION_METADATA = {
    "kind",
    "type",
    "event",
    "record_type",
    "action_id",
    "call_id",
    "tool_call_id",
    "event_id",
    "run_id",
    "span_id",
    "parent_id",
    "parent_span_id",
    "causal_id",
    "sequence",
    "timestamp",
    "timestamp_ns",
    "start_time",
    "end_time",
    "start_ns",
    "end_ns",
    "duration",
    "duration_ms",
    "duration_ns",
    "elapsed",
    "elapsed_seconds",
    "elapsed_ms",
    "duration_us",
    "latency",
    "latency_ms",
    "execution_time_ms",
    "result",
    "tool_result",
    "outcome",
    "status",
    "error",
    "response",
    "output",
    "tool_output",
    "observation",
    "decision",
    "resources",
    "metrics",
    "usage",
    "depends_on",
    "dependencies",
    "parents",
    "parent_ids",
    "links",
    "caused_by",
}
_RESOURCE_PREFIXES = ("resource_",)
_RESOURCE_FIELDS = {
    "tokens",
    "input_tokens",
    "output_tokens",
    "prompt_tokens",
    "completion_tokens",
    "cpu_ms",
    "cpu_time_ms",
    "cpu_time_ns",
    "memory_bytes",
    "peak_memory_bytes",
    "disk_bytes",
    "cost",
    "request_count",
}


def _path_value(mapping: dict[str, Any], field: str) -> object | None:
    value: object = mapping
    for part in field.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _field_value(
    record: dict[str, Any], payload: dict[str, Any], configured: str, aliases: tuple[str, ...]
) -> object | None:
    for field in (configured, *aliases):
        value = _path_value(payload, field)
        if value is None:
            value = _path_value(record, field)
        if value is not None:
            return value
    return None


def _kind(record: dict[str, Any], payload: dict[str, Any]) -> str:
    value = next(
        (
            source[field]
            for source in (record, payload)
            for field in ("kind", "type", "event", "record_type")
            if field in source
        ),
        "action",
    )
    if not isinstance(value, str) or not value:
        raise ValueError("record kind must be a non-empty string")
    return {
        "tool.called": "tool.call",
        "tool_call": "tool.call",
        "tool.started": "tool.call",
        "tool_started": "tool.call",
        "tool.completed": "tool.result",
        "tool.error": "tool.result",
        "tool_finished": "tool.result",
        "tool_result": "tool.result",
        "result": "tool.result",
    }.get(value, value)


def _finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError(f"{field} must be a finite non-negative number") from error
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be a finite non-negative number")
    return number


def _elapsed(
    record: dict[str, Any], payload: dict[str, Any], ignored_fields: tuple[str, ...]
) -> float | None:
    for field, scale in (
        ("duration_ns", 1_000_000_000),
        ("duration_us", 1_000_000),
        ("duration_ms", 1_000),
        ("elapsed_ms", 1_000),
        ("latency_ms", 1_000),
        ("execution_time_ms", 1_000),
        ("elapsed", 1),
        ("elapsed_seconds", 1),
        ("duration", 1),
        ("latency", 1),
    ):
        if field in ignored_fields:
            continue
        value = payload.get(field, record.get(field))
        if value is not None:
            return _finite_number(value, field) / scale
    start = None if "start_ns" in ignored_fields else payload.get(
        "start_ns", record.get("start_ns")
    )
    end = None if "end_ns" in ignored_fields else payload.get("end_ns", record.get("end_ns"))
    if start is not None and end is not None:
        start_value = _finite_number(start, "start_ns")
        end_value = _finite_number(end, "end_ns")
        if end_value < start_value:
            raise ValueError("end_ns precedes start_ns")
        return (end_value - start_value) / 1_000_000_000
    start = None if "start_time" in ignored_fields else payload.get(
        "start_time", record.get("start_time")
    )
    end = None if "end_time" in ignored_fields else payload.get("end_time", record.get("end_time"))
    if start is not None and end is not None:
        start_value = _finite_number(start, "start_time")
        end_value = _finite_number(end, "end_time")
        if end_value < start_value:
            raise ValueError("end_time precedes start_time")
        return end_value - start_value
    return None


def _timestamp_nanoseconds(record: dict[str, Any], payload: dict[str, Any]) -> int | None:
    timestamp_ns = payload.get("timestamp_ns", record.get("timestamp_ns"))
    if timestamp_ns is not None:
        if isinstance(timestamp_ns, int) and not isinstance(timestamp_ns, bool):
            if timestamp_ns < 0:
                raise ValueError("timestamp_ns must be a finite non-negative number")
            return timestamp_ns
        return round(_finite_number(timestamp_ns, "timestamp_ns"))
    timestamp = payload.get("timestamp", record.get("timestamp"))
    if timestamp is None:
        return None
    nanoseconds = _finite_number(timestamp, "timestamp") * 1_000_000_000
    if not math.isfinite(nanoseconds):
        raise ValueError("timestamp is outside the supported range")
    return round(nanoseconds)


def _resources(
    record: dict[str, Any], payload: dict[str, Any], ignored_fields: tuple[str, ...]
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field in _RESOURCE_CONTAINER_FIELDS:
        if field in ignored_fields:
            continue
        value = payload.get(field, record.get(field))
        if value is not None:
            if not isinstance(value, dict):
                raise ValueError(f"{field} must be an object")
            result.update(
                {
                    key: item
                    for key, item in value.items()
                    if key not in ignored_fields and f"{field}.{key}" not in ignored_fields
                }
            )
    for source in (record, payload):
        for key, value in source.items():
            if (key in _RESOURCE_FIELDS or key.startswith(_RESOURCE_PREFIXES)) and (
                key not in ignored_fields
            ):
                result[key] = value
    canonical(result)
    return result


def _dependencies(record: dict[str, Any], payload: dict[str, Any]) -> tuple[str, ...]:
    values: list[str] = []
    for field in (
        "depends_on",
        "dependencies",
        "parents",
        "parent_ids",
        "parent_id",
        "parent_span_id",
        "links",
        "caused_by",
    ):
        value = payload.get(field, record.get(field))
        if value is None:
            continue
        candidates = value if isinstance(value, (list, tuple, set)) else (value,)
        for candidate in candidates:
            if isinstance(candidate, dict):
                candidate = next(
                    (
                        candidate[key]
                        for key in ("event_id", "span_id", "action_id", "step_id", "id")
                        if key in candidate
                    ),
                    None,
                )
            if not isinstance(candidate, (str, int)) or isinstance(candidate, bool):
                raise ValueError(f"{field} entries must be strings or integers")
            values.append(str(candidate))
    return tuple(sorted(set(values)))


def _is_resource_field(field: str) -> bool:
    return field in _RESOURCE_FIELDS or field.startswith(_RESOURCE_PREFIXES)


def _filter_ignored_value(value: object, prefix: str, ignored_fields: tuple[str, ...]) -> object:
    if isinstance(value, dict):
        return _filter_ignored_mapping(value, prefix, ignored_fields)
    if isinstance(value, list):
        return [_filter_ignored_value(item, prefix, ignored_fields) for item in value]
    return value


def _filter_ignored_mapping(
    mapping: dict[str, Any], prefix: str, ignored_fields: tuple[str, ...]
) -> dict[str, Any]:
    filtered: dict[str, Any] = {}
    for key, value in mapping.items():
        path = f"{prefix}.{key}" if prefix else key
        if path in ignored_fields:
            continue
        filtered[key] = _filter_ignored_value(value, path, ignored_fields)
    return filtered


def _action_fields(
    record: dict[str, Any], payload: dict[str, Any], rules: IdentityRules
) -> dict[str, Any]:
    if rules.identity_fields:
        selected = {}
        for field in rules.identity_fields:
            value = _field_value(record, payload, field, ())
            if value is not None and field not in rules.ignored_fields:
                selected[field] = _filter_ignored_value(value, field, rules.ignored_fields)
        return selected
    ignored = set(rules.ignored_fields) | _ACTION_METADATA
    ignored.update(_AGENT_ALIASES)
    ignored.update(_STEP_ALIASES)
    ignored.update(_TOOL_ALIASES)
    ignored.update({rules.agent_field, rules.tool_field})
    if rules.step_field:
        ignored.add(rules.step_field)
    selected = {
        key: value
        for key, value in payload.items()
        if key not in ignored and not _is_resource_field(key)
    }
    return _filter_ignored_mapping(selected, "", rules.ignored_fields)


def _semantic_fields(payload: dict[str, Any], ignored_fields: tuple[str, ...]) -> dict[str, Any]:
    ignored = _ACTION_METADATA | set(_AGENT_ALIASES) | set(_STEP_ALIASES) | set(_TOOL_ALIASES)
    selected = {
        key: value
        for key, value in payload.items()
        if key not in ignored and not _is_resource_field(key)
    }
    return _filter_ignored_mapping(selected, "", ignored_fields)


def normalize(
    records: list[dict[str, Any]], rules: IdentityRules | None = None
) -> list[NormalizedAction]:
    """Normalize supported event arrays into typed semantic actions.

    Both the project's `{kind, payload}` events and vendor-neutral
    `{kind, attributes}` trace events are accepted. Transport IDs and absolute
    timestamp origins do not affect semantic identity. Relative timing is
    compared after actions have been aligned.
    """
    if not isinstance(records, list):
        raise ValueError("trace must be a list of record objects")
    rules = rules or IdentityRules()
    timestamps: list[int | None] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"record {index} must be an object")
        payload = record.get("payload", record.get("attributes", record))
        if not isinstance(payload, dict):
            raise ValueError(f"record {index} payload must be an object")
        timestamps.append(_timestamp_nanoseconds(record, payload))
    known_timestamps = [timestamp for timestamp in timestamps if timestamp is not None]
    timestamp_origin_ns = min(known_timestamps) if known_timestamps else None

    result: list[NormalizedAction] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"record {index} must be an object")
        payload = record.get("payload", record.get("attributes", record))
        if not isinstance(payload, dict):
            raise ValueError(f"record {index} payload must be an object")

        kind = _kind(record, payload)
        agent_value = _field_value(record, payload, rules.agent_field, _AGENT_ALIASES)
        step_value = (
            _field_value(record, payload, rules.step_field, _STEP_ALIASES)
            if rules.step_field
            else None
        )
        tool_value = _field_value(record, payload, rules.tool_field, _TOOL_ALIASES)
        agent = "" if agent_value is None else str(agent_value)
        step = "" if step_value is None else str(step_value)
        tool = None if tool_value is None else str(tool_value)

        outcome_field = next(
            (
                field
                for source in (payload, record)
                for field in _OUTCOME_FIELDS
                if field in source and field not in rules.ignored_fields
            ),
            None,
        )
        outcome = (
            _filter_ignored_value(
                next(
                    source[outcome_field]
                    for source in (payload, record)
                    if outcome_field in source
                ),
                outcome_field,
                rules.ignored_fields,
            )
            if outcome_field is not None
            else None
        )
        elapsed = _elapsed(record, payload, rules.ignored_fields)
        timestamp = timestamps[index]
        timestamp_offset = None
        if timestamp is not None and timestamp_origin_ns is not None:
            try:
                timestamp_offset = (timestamp - timestamp_origin_ns) / 1_000_000_000
            except OverflowError as error:
                raise ValueError("timestamp span is outside the supported range") from error
            if not math.isfinite(timestamp_offset):
                raise ValueError("timestamp span is outside the supported range")
        resources = _resources(record, payload, rules.ignored_fields)
        dependencies = _dependencies(record, payload)
        action = _action_fields(record, payload, rules)
        if not rules.identity_fields and not action and step:
            action = {"$step": step}
        semantic_action = _semantic_fields(payload, rules.ignored_fields)
        identity_data = {
            "agent": agent,
            "tool": tool,
            "kind": kind,
            "action": action,
        }
        identity = hashlib.sha256(canonical(identity_data).encode("utf-8")).hexdigest()[:24]
        semantic_data = {
            "agent": agent,
            "tool": tool,
            "kind": kind,
            "action": semantic_action,
            "outcome": outcome,
            "elapsed": elapsed,
            "resources": resources,
        }
        semantic_key = hashlib.sha256(canonical(semantic_data).encode("utf-8")).hexdigest()
        canonical(record)
        result.append(
            NormalizedAction(
                index=index,
                identity=identity,
                agent=agent,
                step=step,
                tool=tool,
                kind=kind,
                outcome=outcome,
                elapsed=elapsed,
                timestamp_ns=timestamp,
                timestamp_offset=timestamp_offset,
                inputs=semantic_action,
                resources=resources,
                dependencies=dependencies,
                raw=record,
                semantic_key=semantic_key,
            )
        )
    return result


@dataclass(frozen=True, slots=True)
class Difference:
    classification: str
    baseline_index: int | None
    candidate_index: int | None
    baseline: dict[str, Any] | None
    candidate: dict[str, Any] | None
    severity: float


@dataclass(frozen=True, slots=True)
class Comparison:
    differences: tuple[Difference, ...]
    earliest_divergence: int | None
    affected_candidate_indices: tuple[int, ...]
    score: float
    attribution: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
