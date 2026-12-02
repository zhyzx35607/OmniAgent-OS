from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omniagent.provenance_graph import Edge, Node, ProvenanceGraph


def multi_run_graph() -> ProvenanceGraph:
    run1 = Node.create("run", "run-a", "run")
    source = Node.create("input", "run-a", "source", {"sha256": "old"})
    call = Node.create("tool_invocation", "run-a", "call", {"tool": "summarize"})
    result = Node.create("output", "run-a", "result", {"value": "draft"})
    run2 = Node.create("run", "run-b", "run")
    derived = Node.create("output", "run-b", "derived", {"value": "report"})
    records = [
        run1,
        source,
        call,
        result,
        run2,
        derived,
        Edge.create("contains", "run-a", run1.node_id, call.node_id),
        Edge.create("consumes", "run-a", source.node_id, call.node_id),
        Edge.create("produces", "run-a", call.node_id, result.node_id),
        Edge.create("consumes", "run-b", result.node_id, derived.node_id),
    ]
    return ProvenanceGraph(records)


def test_stable_jsonl_merge_and_bounded_cycle_safe_queries() -> None:
    graph = multi_run_graph()
    loaded = ProvenanceGraph.from_jsonl(graph.export_jsonl())
    assert loaded.export_jsonl() == graph.export_jsonl()
    derived = next(node for node in graph.nodes() if node.key == "derived")
    result = next(node for node in graph.nodes() if node.key == "result")
    source = next(node for node in graph.nodes() if node.key == "source")
    assert [n.key for n in graph.lineage(derived.node_id, max_depth=1)] == ["result"]
    assert graph.lineage(derived.node_id, max_depth=0) == ()
    call = next(node for node in graph.nodes() if node.key == "call")
    assert graph.shortest_lineage(source.node_id, derived.node_id) == (
        source,
        call,
        result,
        derived,
    )
    cyclic = Edge.create("depends_on", "run-a", result.node_id, source.node_id)
    loaded.append(cyclic)
    assert len(loaded.lineage(derived.node_id, max_depth=20)) == 4
    assert loaded.merge(graph.records()) == len(graph.records())


def test_conflicts_invalid_types_and_cli_json(capsys, tmp_path) -> None:
    first = Node.create("input", "run-a", "same", {"value": 1})
    graph = ProvenanceGraph([first])
    with pytest.raises(ValueError, match="stable content identity"):
        graph.append(Node(first.node_id, "input", "run-a", "same", {"value": 2}))
    with pytest.raises(ValueError, match="unknown node_type"):
        Node.create("mystery", "run-a", "x")
    path = tmp_path / "graph.jsonl"
    path.write_text(graph.export_jsonl(), encoding="utf-8")
    from omniagent.provenance_graph.cli import main

    argv = sys.argv
    try:
        sys.argv = ["omniagent-provenance-graph", "query", str(path), "ancestors", first.node_id]
        main()
    finally:
        sys.argv = argv
    assert (
        capsys.readouterr().out
        == json.dumps(
            {"operation": "ancestors", "nodes": []}, sort_keys=True, separators=(",", ":")
        )
        + "\n"
    )


def test_cli_fixture_is_stable_bounded_and_reports_conflicts(tmp_path) -> None:
    fixture = "tests/data/provenance_graph_multirun.jsonl"
    base = [sys.executable, "-m", "omniagent.provenance_graph.cli"]
    environment = os.environ.copy()
    source_path = str(Path(__file__).resolve().parents[1] / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_path, environment.get("PYTHONPATH", "")) if part
    )
    first = subprocess.run(
        [*base, "ingest", fixture], check=True, capture_output=True, text=True, env=environment
    ).stdout
    second = subprocess.run(
        [*base, "ingest", fixture], check=True, capture_output=True, text=True, env=environment
    ).stdout
    assert first == second
    graph = ProvenanceGraph.from_jsonl(first)
    derived = next(node for node in graph.nodes() if node.key == "derived")
    result = next(node for node in graph.nodes() if node.key == "result")
    bounded = subprocess.run(
        [*base, "query", fixture, "ancestors", derived.node_id, "--max-depth", "1"],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    ).stdout
    assert json.loads(bounded) == {"operation": "ancestors", "nodes": [result.node_id]}

    invalid = tmp_path / "conflict.jsonl"
    record = json.loads(Path(fixture).read_text(encoding="utf-8").splitlines()[0])
    record["content"] = {"changed": True}
    invalid.write_text(json.dumps(record) + "\n", encoding="utf-8")
    failed = subprocess.run(
        [*base, "ingest", str(invalid)], capture_output=True, text=True, env=environment
    )
    assert failed.returncode == 2
    assert json.loads(failed.stderr) == {
        "error": "line 1: invalid node record: node_id does not match stable content identity"
    }
