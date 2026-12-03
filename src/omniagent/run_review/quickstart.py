"""Run two sample agent tasks and create a shareable run-review report."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from omniagent.trace import EventLedger
from omniagent.trace_graph import TraceEvent, dump_jsonl


def _record_run(root: Path, run_id: str, prompt: str) -> Path:
    bundle = root / run_id
    artifact_dir = bundle / "artifacts"
    artifact_dir.mkdir(parents=True)
    ledger_path = bundle / "events.sqlite"
    started_wall_ns = time.time_ns()
    started_monotonic_ns = time.perf_counter_ns()
    completed = subprocess.run(
        [sys.executable, "-m", "omniagent.cli", "run", prompt, "--trace", str(ledger_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    elapsed_ns = time.perf_counter_ns() - started_monotonic_ns
    finished_wall_ns = time.time_ns()
    print(completed.stdout, end="", flush=True)

    events = EventLedger(ledger_path).events("cli-run")
    if not events:
        raise RuntimeError(f"the agent run {run_id!r} did not record an answer")
    answer = events[-1].payload["output"]
    graph_events = (
        TraceEvent.create(
            run_id=run_id,
            sequence=0,
            event_type="run_started",
            wall_time_ns=started_wall_ns,
            monotonic_ns=0,
        ),
        TraceEvent.create(
            run_id=run_id,
            sequence=1,
            event_type="step_started",
            step_id="answer",
            wall_time_ns=started_wall_ns,
            monotonic_ns=0,
        ),
        TraceEvent.create(
            run_id=run_id,
            sequence=2,
            event_type="step_finished",
            step_id="answer",
            terminal_state="succeeded",
            wall_time_ns=finished_wall_ns,
            monotonic_ns=elapsed_ns,
        ),
        TraceEvent.create(
            run_id=run_id,
            sequence=3,
            event_type="run_finished",
            terminal_state="succeeded",
            wall_time_ns=finished_wall_ns,
            monotonic_ns=elapsed_ns,
        ),
    )
    (bundle / "trace.jsonl").write_text(dump_jsonl(graph_events), encoding="utf-8")
    (artifact_dir / "answer.txt").write_text(answer, encoding="utf-8")
    manifest = {
        "run_id": run_id,
        "trace": "trace.jsonl",
        "final_answer": {"text": answer, "event_id": graph_events[2].event_id},
        "artifacts": [
            {
                "name": "answer.txt",
                "path": "artifacts/answer.txt",
                "event_id": graph_events[2].event_id,
            }
        ],
    }
    (bundle / "run.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="run-review.html", help="report path to create")
    parser.add_argument("--open", action="store_true", help="open the report in a browser")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="omniagent-run-review-") as directory:
        root = Path(directory)
        run_a = _record_run(
            root, "run-a", "Summarize why trace links help debugging in one sentence."
        )
        run_b = _record_run(
            root, "run-b", "Give two concise bullet points on why trace links help debugging."
        )
        command = [
            sys.executable,
            "-m",
            "omniagent.run_review",
            "compare",
            str(run_a),
            str(run_b),
            "--html",
            args.output,
        ]
        if args.open:
            command.append("--open")
        subprocess.run(command, check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
