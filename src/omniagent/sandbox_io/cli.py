"""Command-line replay for brokered sandbox I/O decisions."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import CapabilityManifest, replay_jsonl


def main() -> int:
    parser = argparse.ArgumentParser(prog="omniagent-sandbox-io-replay")
    parser.add_argument("requests", help="recorded I/O request JSONL")
    parser.add_argument("--policy", required=True, help="baseline manifest JSON")
    parser.add_argument("--candidate", help="candidate manifest for version comparison")
    args = parser.parse_args()
    try:
        baseline = CapabilityManifest.from_dict(json.loads(Path(args.policy).read_text()))
        candidate = (CapabilityManifest.from_dict(json.loads(Path(args.candidate).read_text()))
                     if args.candidate else None)
        sys.stdout.write(replay_jsonl(args.requests, baseline, candidate))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
