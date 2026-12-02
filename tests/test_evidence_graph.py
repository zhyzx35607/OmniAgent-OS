import json
import os
import subprocess
import sys
from pathlib import Path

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


def test_cli_ingests_recorded_run_and_emits_machine_readable_reports(tmp_path):
    from omniagent.trace import EventLedger

    trace_store = tmp_path / "trace.sqlite"
    ledger = EventLedger(trace_store)
    ledger.append(
        "run-1", "agent.claim", 1.0,
        {"claim": "cache is warm", "evidence": [{"content": "hit ratio 99%"}]},
    )
    ledger.append(
        "run-1", "agent.claim", 2.0,
        {"claim": "cache is warm", "polarity": "refute",
         "evidence": [{"content": "cold start observed"}]},
    )
    evidence_store = tmp_path / "evidence.sqlite"

    def invoke(*args):
        return subprocess.run(
            [sys.executable, "-m", "omniagent.cli", "knowledge", *args],
            check=True, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
        )

    ingest = invoke("ingest", "run-1", "--trace-store", str(trace_store),
                    "--store", str(evidence_store))
    assert json.loads(ingest.stdout)["ingested"] == {"claims": 1, "edges": 2, "evidence": 2}
    claims = json.loads(invoke("claims", "--store", str(evidence_store)).stdout)
    contradictions = json.loads(
        invoke("contradictions", "--store", str(evidence_store)).stdout
    )
    assert len(claims) == 1
    assert claims[0]["text"] == "cache is warm"
    assert {item["relation"] for item in claims[0]["evidence"]} == {"supports", "refutes"}
    assert len(contradictions) == 1
    assert contradictions[0]["claim_id"] == claims[0]["id"]
