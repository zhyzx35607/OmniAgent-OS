"""Print a deterministic summary by replaying a budget ledger JSONL file."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .ledger import Account, BudgetLedger


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-budget-ledger")
    parser.add_argument("accounts", help="JSON array of typed account records")
    parser.add_argument("entries", help="JSONL ledger entries")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()
    account_data = json.loads(Path(args.accounts).read_text(encoding="utf-8"))
    accounts = [Account(**raw) for raw in account_data]
    ledger = BudgetLedger.read_jsonl(accounts, args.entries)
    summary = ledger.summary()
    print(
        json.dumps(
            summary, sort_keys=True, separators=(",", ":"), indent=2 if args.pretty else None
        )
    )


if __name__ == "__main__":
    main()
