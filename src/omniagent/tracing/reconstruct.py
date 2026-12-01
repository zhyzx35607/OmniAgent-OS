"""Trace loading, causal validation, and deterministic summary calculations."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .model import TraceEvent, TraceSpan, record_from_dict


def load_jsonl(path: str | Path) -> tuple[list[TraceSpan | TraceEvent], list[str]]:
    records: list[TraceSpan | TraceEvent] = []
    diagnostics: list[str] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return [], [f"cannot read trace: {error}"]
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            diagnostics.append(f"line {line_number}: blank lines are invalid")
            continue
        try:
            value = json.loads(
                line,
                parse_constant=lambda token: (_ for _ in ()).throw(ValueError(token)),
            )
            records.append(record_from_dict(value))
        except (json.JSONDecodeError, ValueError) as error:
            diagnostics.append(f"line {line_number}: {error}")
    return records, diagnostics


def validate_records(
    records: list[TraceSpan | TraceEvent], parse_errors: list[str] | None = None
) -> list[str]:
    diagnostics = list(parse_errors or [])
    spans: dict[str, TraceSpan] = {}
    events: set[str] = set()
    run_ids: set[str] = set()
    previous_timestamps: dict[str, int] = {}
    complete_runs: set[str] = set()
    opened_runs: set[str] = set()
    span_runs: dict[str, str] = {}
    for index, record in enumerate(records):
        run_ids.add(record.run_id)
        timestamp = record.start_ns if isinstance(record, TraceSpan) else record.timestamp_ns
        if timestamp < previous_timestamps.get(record.run_id, -1):
            diagnostics.append(f"record {index + 1}: invalid ordering, timestamp regressed")
        previous_timestamps[record.run_id] = max(
            previous_timestamps.get(record.run_id, -1), timestamp
        )
        if isinstance(record, TraceSpan):
            if record.end_ns is None:
                diagnostics.append(f"span {record.span_id}: incomplete span, end timestamp missing")
            if record.span_id in spans:
                diagnostics.append(
                    f"record {index + 1}: duplicate span identifier {record.span_id}"
                )
            else:
                spans[record.span_id] = record
                span_runs[record.span_id] = record.run_id
            if record.parent_span_id:
                if record.parent_span_id == record.span_id:
                    diagnostics.append(f"span {record.span_id}: self-parent link")
                elif record.parent_span_id not in spans:
                    # Parents may appear later in JSONL, so checked after collecting records.
                    pass
                elif spans[record.parent_span_id].run_id != record.run_id:
                    diagnostics.append(f"span {record.span_id}: parent belongs to another run")
            if record.name in {"run", "run.root"}:
                opened_runs.add(record.run_id)
            if record.status == "INCOMPLETE":
                opened_runs.add(record.run_id)
            if record.end_ns is not None and record.name == "run.complete":
                complete_runs.add(record.run_id)
        else:
            if record.event_id in events:
                diagnostics.append(
                    f"record {index + 1}: duplicate event identifier {record.event_id}"
                )
            events.add(record.event_id)
            if record.kind == "run.started":
                opened_runs.add(record.run_id)
            elif record.kind == "run.completed":
                complete_runs.add(record.run_id)
    all_span_ids = {record.span_id for record in records if isinstance(record, TraceSpan)}
    for span in (record for record in records if isinstance(record, TraceSpan)):
        if span.parent_span_id and span.parent_span_id not in all_span_ids:
            diagnostics.append(f"span {span.span_id}: missing parent {span.parent_span_id}")
        for link in span.links:
            if link not in all_span_ids:
                diagnostics.append(f"span {span.span_id}: missing causal link target {link}")
            elif span_runs.get(link) != span.run_id:
                diagnostics.append(
                    f"span {span.span_id}: causal link target belongs to another run"
                )
    for run_id in sorted(opened_runs - complete_runs):
        diagnostics.append(f"run {run_id}: incomplete run, completion record missing")
    parent_by_span = {
        record.span_id: record.parent_span_id for record in records if isinstance(record, TraceSpan)
    }
    reported_cycles: set[frozenset[str]] = set()
    for span_id in parent_by_span:
        path: list[str] = []
        positions: dict[str, int] = {}
        current: str | None = span_id
        while current is not None and current in parent_by_span:
            if current in positions:
                cycle = frozenset(path[positions[current] :])
                if cycle not in reported_cycles:
                    diagnostics.append(f"span {span_id}: parent cycle detected")
                    reported_cycles.add(cycle)
                break
            positions[current] = len(path)
            path.append(current)
            current = parent_by_span[current]
    return diagnostics


def summarize(records: list[TraceSpan | TraceEvent]) -> dict[str, Any]:
    spans = [record for record in records if isinstance(record, TraceSpan)]
    run_ids = sorted({record.run_id for record in records})
    by_agent: dict[str, list[TraceSpan]] = defaultdict(list)
    tools: dict[str, list[int]] = defaultdict(list)
    for span in spans:
        agent = str(span.attributes.get("agent", "unknown"))
        by_agent[agent].append(span)
        if span.kind == "tool" and span.end_ns is not None:
            tools[span.name].append(span.end_ns - span.start_ns)
    agent_summaries = {}
    for agent, agent_spans in sorted(by_agent.items()):
        # Critical path is longest root-to-leaf duration path in the parent graph.
        indexed = {span.span_id: span for span in spans}
        children: dict[str, list[TraceSpan]] = defaultdict(list)
        for span in spans:
            if span.parent_span_id in indexed:
                children[span.parent_span_id].append(span)

        def longest(
            span: TraceSpan, graph: dict[str, list[TraceSpan]], path: frozenset[str]
        ) -> int:
            if span.span_id in path:
                return 0
            own = (span.end_ns or span.start_ns) - span.start_ns
            return own + max(
                (
                    longest(child, graph, path | {span.span_id})
                    for child in graph.get(span.span_id, [])
                ),
                default=0,
            )

        agent_summaries[agent] = {
            "span_count": len(agent_spans),
            "critical_path_ns": max(
                (
                    longest(span, children, frozenset())
                    for span in agent_spans
                    if span.parent_span_id not in indexed
                ),
                default=0,
            ),
        }
    return {
        "schema_version": 1,
        "run_ids": run_ids,
        "record_count": len(records),
        "span_count": len(spans),
        "event_count": len(records) - len(spans),
        "per_agent": agent_summaries,
        "tool_latency_ns": {
            name: {
                "count": len(values),
                "total": sum(values),
                "mean": sum(values) / len(values),
                "max": max(values),
            }
            for name, values in sorted(tools.items())
        },
    }
