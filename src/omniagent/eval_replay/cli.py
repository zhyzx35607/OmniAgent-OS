"""Command-line runner for deterministic evaluation replay corpora."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .core import FixtureError, load_scenario, replay_scenario


def run_corpus(paths: list[str | Path]) -> dict[str, Any]:
    results = []
    for path in sorted((Path(item) for item in paths), key=lambda item: item.as_posix()):
        try:
            scenario = load_scenario(path)
            result = replay_scenario(scenario)
            for mismatch in result["mismatches"]:
                mismatch["source"] = str(path)
            results.append(result)
        except FixtureError as error:
            results.append({"scenario_id": None, "status": "invalid_fixture",
                            "source": str(path), "error": str(error)})
    return {"schema_version": 1, "results": results,
            "summary": {status: sum(row["status"] == status for row in results)
                        for status in ("pass", "mismatch", "invalid_fixture")}}


def main() -> int:
    parser = argparse.ArgumentParser(prog="omniagent-eval-replay")
    parser.add_argument("paths", nargs="+", help="scenario files or corpus directories")
    args = parser.parse_args()
    files = []
    for item in args.paths:
        path = Path(item)
        files.extend(sorted(path.rglob("*.json")) if path.is_dir() else [path])
    report = run_corpus(files)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return int(report["summary"]["mismatch"] > 0 or report["summary"]["invalid_fixture"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
