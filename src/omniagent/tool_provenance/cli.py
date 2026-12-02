"""Inspect and validate exported tool-provenance JSONL ledgers."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .ledger import export_jsonl, import_jsonl, reconstruct


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-tool-provenance")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="validate JSONL integrity and parent links")
    validate.add_argument("ledger")
    ancestry = commands.add_parser("ancestry", help="print an effect and its ancestry")
    ancestry.add_argument("ledger")
    ancestry.add_argument("effect_id")
    export = commands.add_parser("export", help="validate and emit canonical JSONL")
    export.add_argument("ledger")
    args = parser.parse_args()
    records, diagnostics = import_jsonl(Path(args.ledger).read_bytes())
    if diagnostics:
        for diagnostic in diagnostics:
            print(diagnostic, file=sys.stderr)
        raise SystemExit(2)
    if args.command == "ancestry":
        records, diagnostics = reconstruct(records, args.effect_id)
        if diagnostics:
            for diagnostic in diagnostics:
                print(diagnostic, file=sys.stderr)
            raise SystemExit(2)
    output = export_jsonl(records)
    if args.command == "validate":
        print(json.dumps({"valid": True, "records": len(records)}, sort_keys=True))
    else:
        sys.stdout.buffer.write(output)


if __name__ == "__main__":
    main()
