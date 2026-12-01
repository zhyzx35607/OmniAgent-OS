import json

from omniagent.knowledge import EvidenceGraph
from omniagent.trace import Event


def test_ingestion_is_idempotent_and_reports_contradiction_paths(tmp_path):
    events = [
        Event(
            7,
            "run-a",
            "agent.claim",
            1.0,
            {
                "claim": "The service is healthy",
                "evidence": [
                    {"content": "HTTP 200", "source_ref": "tool://health", "tool": "healthcheck"}
                ],
            },
        ),
        Event(
            8,
            "run-a",
            "agent.claim",
            2.0,
            {
                "claim": "The service is healthy",
                "polarity": "refute",
                "evidence": [{"content": "timeout", "source_ref": "tool://probe"}],
            },
        ),
    ]
    graph = EvidenceGraph(tmp_path / "evidence.sqlite")
    assert graph.ingest("run-a", events) == {"claims": 1, "evidence": 2, "edges": 2}
    first = json.dumps(graph.report(), sort_keys=True, separators=(",", ":"))
    assert graph.ingest("run-a", events) == {"claims": 0, "evidence": 0, "edges": 0}
    assert json.dumps(graph.report(), sort_keys=True, separators=(",", ":")) == first
    report = graph.report()
    assert len(report["claims"]) == 1
    assert len(report["contradictions"]) == 1
    claim = report["claims"][0]
    assert {e["relation"] for e in claim["evidence"]} == {"supports", "refutes"}
    assert all(
        e["provenance"] == [{"run_id": "run-a", "event_id": str(i)}]
        for e, i in zip(claim["evidence"], ("7", "8"), strict=True)
    )
    paths = graph.explanation(claim["id"], max_hops=1)
    assert len(paths) == 2
    graph.close()
