"""Command-line interface for producing portable run-review reports."""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

from .compare import RunReview, compare_runs, load_run
from .report import render_html


def _summary(run_a: RunReview, run_b: RunReview) -> str:
    comparison = compare_runs(run_a, run_b)
    answer = "changed" if comparison["answer_changed"] else "unchanged"
    artifact_names = comparison["changed_artifacts"]
    artifacts = ", ".join(artifact_names) if artifact_names else "none"
    elapsed_delta = comparison["elapsed_delta_ns"] / 1_000_000_000
    return (
        f"Answers: {answer}\n"
        f"Changed artifacts: {artifacts}\n"
        f"Elapsed: {_seconds(run_a.elapsed_ns)} → {_seconds(run_b.elapsed_ns)} "
        f"({elapsed_delta:+.6g} s)\n"
        f"Recorded cost: {_measurement(run_a, 'cost_usd')} → "
        f"{_measurement(run_b, 'cost_usd')}\n"
        f"Recorded tokens: {_measurement(run_a, 'total_tokens')} → "
        f"{_measurement(run_b, 'total_tokens')}"
    )


def _seconds(nanoseconds: int) -> str:
    return f"{nanoseconds / 1_000_000_000:.6g} s"


def _measurement(run: RunReview, name: str) -> str:
    value = run.measurements.get(name)
    if value is None:
        return "unavailable"
    if name == "cost_usd":
        return f"${value:.6g}"
    return f"{value:g}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m omniagent.run_review",
        description="Compare two completed run bundles in a portable HTML report.",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)
    compare = subcommands.add_parser("compare", help="compare two completed run bundles")
    compare.add_argument("run_a", help="Run A directory or run.json manifest")
    compare.add_argument("run_b", help="Run B directory or run.json manifest")
    compare.add_argument("--html", required=True, help="write the portable HTML report here")
    compare.add_argument("--open", action="store_true", help="open the report in a browser")
    args = parser.parse_args(argv)

    try:
        run_a, run_b = load_run(args.run_a), load_run(args.run_b)
        destination = Path(args.html)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(render_html(run_a, run_b), encoding="utf-8")
        print(_summary(run_a, run_b))
        print(f"HTML report: {destination.resolve()}")
        if args.open:
            webbrowser.open(destination.resolve().as_uri())
    except (OSError, ValueError) as error:
        print(f"run review: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
