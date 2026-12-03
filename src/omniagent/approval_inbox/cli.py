"""Command handlers for the local approval inbox."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path
from typing import Any

from .adapters import apply_decision
from .core import Inbox, render_comparison
from .workflow import create_demo_item, run_smoke


def run(args: Namespace) -> None:
    inbox = Inbox(args.store)
    action = args.approval_inbox_action
    if action == "list":
        items = inbox.list() if args.all else inbox.pending()
        _print(
            [
                {
                    "item_id": item.item_id,
                    "run_id": item.run_id,
                    "step_id": item.step_id,
                    "action": item.action,
                    "status": item.status,
                    "reason": item.reason,
                    "artifacts": [artifact.artifact_id for artifact in item.artifacts],
                }
                for item in items
            ]
        )
        return
    if action == "demo":
        item = create_demo_item(inbox, ledger_path=_ledger_path(args.store))
        _print({"item": item.to_dict(), "comparison": render_comparison(item)})
        return
    if action == "smoke":
        result = run_smoke(args.store, ledger_path=_ledger_path(args.store))
        _print({**result, "status": "passed"})
        return

    item = inbox.get(args.item_id)
    if action == "show":
        print(render_comparison(item))
        print("Run context:")
        _print(item.run_context)
        return

    decision = {
        "approve": "approve",
        "reject": "reject",
        "request-changes": "request_changes",
    }[action]
    decided = inbox.decide(item.item_id, decision, getattr(args, "note", None))
    resumed = apply_decision(decided, _ledger_path(args.store))
    _print({"item": decided.to_dict(), "resume": resumed})


def _ledger_path(store: str | Path) -> Path:
    return Path(store).with_suffix(".runs.sqlite")


def _print(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))
