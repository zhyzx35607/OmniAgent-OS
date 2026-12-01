"""Capability-checked tool execution with JSON-schema input validation."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .policy import Policy, ResourceRequest, evaluate
from .trace import EventLedger


class PolicyDenied(PermissionError):
    pass


class ToolTimeout(TimeoutError):
    pass


@dataclass(frozen=True)
class Tool:
    name: str
    capability: str
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]


class ToolSandbox:
    def __init__(
        self,
        tools: list[Tool],
        *,
        rules: dict[str, set[str]] | None = None,
        secrets: list[str] | None = None,
        policy: Policy | None = None,
        ledger: EventLedger | None = None,
    ):
        self.tools = {tool.name: tool for tool in tools}
        self.rules = rules or {}
        self.secrets = [secret for secret in (secrets or []) if secret]
        self.policy, self.ledger = policy, ledger

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        capabilities: set[str],
        timeout: float = 5.0,
        run_id: str = "default",
        resources: ResourceRequest | None = None,
        context: dict[str, str] | None = None,
    ) -> Any:
        if name not in self.tools:
            raise PolicyDenied(f"tool unavailable: {name}")
        tool = self.tools[name]
        requested = resources or ResourceRequest(timeout=timeout)
        if resources is not None and resources.timeout == 0:
            requested = ResourceRequest(resources.cpu, resources.memory_mb, timeout)
        timeout = min(timeout, requested.timeout)
        requested = ResourceRequest(requested.cpu, requested.memory_mb, timeout)
        decision = (
            evaluate(
                self.policy,
                tool=name,
                capabilities=capabilities,
                run_id=run_id,
                resources=requested,
                context=context,
            )
            if self.policy
            else None
        )
        permitted = (
            decision.allowed
            if decision
            else tool.capability in capabilities
            and not (name in self.rules and tool.capability not in self.rules[name])
        )
        if self.ledger:
            payload = (
                decision.to_dict()
                if decision
                else {
                    "allowed": permitted,
                    "effect": "allow" if permitted else "deny",
                    "reason": "legacy capability check",
                    "trace": [],
                }
            )
            payload.update({"tool": name, "run_id": run_id})
            self.ledger.append(run_id, "policy.decision", 0, payload)
        if not permitted:
            detail = decision.reason if decision else f"capability denied for {name}"
            raise PolicyDenied(detail)
        if tool.capability not in capabilities:
            raise PolicyDenied(f"capability denied for {name}")
        _validate(arguments, tool.schema)
        result: list[Any] = []
        failure: list[BaseException] = []

        def invoke() -> None:
            try:
                result.append(tool.handler(arguments))
            except BaseException as exc:
                failure.append(exc)

        worker = threading.Thread(target=invoke, daemon=True)
        worker.start()
        worker.join(timeout)
        if worker.is_alive():
            raise ToolTimeout(f"tool timed out: {name}")
        if failure:
            raise failure[0]
        return self.redact(result[0] if result else None)

    def redact(self, value: Any) -> Any:
        text = json.dumps(value, ensure_ascii=False, default=str)
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        return json.loads(text)


def _validate(
    value: Any, schema: dict[str, Any], path: str = "$", root: dict[str, Any] | None = None
) -> None:
    root = root or schema
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/") or ref.removeprefix("#/$defs/") not in root.get(
            "$defs", {}
        ):
            raise ValueError(f"unsupported schema reference at {path}")
        return _validate(value, root["$defs"][ref.removeprefix("#/$defs/")], path, root)
    kind = schema.get("type")
    valid = {
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "null": lambda v: v is None,
    }
    if kind in valid and not valid[kind](value):
        raise ValueError(f"{path} must be {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} is not an allowed value")
    if kind == "object":
        missing = set(schema.get("required", [])) - value.keys()
        if missing:
            raise ValueError(f"{path} missing required fields: {sorted(missing)}")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False and value.keys() - props.keys():
            raise ValueError(f"{path} has additional properties")
        for key, item in value.items():
            if key in props:
                _validate(item, props[key], f"{path}.{key}", root)
    if kind == "array" and "items" in schema:
        for index, item in enumerate(value):
            _validate(item, schema["items"], f"{path}[{index}]", root)
    if kind in ("integer", "number"):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{path} is below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{path} is above maximum")
    if kind == "string":
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get(
            "maxLength", float("inf")
        ):
            raise ValueError(f"{path} has invalid length")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            raise ValueError(f"{path} does not match pattern")
