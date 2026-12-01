"""Bounded event replay for the capability registry."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TextIO

from .models import Capability, ExecutionConstraints, Provider, Revocation, Version, VersionRange
from .registry import CapabilityRegistry, RegistryConflict

DEFAULT_MAX_EVENT_BYTES = 64 * 1024
DEFAULT_MAX_EVENTS = 100_000


def _constraints(raw: dict[str, Any] | None) -> ExecutionConstraints:
    raw = raw or {}
    return ExecutionConstraints(
        platforms=frozenset(raw.get("platforms", [])),
        labels=tuple(sorted((raw.get("labels") or {}).items())),
        max_memory_mb=raw.get("max_memory_mb"),
    )


def _provider(raw: dict[str, Any]) -> Provider:
    revocation = raw.get("revocation", {})
    return Provider(
        provider_id=raw["provider_id"],
        version=Version.parse(raw["version"]),
        capabilities=tuple(
            Capability(item["name"], Version.parse(item["version"])) for item in raw["capabilities"]
        ),
        constraints=_constraints(raw.get("constraints")),
        revocation=Revocation(
            revocation.get("revoked", False),
            revocation.get("reason"),
            revocation.get("revision", 0),
        ),
        revision=raw.get("revision", 1),
    )


def _event(registry: CapabilityRegistry, event: dict[str, Any]) -> dict[str, Any] | None:
    kind = event.get("type")
    if kind == "register":
        provider = registry.register(_provider(event["provider"]))
        return {"provider_id": provider.provider_id, "revision": provider.revision}
    if kind == "update":
        provider = _provider(event["provider"])
        result = registry.update(provider, expected_revision=event["expected_revision"])
        return {"provider_id": result.provider_id, "revision": result.revision}
    if kind == "revoke":
        result = registry.revoke(
            event["provider_id"],
            event["reason"],
            expected_revision=event["expected_revision"],
        )
        return {"provider_id": result.provider_id, "revision": result.revision}
    if kind == "query":
        required = tuple(
            Capability(item["name"], Version.parse(item["version"]))
            for item in event.get("capabilities", [])
        )
        ranges = {
            name: VersionRange.parse(value)
            for name, value in event.get("version_ranges", {}).items()
        }
        result = registry.resolve(
            required,
            version_ranges=ranges,
            constraints=_constraints(event.get("constraints")),
        )
        return result.to_dict()
    raise ValueError(f"unknown event type: {kind!r}")


def replay(
    source: TextIO,
    *,
    max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
    max_events: int = DEFAULT_MAX_EVENTS,
) -> bytes:
    if max_event_bytes <= 0 or max_events <= 0:
        raise ValueError("event limits must be positive")
    registry = CapabilityRegistry()
    reports: list[dict[str, Any]] = []
    for line_number, line in enumerate(source, start=1):
        if line_number > max_events:
            raise ValueError(f"event count exceeds limit {max_events}")
        encoded = line.encode("utf-8")
        if len(encoded) > max_event_bytes:
            raise ValueError(f"event on line {line_number} exceeds byte limit {max_event_bytes}")
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("event must be a JSON object")
            result = _event(registry, event)
        except (KeyError, TypeError, json.JSONDecodeError, RegistryConflict) as exc:
            raise ValueError(f"invalid event on line {line_number}: {exc}") from exc
        if result is not None:
            reports.append({"event": line_number, "result": result})
    return (json.dumps(reports, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--max-event-bytes", type=int, default=DEFAULT_MAX_EVENT_BYTES)
    parser.add_argument("--max-events", type=int, default=DEFAULT_MAX_EVENTS)
    args = parser.parse_args(argv)
    try:
        with args.events.open(encoding="utf-8") as source:
            report = replay(
                source, max_event_bytes=args.max_event_bytes, max_events=args.max_events
            )
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    sys.stdout.buffer.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
