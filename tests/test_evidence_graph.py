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
    assert [path["provenance"][0]["event_id"] for path in paths] == ["7", "8"]
    assert all(path["source"]["id"].startswith("source:") for path in claim["evidence"])
    graph.close()


def test_duplicate_evidence_retains_each_run_and_invocation(tmp_path):
    graph = EvidenceGraph(tmp_path / "evidence.sqlite")
    evidence = [{"content": "40% free", "source_ref": "artifact://disk", "tool": "df"}]
    first = Event(
        11, "run-a", "agent.claim", 1.0, {"claim": "disk has space", "evidence": evidence}
    )
    second = Event(
        3, "run-b", "agent.claim", 2.0, {"claim": "disk has space", "evidence": evidence}
    )
    graph.ingest("run-a", [first])
    graph.ingest("run-b", [second])
    evidence = graph.report()["claims"][0]["evidence"][0]
    assert evidence["provenance"] == [
        {"run_id": "run-a", "event_id": "11"}, {"run_id": "run-b", "event_id": "3"}
    ]
    assert evidence["tool_invocations"] == ["df"]
    graph.close()
