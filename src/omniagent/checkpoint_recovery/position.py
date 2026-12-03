"""Causal positions for stable checkpoint boundaries."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..causal_ledger import CausalLedger, Event
from ..causal_ledger.model import canonical_json

POSITION_VERSION = 1
_EVENT_ID = re.compile(r"^[0-9a-f]{64}$")
_POSITION_DOMAIN = b"omniagent-causal-position-v1\0"


@dataclass(frozen=True)
class CausalPosition:
    """Versioned identity of a run's causal history at a checkpoint boundary.

    ``frontier_event_ids`` identifies the maximal events at capture time. The digest
    covers those events and their complete ancestor closure, allowing later events to
    extend the ledger without changing the recorded position.
    """

    run_id: str
    frontier_event_ids: tuple[str, ...]
    event_count: int
    snapshot_digest: str
    schema_version: int = POSITION_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != POSITION_VERSION:
            raise ValueError(f"unsupported causal position version {self.schema_version!r}")
        if not isinstance(self.run_id, str) or not self.run_id:
            raise ValueError("causal position run_id is required")
        if not isinstance(self.frontier_event_ids, tuple):
            raise ValueError("causal position frontier must be a tuple")
        if (any(not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id)
                for event_id in self.frontier_event_ids)
                or tuple(sorted(set(self.frontier_event_ids))) != self.frontier_event_ids):
            raise ValueError("causal position frontier must contain sorted unique event IDs")
        if (type(self.event_count) is not int or self.event_count < len(self.frontier_event_ids)):
            raise ValueError("causal position event_count is invalid")
        if not isinstance(self.snapshot_digest, str) or not _EVENT_ID.fullmatch(
            self.snapshot_digest
        ):
            raise ValueError("causal position snapshot_digest must be a SHA-256 digest")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "frontier_event_ids": list(self.frontier_event_ids),
            "event_count": self.event_count,
            "snapshot_digest": self.snapshot_digest,
        }

    @classmethod
    def from_dict(cls, value: Any) -> CausalPosition:
        expected = {
            "schema_version",
            "run_id",
            "frontier_event_ids",
            "event_count",
            "snapshot_digest",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("invalid causal position document")
        if (type(value["schema_version"]) is not int
                or not isinstance(value["run_id"], str)
                or not isinstance(value["frontier_event_ids"], list)
                or not all(isinstance(item, str) for item in value["frontier_event_ids"])
                or type(value["event_count"]) is not int
                or not isinstance(value["snapshot_digest"], str)):
            raise ValueError("invalid causal position field types")
        return cls(
            value["run_id"],
            tuple(value["frontier_event_ids"]),
            value["event_count"],
            value["snapshot_digest"],
            value["schema_version"],
        )


def capture_causal_position(ledger: CausalLedger, run_id: str) -> CausalPosition:
    """Capture a validated run frontier and a digest of its ancestor closure."""
    events = tuple(event for event in ledger.events() if event.run_id == run_id)
    diagnostics = _run_diagnostics(events)
    if diagnostics:
        raise ValueError("invalid causal ledger: " + "; ".join(diagnostics))

    event_by_id = {event.event_id: event for event in events}
    parents = {parent.event_id for event in events for parent in event.parents}
    frontier = tuple(sorted(set(event_by_id) - parents))
    closure = _ancestor_closure(frontier, event_by_id)
    snapshot_events = tuple(event_by_id[event_id] for event_id in sorted(closure))
    return CausalPosition(
        run_id,
        frontier,
        len(snapshot_events),
        _snapshot_digest(snapshot_events),
    )


def verify_causal_position(
    position: CausalPosition, ledger: CausalLedger, run_id: str
) -> tuple[str, ...]:
    """Return sorted diagnostics for a causal checkpoint boundary.

    Valid post-checkpoint descendants are accepted because they are not part of the
    ancestor closure rooted at the saved frontier.
    """
    if not isinstance(position, CausalPosition):
        raise TypeError("position must be a CausalPosition")
    if not isinstance(ledger, CausalLedger):
        raise TypeError("ledger must be a CausalLedger")
    diagnostics: list[str] = []
    if position.run_id != run_id:
        diagnostics.append("causal_position_run_mismatch")

    events = tuple(event for event in ledger.events() if event.run_id == run_id)
    diagnostics.extend(_run_diagnostics(events))
    event_by_id = {event.event_id: event for event in events}
    missing_frontier = [event_id for event_id in position.frontier_event_ids
                        if event_id not in event_by_id]
    diagnostics.extend(f"causal_position_missing_frontier:{event_id}"
                       for event_id in missing_frontier)
    if missing_frontier:
        return tuple(sorted(set(diagnostics)))

    closure, missing_ancestors = _ancestor_closure_with_missing(
        position.frontier_event_ids, event_by_id
    )
    diagnostics.extend(f"causal_position_missing_ancestor:{event_id}"
                       for event_id in missing_ancestors)
    if missing_ancestors:
        return tuple(sorted(set(diagnostics)))

    snapshot_events = tuple(event_by_id[event_id] for event_id in sorted(closure))
    if len(snapshot_events) != position.event_count:
        diagnostics.append(
            f"causal_position_event_count_mismatch:expected={position.event_count}:"
            f"actual={len(snapshot_events)}"
        )
    if _snapshot_digest(snapshot_events) != position.snapshot_digest:
        diagnostics.append("causal_position_digest_mismatch")
    return tuple(sorted(set(diagnostics)))


def events_at_position(
    position: CausalPosition, ledger: CausalLedger, run_id: str
) -> tuple[Event, ...]:
    """Return the verified causal snapshot in deterministic event-ID order."""
    diagnostics = verify_causal_position(position, ledger, run_id)
    if diagnostics:
        raise ValueError("invalid causal position: " + "; ".join(diagnostics))
    events = {event.event_id: event for event in ledger.events() if event.run_id == run_id}
    closure = _ancestor_closure(position.frontier_event_ids, events)
    return tuple(events[event_id] for event_id in sorted(closure))


def _run_diagnostics(events: Iterable[Event]) -> list[str]:
    diagnostics = CausalLedger(events).validate()
    return [f"{item.code}:{item.event_id}:{item.detail}" for item in diagnostics]


def _ancestor_closure(
    frontier: Iterable[str], events: dict[str, Event]
) -> set[str]:
    closure, _ = _ancestor_closure_with_missing(frontier, events)
    return closure


def _ancestor_closure_with_missing(
    frontier: Iterable[str], events: dict[str, Event]
) -> tuple[set[str], set[str]]:
    closure: set[str] = set()
    missing: set[str] = set()
    pending = list(frontier)
    while pending:
        event_id = pending.pop()
        if event_id in closure:
            continue
        event = events.get(event_id)
        if event is None:
            missing.add(event_id)
            continue
        closure.add(event_id)
        pending.extend(parent.event_id for parent in event.parents)
    return closure, missing


def _snapshot_digest(events: Iterable[Event]) -> str:
    body = [event.to_dict() for event in sorted(events, key=lambda item: item.event_id)]
    return hashlib.sha256(_POSITION_DOMAIN + canonical_json(body)).hexdigest()
