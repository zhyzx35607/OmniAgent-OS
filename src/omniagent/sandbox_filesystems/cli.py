"""Run versioned filesystem isolation scenarios from JSONL."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from .core import run_scenario


def main() -> int:
    parser = argparse.ArgumentParser(prog="omniagent-sandbox-filesystems")
    parser.add_argument("scenarios", help="version 1 JSONL scenarios")
    args = parser.parse_args()
    try:
        with Path(args.scenarios).open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, 1):
                record = json.loads(line)
                if set(record) != {"schema_version", "source"} or record["schema_version"] != 1:
                    raise ValueError(f"invalid scenario at line {number}")
                source = Path(record["source"]).resolve(strict=True)
                with tempfile.TemporaryDirectory(prefix="omniagent-fs-") as scratch:
                    sys.stdout.write(run_scenario(source, Path(scratch) / "scratch"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
