import json

import pytest

from omniagent.trace_query import Query, TraceIndex, TraceQueryError, load_jsonl
from omniagent.trace_query.cli import main


def test_graph_diagnostics_filters_and_critical_path(tmp_path):
    rows = [
        {"event_id": "r", "run_id": "x", "agent_id": "a", "timestamp": 0, "end_time": 1},
        {"event_id": "b", "run_id": "x", "agent_id": "b", "timestamp": 1, "end_time": 4,
         "parent_id": "r", "tool": "search", "outcome": "ok"},
        {"event_id": "c", "run_id": "x", "agent_id": "c", "timestamp": 1, "end_time": 4,
         "parent_id": "r", "tool": "write", "outcome": "failed"},
        {"event_id": "orphan", "run_id": "x", "agent_id": "b", "timestamp": 5, "parent_id": "gone"},
    ]
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    records, diagnostics = load_jsonl(path)
    index = TraceIndex(records, diagnostics)
    assert index.critical_path()["event_ids"] == ["r", "b"]
    assert index.critical_path()["duration"] == 4
    result = index.query(Query(agents=("b",), tools=("search",), outcomes=("ok",)))
    assert result["aggregates"]["count"] == 1
    assert any(item["code"] == "missing_parent" for item in index.diagnostics)


def test_duplicate_and_timestamp_diagnostics_and_invalid_input(tmp_path):
    rows = [
        {"event_id": "p", "run_id": "x", "agent_id": "a", "timestamp": 3},
        {"event_id": "c", "run_id": "x", "agent_id": "a", "timestamp": 2, "parent_id": "p"},
        {"event_id": "c", "run_id": "x", "agent_id": "a", "timestamp": 4},
    ]
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows))
    records, diagnostics = load_jsonl(path)
    index = TraceIndex(records, diagnostics)
    codes = {item["code"] for item in index.diagnostics}
    assert codes == {"duplicate_id", "timestamp_inconsistency"}
    path.write_text('{"event_id":')
    with pytest.raises(TraceQueryError):
        load_jsonl(path)


def test_cli_json_is_repeatable(capsys):
    import sys
    from pathlib import Path

    fixture = Path(__file__).parents[1] / "examples" / "agent-trace-query.jsonl"
    sys.argv = ["omniagent-trace-query", str(fixture)]
    main()
    first = capsys.readouterr().out
    sys.argv = ["omniagent-trace-query", str(fixture)]
    main()
    second = capsys.readouterr().out
    assert first == second
    assert json.loads(first)["critical_path"]["event_ids"] == ["root", "research", "review"]
