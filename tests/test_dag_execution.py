import asyncio
import json

import pytest

from omniagent.dag_execution import ExecutionCoordinator, TaskGraph
from omniagent.dag_execution.replay import replay_jsonl


def test_graph_diagnostics_and_deterministic_order():
    graph = TaskGraph.from_dict({"schema_version": 1, "id": "g", "nodes": [
        {"id": "z"}, {"id": "b", "depends_on": ["z"]}, {"id": "a"},
    ]})
    assert graph.topological_order() == ("a", "z", "b")
    with pytest.raises(ValueError, match="missing dependencies.*missing"):
        TaskGraph.from_dict({"schema_version": 1, "id": "g", "nodes": [
            {"id": "a", "depends_on": ["missing"]},
        ]})
    with pytest.raises(ValueError, match="cycle"):
        TaskGraph.from_dict({"schema_version": 1, "id": "g", "nodes": [
            {"id": "a", "depends_on": ["b"]}, {"id": "b", "depends_on": ["a"]},
        ]})


def test_jsonl_diamond_failure_cancellation_and_concurrency_cap(tmp_path):
    events = [
        {"type": "graph", "graph": {"schema_version": 1, "id": "diamond", "nodes": [
            {"id": "root"}, {"id": "left", "depends_on": ["root"]},
            {"id": "right", "depends_on": ["root"]},
            {"id": "join", "depends_on": ["left", "right"]},
            {"id": "failed", "depends_on": ["root"]},
            {"id": "blocked", "depends_on": ["failed"]},
            {"id": "cancel", "depends_on": ["root"]},
            {"id": "cancel_blocked", "depends_on": ["cancel"]},
        ]}},
        {"type": "config", "max_concurrency": 2,
         "failure_policy": "continue_independent"},
        {"type": "result", "node_id": "failed", "state": "failed", "error": "boom"},
        {"type": "cancel", "node_id": "cancel"},
    ]
    path = tmp_path / "events.jsonl"
    path.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
    report = replay_jsonl(path)
    outcomes = {item["node_id"]: item["state"] for item in report["outcomes"]}
    assert outcomes == {"root": "succeeded", "left": "succeeded", "right": "succeeded",
                        "join": "succeeded", "failed": "failed", "blocked": "skipped",
                        "cancel": "cancelled", "cancel_blocked": "skipped"}
    assert "blocked" not in [item["node_id"] for item in report["scheduling"]
                              if item["decision"] == "dependencies_succeeded"]

    graph = TaskGraph.from_dict(events[0]["graph"])
    running = 0
    peak = 0

    async def runner(node):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        return node.node_id

    asyncio.run(ExecutionCoordinator(graph, runner, max_concurrency=2).run())
    assert peak <= 2
