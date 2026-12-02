"""Deterministic egress decisions. This module never opens network connections."""

from __future__ import annotations

import ipaddress
import json
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class EgressRule:
    host: str
    ports: tuple[int, ...] = ()
    protocols: tuple[str, ...] = ("http", "https")

    def __post_init__(self) -> None:
        if not self.host or any(not 1 <= port <= 65535 for port in self.ports):
            raise ValueError("egress rule requires a host and valid ports")
        if not self.protocols or any(p not in {"http", "https"} for p in self.protocols):
            raise ValueError("protocols must contain http and/or https")


@dataclass(frozen=True)
class EgressPolicy:
    rules: tuple[EgressRule, ...] = ()
    max_requests: int = 0
    max_bytes: int = 0

    def __post_init__(self) -> None:
        if self.max_requests < 0 or self.max_bytes < 0:
            raise ValueError("egress budgets must be nonnegative")


@dataclass(frozen=True)
class EgressRequest:
    run_id: str
    destination: str
    protocol: str
    byte_count: int


@dataclass(frozen=True)
class EgressDecision:
    version: int
    sequence: int
    run_id: str
    decision: str
    reason: str
    destination: str
    protocol: str
    byte_count: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def normalize_destination(value: str) -> tuple[str, int]:
    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError
        if parsed.username is not None or parsed.password is not None or parsed.fragment:
            raise ValueError
        host = parsed.hostname.rstrip(".").lower()
        if not host:
            raise ValueError
        try:
            host = ipaddress.ip_address(host).compressed
        except ValueError:
            if any(not label or len(label) > 63 for label in host.split(".")):
                raise ValueError("invalid hostname") from None
        return host, parsed.port or (443 if scheme == "https" else 80)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("malformed destination") from exc


class EgressBroker:
    """Evaluate and append auditable decisions for independently budgeted runs."""

    def __init__(self, policies: dict[str, EgressPolicy], *, event_log: str | Path | None = None):
        self.policies = dict(policies)
        self.event_log = Path(event_log) if event_log else None
        self._events: list[EgressDecision] = []
        self._used: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    @property
    def events(self) -> tuple[EgressDecision, ...]:
        return tuple(self._events)

    def evaluate(self, request: EgressRequest) -> EgressDecision:
        with self._lock:
            return self._evaluate(request)

    def _evaluate(self, request: EgressRequest) -> EgressDecision:
        policy = self.policies.get(request.run_id)
        host = ""
        port = 0
        reason = "allowed"
        decision = "allow"
        try:
            host, port = normalize_destination(request.destination)
            if (not request.run_id or request.protocol not in {"http", "https"}
                    or urlsplit(request.destination).scheme.lower() != request.protocol
                    or request.byte_count < 0):
                raise ValueError
        except ValueError:
            decision, reason = "deny", "malformed"
        if reason != "malformed":
            if policy is None or not any(_matches(rule, host, port, request.protocol)
                                         for rule in policy.rules):
                decision, reason = "deny", "denied"
            else:
                count, used_bytes = self._used.get(request.run_id, (0, 0))
                if (count + 1 > policy.max_requests
                        or used_bytes + request.byte_count > policy.max_bytes):
                    decision, reason = "limit", "over_budget"
                else:
                    self._used[request.run_id] = (count + 1, used_bytes + request.byte_count)
        display_host = f"[{host}]" if ":" in host else host
        event = EgressDecision(1, len(self._events), request.run_id, decision, reason,
                               f"{display_host}:{port}" if host else request.destination,
                               request.protocol, request.byte_count)
        self._events.append(event)
        if self.event_log:
            self.event_log.parent.mkdir(parents=True, exist_ok=True)
            with self.event_log.open("a", encoding="utf-8") as stream:
                encoded = json.dumps(event.to_dict(), sort_keys=True, separators=(",", ":"))
                stream.write(encoded + "\n")
        return event

    def jsonl(self) -> str:
        return "".join(json.dumps(e.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
                       for e in self._events)


def _matches(rule: EgressRule, host: str, port: int, protocol: str) -> bool:
    try:
        expected = ipaddress.ip_address(rule.host).compressed
    except ValueError:
        expected = rule.host.rstrip(".").lower()
    return (host == expected and (not rule.ports or port in rule.ports)
            and protocol in rule.protocols)


def replay(scenario: dict[str, object]) -> str:
    policies = {
        run_id: EgressPolicy(tuple(EgressRule(**rule) for rule in value.get("rules", [])),
                             value.get("max_requests", 0), value.get("max_bytes", 0))
        for run_id, value in scenario["policies"].items()
    }
    broker = EgressBroker(policies)
    for request in scenario["requests"]:
        broker.evaluate(EgressRequest(**request))
    return broker.jsonl()


def validate_replay(scenario: dict[str, object], event_lines: list[str]) -> bool:
    """Verify event versions, sequence, and contents against a fresh evaluation."""
    try:
        expected = replay(scenario).splitlines()
        actual = [json.dumps(json.loads(line), sort_keys=True, separators=(",", ":"))
                  for line in event_lines]
        return expected == actual and all(json.loads(line).get("version") == 1
                                          for line in event_lines)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False
