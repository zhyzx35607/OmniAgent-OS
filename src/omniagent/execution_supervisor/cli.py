"""Execute versioned JSONL subprocess scenarios."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .model import ExecutionRequest, ResourceLimits
from .supervisor import execute

EVENT_VERSION = 1
MAX_LINE_BYTES = 65_536


def run_record(value: dict[str, Any]) -> dict[str, object]:
    allowed = {"version", "request_id", "command", "limits", "cwd", "environment"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ValueError("invalid execution request fields")
    if value.get("version") != EVENT_VERSION:
        raise ValueError("unsupported execution request version")
    limits_data = value.get("limits", {})
    if not isinstance(limits_data, dict):
        raise ValueError("limits must be an object")
    limits = ResourceLimits(**limits_data)
    environment = value.get("environment", {})
    if not isinstance(environment, dict):
        raise ValueError("environment must be an object")
    request = ExecutionRequest(
        tuple(value.get("command", ())), limits, value.get("cwd"),
        tuple(sorted(environment.items())), value.get("request_id", "scenario"),
    )
    return {"version": EVENT_VERSION, "outcome": execute(request).to_dict()}


def run_jsonl(source, destination) -> None:
    for line_number, line in enumerate(source, 1):
        if len(line.encode("utf-8")) > MAX_LINE_BYTES:
            raise ValueError(f"scenario line {line_number} exceeds size limit")
        if not line.strip():
            continue
        outcome = run_record(json.loads(line))
        destination.write(json.dumps(outcome, sort_keys=True, separators=(",", ":")) + "\n")
        destination.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", help="JSONL scenario path, or stdin when omitted")
    args = parser.parse_args()
    try:
        if args.scenario:
            with open(args.scenario, encoding="utf-8") as source:
                run_jsonl(source, sys.stdout)
        else:
            run_jsonl(sys.stdin, sys.stdout)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
