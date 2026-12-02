import json

import pytest

from omniagent.dependency_analysis import DependencyGraph, DependencyKind
from omniagent.dependency_analysis.core import replay_lines


def test_cycle_witnesses_are_stable_and_track_incremental_updates():
    graph = DependencyGraph()
    graph.add_edge("b", "c")
    graph.add_edge("c", "b", DependencyKind.RESOURCE)
    graph.add_edge("solo", "solo", DependencyKind.TOOL)
    assert graph.cycle_witnesses() == [["b", "c", "b"], ["solo", "solo"]]
    graph.remove_edge("c", "b", DependencyKind.RESOURCE)
    assert graph.cycle_witnesses() == [["solo", "solo"]]


def test_jsonl_replay_reports_versioned_errors_and_bounded_graph():
    results = replay_lines([
        '{"version":1,"op":"add","source":"a","target":"b"}',
        '{"version":1,"op":"add","source":"b","target":"a"}',
        '{"version":2,"op":"diagnose"}',
        '{"version":1,"op":"add","source":"c","target":"a"}',
    ], max_nodes=2)
    assert json.loads(results[1])["cycles"] == [["a", "b", "a"]]
    assert json.loads(results[2])["error"] == "unsupported_version"
    assert json.loads(results[3])["error"] == "node_limit_exceeded"
    with pytest.raises(ValueError, match="node_limit_exceeded"):
        DependencyGraph(1, 1).add_edge("x", "y")
