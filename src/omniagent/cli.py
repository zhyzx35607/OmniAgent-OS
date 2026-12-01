"""Minimal command-line entry point."""

from __future__ import annotations

import argparse
import json

from .router import LLMRouter, MockProvider
from .trace import EventLedger


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("prompt")
    run.add_argument("--trace", default="omniagent.sqlite")
    trace = sub.add_parser("trace")
    trace.add_argument("run_id", nargs="?")
    trace.add_argument("--store", default="omniagent.sqlite")
    replay = sub.add_parser("replay")
    replay.add_argument("run_id")
    replay.add_argument("--store", default="omniagent.sqlite")
    sub.add_parser("eval")
    args = parser.parse_args()
    if args.command == "run":
        ledger = EventLedger(args.trace)
        rid = "cli-run"
        output = LLMRouter({"mock": MockProvider()}).generate(args.prompt)
        ledger.append(rid, "llm.completed", 0, {"prompt": args.prompt, "output": output})
        print(json.dumps({"run_id": rid, "output": output}))
    elif args.command == "trace":
        print(
            json.dumps(
                [event.__dict__ for event in EventLedger(args.store).events(args.run_id)], indent=2
            )
        )
    elif args.command == "replay":
        events = EventLedger(args.store).events(args.run_id)
        if not events or events[-1].kind != "llm.completed":
            raise SystemExit("run has no replayable LLM event")
        output = LLMRouter({"mock": MockProvider()}).generate(events[-1].payload["prompt"])
        print(json.dumps({"matches": output == events[-1].payload["output"], "output": output}))
    else:
        print(json.dumps({"status": "ready", "providers": ["mock"]}))
