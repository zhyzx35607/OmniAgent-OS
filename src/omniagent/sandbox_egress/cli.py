"""Evaluate a JSONL scenario without making network requests."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import EgressBroker, EgressPolicy, EgressRequest, EgressRule


def evaluate_lines(lines: list[str]) -> str:
    policies: dict[str, EgressPolicy] = {}
    requests: list[EgressRequest] = []
    for line in lines:
        value = json.loads(line)
        if "policy" in value:
            policy = value["policy"]
            policies[value["run_id"]] = EgressPolicy(
                tuple(EgressRule(**item) for item in policy.get("rules", [])),
                policy.get("max_requests", 0), policy.get("max_bytes", 0))
        elif "request" in value:
            requests.append(EgressRequest(**value["request"]))
        else:
            raise ValueError("each JSONL line must contain policy or request")
    broker = EgressBroker(policies)
    for request in requests:
        broker.evaluate(request)
    return broker.jsonl()


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-egress")
    parser.add_argument("scenario", nargs="?", type=Path)
    args = parser.parse_args()
    if args.scenario:
        lines = args.scenario.read_text(encoding="utf-8").splitlines()
    else:
        lines = sys.stdin.read().splitlines()
    sys.stdout.write(evaluate_lines(lines))


if __name__ == "__main__":
    main()
