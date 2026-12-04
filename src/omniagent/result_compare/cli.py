"""Command-line comparison of two saved folder-task runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import ComparisonStore
from .report import render_html


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent compare")
    parser.add_argument("left_run_id")
    parser.add_argument("right_run_id")
    parser.add_argument("--data-dir", default=".folder_tasks")
    parser.add_argument("--html", help="write a portable HTML comparison summary")
    parser.add_argument("--notes", help="save notes with this comparison")
    parser.add_argument("--prefer", help="preferred run ID, or left/right")
    args = parser.parse_args(argv)
    try:
        store = ComparisonStore(args.data_dir)
        comparison = store.create(args.left_run_id, args.right_run_id)
        preferred = args.prefer
        if preferred in {"left", "right"}:
            preferred = comparison[preferred]["run_id"]
        if args.notes is not None or preferred is not None:
            comparison = store.update(
                comparison["id"], notes=args.notes, preferred_run_id=preferred
            )
        if args.html:
            destination = Path(args.html)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(render_html(comparison), encoding="utf-8")
        print(json.dumps(comparison, ensure_ascii=False, indent=2, sort_keys=True))
        if args.html:
            print(f"HTML summary: {Path(args.html).resolve()}")
    except (OSError, ValueError, KeyError) as error:
        print(f"run comparison: {error}", file=sys.stderr)
        return 2
    return 0
