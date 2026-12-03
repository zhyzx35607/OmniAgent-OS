"""JSON-backed approval decisions and artifact comparison."""

from __future__ import annotations

import difflib
import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ArtifactChange:
    artifact_id: str
    current: Any
    proposed: Any

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArtifactChange:
        return cls(data["artifact_id"], data.get("current"), data.get("proposed"))


@dataclass(frozen=True)
class ApprovalItem:
    item_id: str
    run_id: str
    step_id: str | None
    action: str
    reason: str
    artifacts: tuple[ArtifactChange, ...]
    run_context: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    decision: str | None = None
    note: str | None = None
    created_at: float = field(default_factory=time.time)
    decided_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["artifacts"] = [artifact.to_dict() for artifact in self.artifacts]
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, indent=2)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApprovalItem:
        return cls(
            item_id=data.get("item_id", data.get("id")),
            run_id=data["run_id"],
            step_id=data.get("step_id"),
            action=data["action"],
            reason=data.get("reason", data.get("reasoning", "")),
            artifacts=tuple(ArtifactChange.from_dict(a) for a in data.get("artifacts", [])),
            run_context=data.get("run_context", data.get("context", {})),
            status=data.get("status", "pending"),
            decision=data.get("decision"),
            note=data.get("note"),
            created_at=data.get("created_at", 0.0),
            decided_at=data.get("decided_at"),
        )

    @classmethod
    def from_json(cls, value: str) -> ApprovalItem:
        return cls.from_dict(json.loads(value))


class InvalidTransition(ValueError):
    """The requested decision is not valid for the item's current state."""


class Inbox:
    """Small JSON-file inbox suitable for local runs and CLI workflows."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write([])

    def add(self, item: ApprovalItem) -> ApprovalItem:
        if item.status != "pending":
            raise InvalidTransition("new approval items must be pending")
        items = self._read()
        if any(existing.item_id == item.item_id for existing in items):
            raise ValueError(f"approval item already exists: {item.item_id}")
        # Validate that payloads are JSON-compatible before persisting.
        json.dumps(item.to_dict())
        items.append(item)
        self._write(items)
        return item

    def get(self, item_id: str) -> ApprovalItem:
        for item in self._read():
            if item.item_id == item_id:
                return item
        raise KeyError(item_id)

    def list(self, status: str | None = None) -> list[ApprovalItem]:
        items = self._read()
        return [item for item in items if status is None or item.status == status]

    def pending(self) -> list[ApprovalItem]:
        return self.list("pending")

    def decide(self, item_id: str, decision: str, note: str | None = None) -> ApprovalItem:
        decisions = {
            "approve": "approved",
            "reject": "rejected",
            "request_changes": "changes_requested",
        }
        if decision not in decisions:
            raise ValueError(f"unknown decision: {decision}")
        status = decisions[decision]
        items = self._read()
        for index, item in enumerate(items):
            if item.item_id == item_id:
                if item.status != "pending":
                    raise InvalidTransition(f"cannot decide an item in state {item.status}")
                updated = replace(
                    item,
                    status=status,
                    decision=decision,
                    note=note,
                    decided_at=time.time(),
                )
                items[index] = updated
                self._write(items)
                return updated
        raise KeyError(item_id)

    def _read(self) -> list[ApprovalItem]:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"approval inbox must contain a JSON list: {self.path}")
        return [ApprovalItem.from_dict(item) for item in raw]

    def _write(self, items: list[ApprovalItem]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump([item.to_dict() for item in items], stream, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def render_comparison(item: ApprovalItem) -> str:
    """Render each affected artifact as a readable current/proposed unified diff."""
    chunks = [f"Approval {item.item_id} — {item.action}", f"Run: {item.run_id}"]
    if item.step_id:
        chunks.append(f"Step: {item.step_id}")
    chunks.append(f"Reasoning: {item.reason}")
    for artifact in item.artifacts:
        current = _display(artifact.current).splitlines(keepends=True)
        proposed = _display(artifact.proposed).splitlines(keepends=True)
        chunks.append(f"\nArtifact: {artifact.artifact_id}")
        chunks.extend(
            line.rstrip("\n")
            for line in difflib.unified_diff(
                current,
                proposed,
                fromfile="current",
                tofile="proposed",
                lineterm="",
            )
        )
    return "\n".join(chunks)


def _display(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False)


def record_run_review(ledger: Any, item: ApprovalItem) -> Any:
    """Append a decided approval to the existing run's EventLedger."""
    if item.status == "pending" or item.decision is None:
        raise InvalidTransition("only decided approval items can be recorded")
    return ledger.append(
        item.run_id,
        "run_review",
        item.decided_at or time.time(),
        {
            "approval_id": item.item_id,
            "decision": item.status,
            "decision_context": {"decision": item.decision, "note": item.note},
            "action": item.action,
            "reason": item.reason,
            "step_id": item.step_id,
            "artifacts": [artifact.to_dict() for artifact in item.artifacts],
            "run_context": item.run_context,
        },
    )


# Historical name retained to keep the package import straightforward.
ApprovalInbox = Inbox
