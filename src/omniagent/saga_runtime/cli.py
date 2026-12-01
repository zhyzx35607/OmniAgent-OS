"""Command line interface for replaying and advancing saga logs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .model import Saga
from .store import SagaLog


def _outcome(value: Any) -> tuple[str, Any]:
    if isinstance(value, str):
        return value, None
    if isinstance(value, dict) and set(value) == {"status", "result"}:
        return value["status"], value["result"]
    raise ValueError("outcome must be a status string or {status, result} object")


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-saga")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start")
    start.add_argument("log")
    start.add_argument("saga", help="versioned saga definition JSON")
    replay = sub.add_parser("replay")
    replay.add_argument("log")
    replay.add_argument("--outcomes", help="JSON array of deterministic step outcomes")
    replay.add_argument("--compensate", action="store_true")
    replay.add_argument("--pretty", action="store_true", help="indent the replay report")
    args = parser.parse_args()
    args.pretty = getattr(args, "pretty", False)
    log = SagaLog(args.log)
    if args.command == "start":
        log.start(Saga.from_dict(json.loads(Path(args.saga).read_text(encoding="utf-8"))))
    elif args.outcomes:
        outcomes = json.loads(Path(args.outcomes).read_text(encoding="utf-8"))
        if not isinstance(outcomes, list):
            parser.error("outcomes must be a JSON array")
        for item in outcomes:
            if not isinstance(item, dict) or set(item) not in (
                {"step_id", "status", "result"}, {"step_id", "status"}
            ):
                parser.error("each outcome requires step_id and status with optional result")
            status, result = _outcome({"status": item["status"], "result": item.get("result")})
            if status == "compensation_started":
                log.begin_compensation()
            else:
                log.transition(item["step_id"], status, result)
    if args.command == "replay" and args.compensate:
        log.begin_compensation()
    print(json.dumps({"state": log.replay(), "recovery_actions": log.recovery_actions()},
                     sort_keys=True, separators=(",", ":"),
                     indent=2 if args.pretty else None))
