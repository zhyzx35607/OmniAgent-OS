"""Typed counters, saturating arithmetic, and deterministic JSONL replay."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import BinaryIO

MAX_COUNTER = (1 << 63) - 1
MAX_RECORD_BYTES = 65_536


class LimitKind(StrEnum):
    CPU_NS = "cpu_ns"
    MEMORY_BYTES = "memory_bytes"
    OUTPUT_BYTES = "output_bytes"
    SUBPROCESS_COUNT = "subprocess_count"


class TerminationReason(StrEnum):
    CPU_LIMIT = "cpu_limit"
    MEMORY_LIMIT = "memory_limit"
    OUTPUT_LIMIT = "output_limit"
    SUBPROCESS_LIMIT = "subprocess_limit"


@dataclass(frozen=True)
class ResourceLimits:
    cpu_ns: int = MAX_COUNTER
    memory_bytes: int = MAX_COUNTER
    output_bytes: int = MAX_COUNTER
    subprocess_count: int = MAX_COUNTER

    def __post_init__(self) -> None:
        for value in asdict(self).values():
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= MAX_COUNTER
            ):
                raise ValueError("limits must be integers in the signed 63-bit range")


@dataclass
class Usage:
    cpu_ns: int = 0
    memory_bytes: int = 0
    output_bytes: int = 0
    subprocess_count: int = 0

    def add(self, **increments: int) -> None:
        for key, amount in increments.items():
            if (
                key not in asdict(self)
                or isinstance(amount, bool)
                or not isinstance(amount, int)
                or amount < 0
            ):
                raise ValueError("usage increments must be nonnegative integers for known counters")
            setattr(self, key, min(MAX_COUNTER, getattr(self, key) + amount))

    def exceeded(self, limits: ResourceLimits) -> LimitKind | None:
        for name in ("cpu_ns", "memory_bytes", "output_bytes", "subprocess_count"):
            if getattr(self, name) > getattr(limits, name):
                return LimitKind(name)
        return None


@dataclass(frozen=True)
class GracefulStop:
    """Request cooperative tool shutdown after the first limit is crossed."""


@dataclass(frozen=True)
class HardTerminate:
    """Terminate the process group immediately after the first limit is crossed."""


@dataclass(frozen=True)
class UsageRecord:
    run_id: str
    tool: str
    cpu_ns: int
    memory_bytes: int
    output_bytes: int
    subprocess_count: int
    exceeded_limit: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))


def replay(source: BinaryIO, *, max_records: int = 100_000) -> dict[str, object]:
    """Summarize bounded JSONL records, preserving deterministic first-limit ordering."""
    if not 1 <= max_records <= 1_000_000:
        raise ValueError("max_records must be between 1 and 1000000")
    runs: dict[str, Usage] = {}
    first: dict[str, str] = {}
    count = 0
    while True:
        line = source.readline(MAX_RECORD_BYTES + 1)
        if not line:
            break
        if len(line) > MAX_RECORD_BYTES:
            raise ValueError("usage record exceeds size limit")
        if not line.strip():
            continue
        count += 1
        if count > max_records:
            raise ValueError("usage input exceeds record limit")
        item = json.loads(line)
        required = {"run_id", "tool", "cpu_ns", "memory_bytes", "output_bytes", "subprocess_count"}
        if (
            not isinstance(item, dict)
            or set(item) - (required | {"exceeded_limit"})
            or not required <= item.keys()
        ):
            raise ValueError("invalid usage record fields")
        run_id, tool = item["run_id"], item["tool"]
        if not isinstance(run_id, str) or not run_id or not isinstance(tool, str) or not tool:
            raise ValueError("run_id and tool must be nonempty strings")
        increments = {
            key: item[key]
            for key in ("cpu_ns", "memory_bytes", "output_bytes", "subprocess_count")
        }
        current = Usage()
        current.add(**increments)
        aggregate = runs.setdefault(run_id, Usage())
        aggregate.add(**increments)
        exceeded = item.get("exceeded_limit")
        if exceeded is not None and exceeded not in {kind.value for kind in LimitKind}:
            raise ValueError("invalid exceeded_limit")
        if exceeded is not None:
            first.setdefault(run_id, str(exceeded))
    summary = {
        "record_count": count,
        "runs": {
            run_id: {**asdict(usage), "first_exceeded_limit": first.get(run_id)}
            for run_id, usage in sorted(runs.items())
        },
    }
    return summary
