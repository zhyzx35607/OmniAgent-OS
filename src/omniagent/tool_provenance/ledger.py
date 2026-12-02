"""Append-only provenance ledger with stable run-scoped identifiers."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterable
from pathlib import Path

from .model import (
    DecisionRecord,
    EffectRecord,
    InvocationRecord,
    ObservationRecord,
    Record,
    record_from_dict,
    record_to_dict,
    stable_id,
)


class ProvenanceLedger:
    def __init__(
        self,
        run_id: str,
        path: str | Path | None = None,
        *,
        max_records: int = 100_000,
        max_bytes: int = 64 * 1024 * 1024,
    ):
        if not isinstance(run_id, str) or not run_id or max_records < 1 or max_bytes < 1:
            raise ValueError("run_id, max_records, and max_bytes must be valid and positive")
        self.run_id = run_id
        self.path = Path(path) if path is not None else None
        self.max_records = max_records
        self.max_bytes = max_bytes
        self._records: list[Record] = []
        self._by_id: dict[str, Record] = {}
        self._bytes = 0
        self._lock = threading.RLock()
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.touch(exist_ok=True)
            existing = self.path.read_bytes()
            if existing:
                records, diagnostics = import_jsonl(existing)
                if diagnostics:
                    raise ValueError(
                        "cannot open malformed provenance ledger: " + "; ".join(diagnostics)
                    )
                if len(records) > max_records or len(existing) > max_bytes:
                    raise OverflowError("existing provenance ledger exceeds configured capacity")
                for record in records:
                    self._validate_append(record)
                    self._records.append(record)
                    self._by_id[record.record_id] = record
                self._bytes = len(existing)

    def _validate_append(self, record: Record) -> None:
        if record.run_id != self.run_id:
            raise ValueError("record belongs to a different run")
        if record.record_id in self._by_id:
            raise ValueError(f"duplicate record identifier {record.record_id}")
        for parent_id in record.parents:
            parent = self._by_id.get(parent_id)
            if parent is None:
                raise ValueError(f"missing parent {parent_id}, which must be appended first")
            if parent.run_id != record.run_id:
                raise ValueError(f"parent {parent_id} belongs to a different run")

    def append(self, record: Record) -> Record:
        with self._lock:
            self._validate_append(record)
            encoded = (
                json.dumps(
                    record_to_dict(record),
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                )
                + "\n"
            ).encode("utf-8")
            if (
                len(self._records) + 1 > self.max_records
                or self._bytes + len(encoded) > self.max_bytes
            ):
                raise OverflowError("provenance ledger capacity exceeded")
            if self.path is not None:
                with self.path.open("ab") as stream:
                    stream.write(encoded)
                    stream.flush()
            self._records.append(record)
            self._by_id[record.record_id] = record
            self._bytes += len(encoded)
            return record

    def add_decision(
        self,
        key: str,
        timestamp_ns: int,
        *,
        parents: Iterable[str] = (),
        payload: dict | None = None,
    ) -> DecisionRecord:
        return self._add(DecisionRecord, "decision", key, timestamp_ns, parents, payload)

    def add_invocation(
        self, key: str, timestamp_ns: int, *, parents: Iterable[str], payload: dict | None = None
    ) -> InvocationRecord:
        return self._add(InvocationRecord, "invocation", key, timestamp_ns, parents, payload)

    def add_observation(
        self, key: str, timestamp_ns: int, *, parents: Iterable[str], payload: dict | None = None
    ) -> ObservationRecord:
        return self._add(ObservationRecord, "observation", key, timestamp_ns, parents, payload)

    def add_effect(
        self, key: str, timestamp_ns: int, *, parents: Iterable[str], payload: dict | None = None
    ) -> EffectRecord:
        return self._add(EffectRecord, "effect", key, timestamp_ns, parents, payload)

    def _add(
        self,
        cls,
        namespace: str,
        key: str,
        timestamp_ns: int,
        parents: Iterable[str],
        payload: dict | None,
    ):
        return self.append(
            cls(
                stable_id(self.run_id, namespace, key),
                self.run_id,
                timestamp_ns,
                tuple(parents),
                payload or {},
            )
        )

    def records(self) -> tuple[Record, ...]:
        with self._lock:
            return tuple(self._records)

    def ancestry(self, effect_id: str) -> tuple[Record, ...]:
        records, diagnostics = reconstruct(self.records(), effect_id)
        if diagnostics:
            raise ValueError("; ".join(diagnostics))
        return tuple(records)

    def export_jsonl(self) -> bytes:
        return export_jsonl(self.records())


def export_jsonl(records: Iterable[Record]) -> bytes:
    return b"".join(
        (
            json.dumps(
                record_to_dict(item),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
        for item in records
    )


def import_jsonl(
    data: bytes | str, *, max_records: int = 100_000, max_bytes: int = 64 * 1024 * 1024
) -> tuple[list[Record], list[str]]:
    try:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if not isinstance(raw, bytes):
            return [], ["input must be bytes or text"]
        if len(raw) > max_bytes:
            return [], [f"input exceeds configured {max_bytes}-byte limit"]
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        return [], [f"input is not valid UTF-8 at byte {error.start}"]
    records: list[Record] = []
    diagnostics: list[str] = []
    ids: set[str] = set()
    known: dict[str, Record] = {}
    lines = text.splitlines()
    if len(lines) > max_records:
        return [], [f"input exceeds configured {max_records}-record limit"]
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            diagnostics.append(f"line {line_number}: blank lines are invalid")
            continue
        try:
            data_obj = json.loads(
                line, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value))
            )
            record = record_from_dict(data_obj)
        except (json.JSONDecodeError, ValueError) as error:
            diagnostics.append(f"line {line_number}: {error}")
            continue
        if record.record_id in ids:
            diagnostics.append(
                f"line {line_number}: duplicate record identifier {record.record_id}"
            )
        else:
            ids.add(record.record_id)
            known[record.record_id] = record
        records.append(record)
    for record in records:
        for parent_id in record.parents:
            parent = known.get(parent_id)
            if parent is None:
                diagnostics.append(f"record {record.record_id}: missing parent {parent_id}")
            elif parent.run_id != record.run_id:
                diagnostics.append(
                    f"record {record.record_id}: parent {parent_id} belongs to another run"
                )
    diagnostics.extend(_cycles(records))
    return records, diagnostics


def _cycles(records: Iterable[Record]) -> list[str]:
    parents: dict[str, tuple[str, ...]] = {}
    for record in records:
        parents.setdefault(record.record_id, record.parents)
    state: dict[str, int] = {}
    diagnostics: list[str] = []
    for start in parents:
        if state.get(start, 0):
            continue
        path: list[str] = []
        positions: dict[str, int] = {}
        stack: list[tuple[str, bool]] = [(start, False)]
        while stack:
            current, exiting = stack.pop()
            if exiting:
                state[current] = 2
                positions.pop(current, None)
                if path and path[-1] == current:
                    path.pop()
                continue
            if state.get(current) == 2:
                continue
            if current in positions:
                cycle_path = path[positions[current] :] + [current]
                diagnostics.append(
                    f"record {start}: parent cycle detected ({' -> '.join(cycle_path)})"
                )
                continue
            if state.get(current) == 1:
                continue
            state[current] = 1
            positions[current] = len(path)
            path.append(current)
            stack.append((current, True))
            for parent in reversed(parents[current]):
                if parent in parents:
                    stack.append((parent, False))
    return diagnostics


def reconstruct(records: Iterable[Record], effect_id: str) -> tuple[list[Record], list[str]]:
    all_records = list(records)
    by_id = {record.record_id: record for record in all_records}
    diagnostics: list[str] = []
    effect = by_id.get(effect_id)
    if effect is None:
        return [], [f"effect {effect_id} was not found"]
    if not isinstance(effect, EffectRecord):
        return [], [f"record {effect_id} is not an effect"]
    ancestry: list[Record] = []
    visited: set[str] = set()
    active: set[str] = set()
    stack: list[tuple[str, bool]] = [(effect_id, False)]
    while stack:
        record_id, exiting = stack.pop()
        if exiting:
            active.remove(record_id)
            visited.add(record_id)
            ancestry.append(by_id[record_id])
            continue
        if record_id in active:
            diagnostics.append(f"cycle detected at record {record_id}")
            continue
        if record_id in visited:
            continue
        record = by_id.get(record_id)
        if record is None:
            diagnostics.append(f"missing parent {record_id}")
            continue
        active.add(record_id)
        stack.append((record_id, True))
        for parent_id in reversed(record.parents):
            stack.append((parent_id, False))
    return ancestry, diagnostics
