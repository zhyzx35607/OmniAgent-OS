"""JSON command line interface for run comparisons."""

import argparse
import json
from pathlib import Path

from .engine import compare_records


def read_trace(path: str) -> list[dict]:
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
    args = parser.parse_args()
    try:
        if not 0 <= args.threshold <= 1:
            raise ValueError("threshold must be between 0 and 1")
        report = compare_records(
            read_trace(args.baseline), read_trace(args.candidate), max_cells=args.max_cells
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
        parser.error(str(error))


if __name__ == "__main__":
    main()
