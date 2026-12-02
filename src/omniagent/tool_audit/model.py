"""Canonical, bounded audit-record encoding and redaction."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

SCHEMA_VERSION = 1
MAX_RECORD_BYTES = 32_768
MAX_MAP_DEPTH = 16
MAX_MAP_ITEMS = 256
MAX_STRING_BYTES = 4096
_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")


def canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("audit value must contain finite JSON values") from error


def _validate_tree(value: Any, depth: int = 0) -> None:
    if depth > MAX_MAP_DEPTH:
        raise ValueError("audit metadata exceeds maximum nesting depth")
    if isinstance(value, dict):
        if len(value) > MAX_MAP_ITEMS:
            raise ValueError("audit object exceeds maximum field count")
        for key, item in value.items():
            if not isinstance(key, str) or not key or len(key.encode("utf-8")) > 128:
                raise ValueError("audit object keys must be non-empty strings up to 128 bytes")
            _validate_tree(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_MAP_ITEMS:
            raise ValueError("audit array exceeds maximum item count")
        for item in value:
            _validate_tree(item, depth + 1)
    elif isinstance(value, str) and len(value.encode("utf-8")) > MAX_STRING_BYTES:
        raise ValueError("audit string exceeds maximum size")
    elif value is not None and type(value) not in (str, int, float, bool):
        raise ValueError("audit values must be JSON primitives, objects, or arrays")


def _clean(value: Any, paths: frozenset[tuple[str, ...]], path: tuple[str, ...] = ()) -> Any:
    if path in paths:
        return {"$redacted": True}
    if isinstance(value, dict):
        return {key: _clean(item, paths, path + (key,)) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean(item, paths, path + (str(index),)) for index, item in enumerate(value)]
    return value


def redact_fields(
    value: dict[str, Any], fields: set[str] | frozenset[str] = frozenset()
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Replace configured dotted paths with markers and return sorted path metadata."""
    paths: set[tuple[str, ...]] = set()
    for field in fields:
        parts = tuple(field.split("."))
        if not field or any(not part for part in parts):
            raise ValueError("redaction paths must be non-empty dotted paths")
        paths.add(parts)
    _validate_tree(value)
    return _clean(value, frozenset(paths)), tuple(sorted(fields))


def make_record(
    *,
    sequence: int,
    run_id: str,
    parent_run_id: str | None,
    tool_name: str,
    inputs: dict[str, Any],
    policy: dict[str, Any],
    output: Any,
    previous_hash: str | None = None,
    redact: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Build a validated hash-linked record, applying redaction before hashing."""
    for name, value in (("run_id", run_id), ("tool_name", tool_name)):
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be 1-128 safe identifier characters")
    if parent_run_id is not None and (
        not isinstance(parent_run_id, str) or not _ID.fullmatch(parent_run_id)
    ):
        raise ValueError("parent_run_id must be null or a safe identifier")
    if type(sequence) is not int or sequence < 1:
        raise ValueError("sequence must be a positive integer")
    if previous_hash is not None and not _HEX.fullmatch(previous_hash):
        raise ValueError("previous_hash must be a SHA-256 hex digest")
    if not isinstance(inputs, dict) or not isinstance(policy, dict):
        raise ValueError("inputs and policy must be objects")
    protected: dict[str, Any] = {"inputs": inputs, "policy": policy, "output": output}
    redacted, paths = redact_fields(protected, redact)
    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "sequence": sequence,
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "tool_name": tool_name,
        "inputs": redacted["inputs"],
        "policy": redacted["policy"],
        "output": redacted["output"],
        "redacted_fields": list(paths),
        "previous_hash": previous_hash,
    }
    _validate_tree(body)
    if len(canonical_json(body)) > MAX_RECORD_BYTES:
        raise ValueError(f"audit record exceeds {MAX_RECORD_BYTES} encoded bytes")
    material = b"omniagent-tool-audit-v1\0" + canonical_json(body)
    body["record_hash"] = hashlib.sha256(material).hexdigest()
    return body


def validate_record(record: Any) -> str | None:
    """Return validation error or None, including the record's own hash check."""
    required = {
        "schema_version", "sequence", "run_id", "parent_run_id", "tool_name", "inputs",
        "policy", "output", "redacted_fields", "previous_hash", "record_hash",
    }
    if not isinstance(record, dict) or set(record) != required:
        return "record fields do not match audit schema"
    digest = record.get("record_hash")
    if not isinstance(digest, str) or not _HEX.fullmatch(digest):
        return "record_hash must be a SHA-256 hex digest"
    body = {key: value for key, value in record.items() if key != "record_hash"}
    try:
        expected = make_record(
            sequence=body["sequence"], run_id=body["run_id"], parent_run_id=body["parent_run_id"],
            tool_name=body["tool_name"], inputs=body["inputs"], policy=body["policy"],
            output=body["output"], previous_hash=body["previous_hash"],
            redact=set(body["redacted_fields"]),
        )
    except (TypeError, ValueError, KeyError) as error:
        return str(error)
    if expected != record:
        return "record hash or canonical content mismatch"
    return None
