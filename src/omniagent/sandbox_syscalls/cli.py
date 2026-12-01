"""Bounded JSONL fixture runner for syscall policy decisions."""

from __future__ import annotations

import argparse
import json
import sys

from .model import MAX_DOCUMENT_BYTES, DecisionLedger, Request, SyscallPolicy, evaluate


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-syscalls")
    parser.add_argument("--policy", required=True)
    parser.add_argument("--input", default="-")
    args = parser.parse_args()
    if args.policy == "-":
        if args.input == "-":
            parser.error("--policy and --input cannot both read from stdin")
        policy_data = sys.stdin.buffer.read(MAX_DOCUMENT_BYTES + 1)
    else:
        with open(args.policy, "rb") as policy_file:
            policy_data = policy_file.read(MAX_DOCUMENT_BYTES + 1)
    policy = SyscallPolicy.loads(policy_data)
    if args.input == "-":
        source = sys.stdin.buffer
    else:
        source = open(args.input, "rb")
    try:
        ledgers: dict[str, DecisionLedger] = {}
        while True:
            line = source.readline(MAX_DOCUMENT_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_DOCUMENT_BYTES:
                raise ValueError("fixture line exceeds size limit")
            if not line.strip():
                continue
            item = Request.from_dict(json.loads(line))
            ledger = ledgers.setdefault(item.run_id, DecisionLedger(item.run_id))
            decision = evaluate(policy, item)
            record = ledger.append(item, decision)
            print(json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":")))
    finally:
        if source is not sys.stdin.buffer:
            source.close()


if __name__ == "__main__":
    main()
