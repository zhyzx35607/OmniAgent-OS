"""Command line tools for runtime contract checks and version comparisons."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .core import Contract, compare_contracts, validate_payload


def _read_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-tool-contracts")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="validate a JSON payload against a contract")
    validate.add_argument("--contract", required=True)
    validate.add_argument("--payload", required=True)
    validate.add_argument("--direction", choices=("input", "output"), default="input")
    validate.add_argument("--max-diagnostics", type=int, default=100)
    compare = commands.add_parser("compare", help="classify changes between contract versions")
    compare.add_argument("--old", required=True)
    compare.add_argument("--new", required=True)
    args = parser.parse_args()
    try:
        if args.command == "validate":
            contract = Contract.from_dict(_read_json(args.contract))
            diagnostics = validate_payload(
                contract,
                _read_json(args.payload),
                direction=args.direction,
                max_diagnostics=args.max_diagnostics,
            )
            result = {
                "valid": not diagnostics,
                "diagnostics": [item.to_dict() for item in diagnostics],
            }
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
            raise SystemExit(0 if result["valid"] else 1)
        report = compare_contracts(
            Contract.from_dict(_read_json(args.old)), Contract.from_dict(_read_json(args.new))
        )
        print(json.dumps(report.to_dict(), sort_keys=True, separators=(",", ":")))
        raise SystemExit(1 if report.classification == "breaking" else 0)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
