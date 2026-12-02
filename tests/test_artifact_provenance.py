"""Behavioral coverage for content-addressed agent artifact lineage."""

import json

import pytest

from omniagent.artifact_provenance import Artifact, ArtifactGraph, Edge, GraphBuilder


def test_replay_is_stable_and_input_mutation_identifies_descendants(tmp_path):
    events = [
        {"kind": "input", "run_id": "run-1", "key": "source", "content": {"name": "prompt"},
         "payload": "original"},
        {"kind": "task", "run_id": "run-1", "key": "task"},
    ]
    builder = GraphBuilder()
    source = builder.ingest(events[0])
    task = builder.ingest(events[1])
    call = builder.add("tool_call", "run-1", "call", parents=(source.artifact_id, task.artifact_id))
    output = builder.add("output", "run-1", "output", {"format": "text"}, payload=b"result",
                         parents=(call.artifact_id,))
    first = builder.graph.export_jsonl()
    replay = GraphBuilder()
    for event in events:
        replay.ingest(event)
    replay_call = replay.add("tool_call", "run-1", "call", parents=(source.artifact_id,
                                                                       task.artifact_id))
    replay.add("output", "run-1", "output", {"format": "text"}, payload=b"result",
               parents=(replay_call.artifact_id,))
    assert replay.graph.export_jsonl() == first
    assert builder.graph.verify()["valid"]
    report = builder.graph.verify({source.artifact_id: b"mutated"})
    assert report["altered"] == [source.artifact_id]
    assert report["affected_descendants"] == [call.artifact_id, output.artifact_id]


def test_graph_rejects_missing_parent_cycle_and_identity_mismatch():
    source = Artifact.create("input", "run", "source")
    child = Artifact.create("output", "run", "child")
    with pytest.raises(ValueError, match="missing parent"):
        ArtifactGraph((child,), (Edge.create("derives_from", source.artifact_id,
                                              child.artifact_id),))
    builder = GraphBuilder()
    builder.add("input", "run", "source")
    builder.add("output", "run", "child", parents=(source.artifact_id,))
    with pytest.raises(ValueError, match="stable content identity"):
        Artifact("0" * 64, "input", "run", "source", {})


def test_invalid_payload_does_not_partially_add_artifact():
    graph = ArtifactGraph()
    artifact = Artifact.create("input", "run", "source")
    with pytest.raises(ValueError, match="payload digest"):
        graph.add_artifact(artifact, b"payload")
    assert graph.artifacts == {}
    assert graph.edges == {}

    builder = GraphBuilder()
    with pytest.raises(ValueError, match="payload must be a string or bytes"):
        builder.ingest({"kind": "input", "run_id": "run", "key": "source", "payload": 1})


def test_task_event_relations_and_declared_input_digest_are_verified():
    builder = GraphBuilder()
    source = builder.ingest({"kind": "input", "run_id": "r", "key": "source",
                             "payload": "source"})
    task = builder.ingest({"kind": "task", "run_id": "r", "key": "task",
                           "inputs": ["source"]})
    output = builder.add("output", "r", "output", parents=(task.artifact_id,))
    assert builder.graph.lineage(output.artifact_id) == (task, source)
    assert builder.graph.verify({source.artifact_id: b"tampered"})["affected_descendants"] == [
        task.artifact_id, output.artifact_id
    ]
    with pytest.raises(ValueError, match="referenced artifact"):
        GraphBuilder().ingest({"kind": "task", "run_id": "r", "key": "task",
                               "inputs": ["missing"]})


def test_graph_builder_enforces_bounds_and_does_not_mutate_on_failure():
    builder = GraphBuilder(max_nodes=1)
    artifact = builder.add("input", "r", "one")
    with pytest.raises(ValueError, match="maximum graph node"):
        builder.add("output", "r", "two")
    assert tuple(builder.graph.artifacts) == (artifact.artifact_id,)


def test_jsonl_cli_emits_stable_graph(tmp_path, capsys):
    from omniagent.artifact_provenance.cli import main

    path = tmp_path / "events.jsonl"
    path.write_text(json.dumps({"kind": "input", "run_id": "r", "key": "i",
                               "payload": "abc"}) + "\n", encoding="utf-8")
    assert main([str(path)]) == 0
    one = capsys.readouterr().out
    assert main([str(path)]) == 0
    assert capsys.readouterr().out == one
