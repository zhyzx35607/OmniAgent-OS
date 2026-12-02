"""Offline JSON scenario evaluation command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .engine import Action, Policy, Resource, Subject, evaluate


def _scenario(row: Any, policy: Policy, bound: int) -> dict[str, Any]:
    if not isinstance(row, dict) or set(row) - {
        "action", "subject", "resource", "request_limits", "now", "max_evaluations"
    }:
        raise ValueError("scenario has invalid fields")
    action = row.get("action", {})
    subject = row.get("subject", {})
    resource = row.get("resource", {})
    if (not all(isinstance(value, dict) for value in (action, subject, resource))
            or set(action) - {"name", "capabilities"}
            or set(subject) - {"id", "capabilities", "context"}
            or set(resource) - {"id", "kind", "attributes"}):
        raise ValueError("action, subject, and resource must be objects")
    for row_value, field in ((action, "capabilities"), (subject, "capabilities")):
        values = row_value.get(field, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not value
                                               for value in values):
            raise ValueError(f"{field} must be an array of nonempty strings")
    if not isinstance(action.get("name"), str) or not isinstance(subject.get("id"), str):
        raise ValueError("action.name and subject.id are required strings")
    if not isinstance(row.get("now", 0), (int, float)) or isinstance(
            row.get("now", 0), bool):
        raise ValueError("now must be a number")
    decision = evaluate(
        policy,
        action=Action(action["name"], frozenset(action.get("capabilities", []))),
                        subject=Subject(subject["id"], frozenset(subject.get("capabilities", [])),
                                        subject.get("context", {})),
                        resource=Resource(resource.get("id", ""), resource.get("kind", ""),
                                          resource.get("attributes", {})),
                        request_limits=row.get("request_limits"), now=row.get("now", 0),
                        max_evaluations=row.get("max_evaluations", bound))
    return decision.to_dict()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-policy-engine")
    parser.add_argument("--policy", required=True, help="policy JSON file")
    parser.add_argument("--scenarios", required=True, help="scenario JSON array or JSONL file")
    parser.add_argument("--max-evaluations", type=int, default=1000)
    args = parser.parse_args(argv)
    try:
        if args.max_evaluations < 0:
            raise ValueError("max-evaluations must be nonnegative")
        policy = Policy.load(args.policy)
        content = Path(args.scenarios).read_text(encoding="utf-8")
        try:
            rows = json.loads(content)
            if not isinstance(rows, list):
                rows = [rows]
        except json.JSONDecodeError:
            rows = [json.loads(line) for line in content.splitlines() if line.strip()]
        for row in rows:
            print(json.dumps(_scenario(row, policy, args.max_evaluations),
                             sort_keys=True, separators=(",", ":"), allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"policy evaluation failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
