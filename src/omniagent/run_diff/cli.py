"""JSON command line interface for run comparisons."""

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from .engine import compare_records
from .model import IdentityRules


def read_trace(path: str) -> list[dict[str, Any]]:
    text = Path(path).read_text(encoding="utf-8")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        value = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(value, dict):
        value = value.get("events", value.get("records"))
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise ValueError(f"{path}: expected a JSON array, object with events, or JSONL objects")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-run-diff")
    parser.add_argument("baseline")
    parser.add_argument("candidate")
    parser.add_argument("--threshold", type=float, default=0.0)
    parser.add_argument("--max-cells", type=int, default=2_000_000)
    parser.add_argument("--reorder-window", type=int, default=8)
    parser.add_argument("--agent-field", default="agent")
    parser.add_argument("--step-field", default="step_id")
    parser.add_argument("--tool-field", default="tool")
    parser.add_argument("--identity-field", action="append", default=[])
    parser.add_argument("--ignore-field", action="append")
    args = parser.parse_args()
    try:
        if not math.isfinite(args.threshold) or not 0 <= args.threshold <= 1:
            raise ValueError("threshold must be between 0 and 1")
        rules = IdentityRules(
            ignored_fields=(
                tuple(args.ignore_field)
                if args.ignore_field is not None
                else IdentityRules().ignored_fields
            ),
            agent_field=args.agent_field,
            step_field=None if args.step_field.lower() == "none" else args.step_field,
            tool_field=args.tool_field,
            identity_fields=tuple(args.identity_field),
        )
        report = compare_records(
            read_trace(args.baseline),
            read_trace(args.candidate),
            rules=rules,
            max_cells=args.max_cells,
            reorder_window=args.reorder_window,
        )
        output = {
            "schema_version": 1,
            **report.as_dict(),
            "threshold": args.threshold,
            "passed": report.score <= args.threshold,
        }
        print(json.dumps(output, sort_keys=True, separators=(",", ":")))
        raise SystemExit(0 if output["passed"] else 1)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        encoded_error = json.dumps({"error": str(error)}, sort_keys=True, separators=(",", ":"))
        print(encoded_error, file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
