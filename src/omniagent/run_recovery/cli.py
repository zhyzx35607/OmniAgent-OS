"""Inspect or plan recovery from a committed checkpoint."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .model import Step
from .planner import plan_recovery
from .store import CheckpointStore


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-run-recovery")
    parser.add_argument("store", type=Path)
    parser.add_argument("digest")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--graph-fingerprint", required=True)
    parser.add_argument("--steps", required=True, help="JSON list of {step_id,fingerprint}")
    parser.add_argument("--now", required=True, type=float)
    parser.add_argument("--max-age", type=float, default=86400)
    args = parser.parse_args()
    try:
        checkpoint = CheckpointStore(args.store).get(args.digest)
        raw_steps = json.loads(args.steps)
        steps = tuple(Step(**item) for item in raw_steps)
        result = plan_recovery(checkpoint, run_id=args.run_id,
                               graph_fingerprint=args.graph_fingerprint,
                               steps=steps, now=args.now, max_age=args.max_age).to_dict()
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        if result["status"] != "resumable":
            raise SystemExit(2)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "corrupt", "diagnostics": [str(error)]},
                         sort_keys=True, separators=(",", ":")), file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    main()
