"""Deterministic JSONL scenario runner for capability lease decisions."""

from __future__ import annotations

import argparse
import json
import sys

from .enforcement import run_cooperative_scenario


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jsonl", action="store_true", help="emit one JSON object per line")
    parser.parse_args(argv)
    print(json.dumps(run_cooperative_scenario(), sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main(sys.argv[1:])
