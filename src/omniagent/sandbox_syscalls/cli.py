"""Bounded JSONL fixture runner for syscall policy decisions."""

from __future__ import annotations

import argparse
import json
import sys

from .model import MAX_DOCUMENT_BYTES, DecisionRecord, Request, SyscallPolicy, evaluate


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-syscalls")
    parser.add_argument("--policy", required=True)
    parser.add_argument("--input", default="-")
    args = parser.parse_args()
    if args.policy == "-":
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
        sequence = 0
        while True:
            line = source.readline(MAX_DOCUMENT_BYTES + 1)
            if not line:
                break
            sequence += 1
            if len(line) > MAX_DOCUMENT_BYTES:
                raise ValueError("fixture line exceeds size limit")
            if not line.strip():
                continue
            if len(line) > MAX_DOCUMENT_BYTES:
                raise ValueError("fixture line exceeds size limit")
            item = Request.from_dict(json.loads(line))
            decision = evaluate(policy, item)
            args_bytes = sum(len(arg.encode("utf-8")) for arg in item.arguments)
            record = DecisionRecord(sequence, decision, len(item.arguments), args_bytes)
            print(json.dumps(record.to_dict(), sort_keys=True, separators=(",", ":")))
    finally:
        if source is not sys.stdin.buffer:
            source.close()


if __name__ == "__main__":
    main()
