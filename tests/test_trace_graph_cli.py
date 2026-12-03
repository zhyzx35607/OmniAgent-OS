"""CLI integration coverage for deterministic trace ingestion and recovery."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from omniagent.trace_graph import TraceEvent, dump_jsonl

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "data" / "trace_graph_seed.jsonl"


def _invoke(*arguments: str) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, "-m", "omniagent.trace_graph.cli", *arguments],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
    )


def test_cli_ingest_queries_and_outputs_are_deterministic(tmp_path: Path) -> None:
    normalized = tmp_path / "normalized.jsonl"
    ingest = _invoke("ingest", str(FIXTURE), "--output", str(normalized))
    assert ingest.returncode == 0, ingest.stderr
    assert json.loads(ingest.stdout) == {
        "accepted_events": 18,
        "run_ids": ["seeded-graph"],
        "schema_version": 1,
        "tail_recovered": False,
    }
    assert normalized.read_bytes() == FIXTURE.read_bytes()

    replay = _invoke("replay", str(normalized))
    assert replay.returncode == 0, replay.stderr
    replay_record = json.loads(replay.stdout)
    assert replay_record["event_count"] == 18
    assert [event["sequence"] for event in replay_record["events"]] == list(range(18))
    assert _invoke("replay", str(normalized)).stdout == replay.stdout

    summary = _invoke("summary", str(normalized))
    assert summary.returncode == 0, summary.stderr
    report = json.loads(summary.stdout)
    assert report["critical_path"]["duration_ns"] == 5_000
    fan_out = {item["parent_span_id"]: item for item in report["fan_out"]}
    assert fan_out[None]["child_span_ids"] == ["root"]
    assert fan_out["root"]["child_span_ids"] == [
        "parallel-left",
        "parallel-right",
        "tool-try-1",
        "tool-try-2",
    ]
    assert report["failed_tool_attribution"] == [
        {
            "attempt": 1,
            "failure": {"message": "temporary timeout", "source": "tool_executor"},
            "run_id": "seeded-graph",
            "retries_for_tool": 1,
            "span_id": "tool-try-1",
            "step_id": "agent-step",
            "tool_name": "search",
        }
    ]
    latency = report["latency_decomposition"]
    assert latency["run_elapsed_ns"] == 6_200
    assert latency["retry_wait_ns"] == 200
    assert latency["wall_elapsed_ns"] == 0
    assert latency["wall_clock_adjustment_ns"] == -7_200
    digest = hashlib.sha256(summary.stdout.encode("utf-8")).hexdigest()
    assert hashlib.sha256(_invoke("summary", str(normalized)).stdout.encode()).hexdigest() == digest

    critical = _invoke("critical-path", str(normalized), "--run-id", "seeded-graph")
    assert critical.returncode == 0, critical.stderr
    assert json.loads(critical.stdout)["duration_ns"] == 5_000


def test_cli_recovers_partial_and_corrupted_final_records(tmp_path: Path) -> None:
    seed = FIXTURE.read_text(encoding="utf-8")
    partial = tmp_path / "partial.jsonl"
    partial.write_text(seed + '{"schema_version":1,"event_id":', encoding="utf-8")
    recovered_partial = _invoke("summary", str(partial), "--recover-tail")
    assert recovered_partial.returncode == 0, recovered_partial.stderr
    assert json.loads(recovered_partial.stdout)["tail_recovered"] is True
    assert json.loads(recovered_partial.stdout)["event_count"] == 18

    corrupted = tmp_path / "corrupted.jsonl"
    corrupted.write_text(seed + seed.splitlines()[0] + "\n", encoding="utf-8")
    recovered_corruption = _invoke("summary", str(corrupted), "--recover-tail")
    assert recovered_corruption.returncode == 0, recovered_corruption.stderr
    assert json.loads(recovered_corruption.stdout)["tail_recovered"] is True
    assert json.loads(recovered_corruption.stdout)["event_count"] == 18

    invalid_utf8 = tmp_path / "invalid-utf8.jsonl"
    invalid_utf8.write_bytes(seed.encode("utf-8") + b"\xff\n")
    recovered_utf8 = _invoke("summary", str(invalid_utf8), "--recover-tail")
    assert recovered_utf8.returncode == 0, recovered_utf8.stderr
    assert json.loads(recovered_utf8.stdout)["tail_recovered"] is True
    assert json.loads(recovered_utf8.stdout)["event_count"] == 18

    interior = tmp_path / "interior-corruption.jsonl"
    rows = seed.encode("utf-8").splitlines(keepends=True)
    rows[4] = b"\xff\n"
    interior.write_bytes(b"".join(rows))
    rejected_interior = _invoke("summary", str(interior), "--recover-tail")
    assert rejected_interior.returncode == 2

    strict = _invoke("summary", str(partial))
    assert strict.returncode == 2


def test_cli_counts_attempts_per_tool(tmp_path: Path) -> None:
    events = []

    def append(sequence: int, event_type: str, **fields: object) -> None:
        events.append(
            TraceEvent.create(
                run_id="two-tools",
                sequence=sequence,
                event_type=event_type,
                wall_time_ns=sequence,
                monotonic_ns=sequence,
                **fields,
            )
        )

    append(0, "run_started")
    append(1, "step_started", step_id="step")
    append(2, "span_started", step_id="step", span_id="root")
    append(
        3,
        "tool_attempt_started",
        step_id="step",
        span_id="root",
        attempt=1,
        tool_name="search",
    )
    append(
        4,
        "tool_attempt_started",
        step_id="step",
        span_id="root",
        attempt=1,
        tool_name="fetch",
    )
    source = tmp_path / "two-tools.jsonl"
    source.write_text(dump_jsonl(events), encoding="utf-8")

    summary = _invoke("summary", str(source))

    assert summary.returncode == 0, summary.stderr
    assert json.loads(summary.stdout)["attempt_count"] == 2
