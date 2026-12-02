import json

from omniagent.trace_replay.cli import main
from omniagent.trace_replay.model import TraceEvent, dump_jsonl


def _trace(decision: str) -> str:
    return dump_jsonl([
        TraceEvent("run-1", "step-1", "cause-1", "decision",
                   {"decision": decision, "expected_decision": "continue"}, 0),
        TraceEvent("run-1", "step-2", "cause-1", "tool_result",
                   {"call_id": "tool-1", "result": {"ok": True}}, 1),
    ])


def test_cli_reports_stable_first_decision_divergence(tmp_path, capsys):
    trace = tmp_path / "trace.jsonl"
    trace.write_text(_trace("continue"), encoding="utf-8")
    assert main([str(trace)]) == 0
    first = capsys.readouterr().out
    assert main([str(trace)]) == 0
    second = capsys.readouterr().out
    assert first == second
    assert json.loads(first)["report"]["diverged"] is False

    trace.write_text(_trace("stop"), encoding="utf-8")
    assert main([str(trace)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["report"]["diverged"] is True
    assert report["report"]["first_index"] == 0
    assert report["report"]["expected"]["payload"]["decision"] == "continue"
    assert report["report"]["actual"]["payload"]["decision"] == "stop"
