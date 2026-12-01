"""Minimal command-line entry point."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .eval import EvalArena, load_suite, render_markdown
from .eval.arena import compare_results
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
    evaluate = sub.add_parser("eval")
    eval_sub = evaluate.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run")
    eval_run.add_argument("--suite", required=True)
    eval_run.add_argument("--baseline")
    eval_run.add_argument("--format", choices=("markdown", "json"), default="markdown")
    eval_run.add_argument("--pass-k", type=int, default=1)
    eval_run.add_argument("--output")
    distributed = sub.add_parser("distributed")
    distributed_sub = distributed.add_subparsers(dest="distributed_command", required=True)
    demo = distributed_sub.add_parser("demo")
    demo.add_argument("--store")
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
    elif args.command == "eval":
        suite = load_suite(args.suite)
        router = LLMRouter({"mock": MockProvider()})

        def agent(scenario):
            prompt = str(scenario.get("input", ""))
            output = router.generate(prompt)
            return {
                "output": output,
                "input_tokens": len(prompt.split()),
                "output_tokens": len(output.split()),
                "tool_calls": [],
            }

        result = EvalArena(agent).run(suite, pass_k=args.pass_k)
        comparison = compare_results(result, load_suite(args.baseline)) if args.baseline else None
        if args.format == "json":
            rendered = json.dumps(
                {"result": result, "comparison": comparison}, indent=2, sort_keys=True
            )
        else:
            rendered = render_markdown(result, comparison)
        if args.output:
            Path(args.output).write_text(rendered, encoding="utf-8")
        else:
            print(rendered, end="")
    elif args.command == "distributed":
        from .distributed.demo import run_demo

        print(json.dumps(run_demo(args.store), indent=2, sort_keys=True))
    else:
        print(json.dumps({"status": "ready", "providers": ["mock"]}))
