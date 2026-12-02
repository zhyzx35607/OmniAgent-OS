"""Append-only storage and first-broken-link verification."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .model import make_record, validate_record

AuditRecord = dict[str, Any]


@dataclass(frozen=True)
class VerificationResult:
    valid: bool
    records: int
    broken_index: int | None = None
    reason: str | None = None
    expected_previous_hash: str | None = None
    actual_previous_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "records": self.records,
            "broken_index": self.broken_index,
            "reason": self.reason,
            "expected_previous_hash": self.expected_previous_hash,
            "actual_previous_hash": self.actual_previous_hash,
        }


def append_record(
    records: list[AuditRecord], *, run_id: str, parent_run_id: str | None, tool_name: str,
    inputs: dict[str, Any], policy: dict[str, Any], output: Any,
    redact: set[str] | frozenset[str] = frozenset(),
) -> AuditRecord:
    previous_hash = records[-1]["record_hash"] if records else None
    record = make_record(
        sequence=len(records) + 1, run_id=run_id, parent_run_id=parent_run_id,
        tool_name=tool_name, inputs=inputs, policy=policy, output=output,
        previous_hash=previous_hash, redact=redact,
    )
    records.append(record)
    return record


def verify_chain(records: list[AuditRecord]) -> VerificationResult:
    previous_hash = None
    for index, record in enumerate(records):
        error = validate_record(record)
        if error:
            actual = record.get("previous_hash") if isinstance(record, dict) else None
            return VerificationResult(False, len(records), index, error, previous_hash, actual)
        if record["sequence"] != index + 1:
            return VerificationResult(False, len(records), index, "sequence mismatch",
                                      previous_hash, record["previous_hash"])
        if record["previous_hash"] != previous_hash:
            return VerificationResult(False, len(records), index, "previous hash mismatch",
                                      previous_hash, record["previous_hash"])
        previous_hash = record["record_hash"]
    return VerificationResult(True, len(records))


class AuditChain:
    """Append-only JSONL audit chain backed by a file or memory."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else None
        self.records: list[AuditRecord] = []
        if self.path is not None and self.path.exists() and self.path.stat().st_size:
            self.records = load_jsonl(self.path.read_bytes())
            result = verify_chain(self.records)
            if not result.valid:
                raise ValueError(
                    f"cannot open invalid audit chain at record {result.broken_index}: "
                    f"{result.reason}"
                )

    def append(self, **invocation: Any) -> AuditRecord:
        record = append_record(self.records, **invocation)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab") as stream:
                stream.write(canonical_line(record))
                stream.flush()
        return record

    def verify(self) -> VerificationResult:
        return verify_chain(self.records)


def canonical_line(record: AuditRecord) -> bytes:
    return (json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def load_jsonl(data: bytes, *, max_bytes: int = 16 * 1024 * 1024,
               max_records: int = 100_000) -> list[AuditRecord]:
    if len(data) > max_bytes:
        raise ValueError(f"input exceeds {max_bytes} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"input is not UTF-8 at byte {error.start}") from error
    lines = text.splitlines()
    if len(lines) > max_records:
        raise ValueError(f"input exceeds {max_records} records")

    def reject_constant(value: str) -> None:
        raise ValueError(value)

    records = []
    for index, line in enumerate(lines, 1):
        try:
            item = json.loads(line, parse_constant=reject_constant)
        except (json.JSONDecodeError, ValueError) as error:
            raise ValueError(f"line {index}: invalid JSON: {error}") from error
        if not isinstance(item, dict):
            raise ValueError(f"line {index}: audit record must be an object")
        records.append(item)
    return records
