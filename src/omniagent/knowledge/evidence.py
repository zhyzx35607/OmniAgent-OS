"""Deterministic, provenance-preserving evidence graph for recorded agent claims."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _stable_id(kind: str, *parts: str) -> str:
    encoded = json.dumps([kind, *parts], ensure_ascii=False, separators=(",", ":"))
    return f"{kind}:{hashlib.sha256(encoded.encode()).hexdigest()[:24]}"


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Claim:
    id: str
    text: str
    polarity: str


@dataclass(frozen=True)
class Evidence:
    id: str
    content: str
    source_ref: str
    tool_invocation: str | None
    run_id: str
    event_id: str


@dataclass(frozen=True)
class SourceReference:
    id: str
    uri: str
    kind: str


@dataclass(frozen=True)
class EvidenceEdge:
    id: str
    claim_id: str
    evidence_id: str
    relation: str


class EvidenceGraph:
    """SQLite graph with content-addressed nodes and retained event provenance."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS claims(id TEXT PRIMARY KEY, text TEXT NOT NULL,
                polarity TEXT NOT NULL CHECK(polarity IN ('asserted', 'positive', 'negative')));
            CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY, content TEXT NOT NULL,
                source_ref TEXT NOT NULL, tool_invocation TEXT, run_id TEXT NOT NULL,
                event_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS edges(id TEXT PRIMARY KEY, claim_id TEXT NOT NULL,
                evidence_id TEXT NOT NULL, relation TEXT NOT NULL
                CHECK(relation IN ('supports', 'refutes')),
                UNIQUE(claim_id, evidence_id, relation),
                FOREIGN KEY(claim_id) REFERENCES claims(id),
                FOREIGN KEY(evidence_id) REFERENCES evidence(id));
            CREATE TABLE IF NOT EXISTS provenance(evidence_id TEXT NOT NULL, run_id TEXT NOT NULL,
                event_id TEXT NOT NULL, PRIMARY KEY(evidence_id, run_id, event_id),
                FOREIGN KEY(evidence_id) REFERENCES evidence(id));
            CREATE TABLE IF NOT EXISTS invocations(
                evidence_id TEXT NOT NULL, invocation TEXT NOT NULL,
                PRIMARY KEY(evidence_id, invocation),
                FOREIGN KEY(evidence_id) REFERENCES evidence(id));
        """)
        self.db.commit()

    def ingest(self, run_id: str, events: list[Any]) -> dict[str, int]:
        """Ingest claim-bearing events idempotently, preserving every event reference."""
        added_claims = added_evidence = added_edges = 0
        with self.db:
            for event in events:
                payload = event.payload
                raw_claims = payload.get("claims", [])
                if "claim" in payload:
                    raw_claims = [*raw_claims, payload]
                for item in raw_claims:
                    text = str(item.get("claim", item.get("text", ""))).strip()
                    if not text:
                        continue
                    polarity = str(item.get("polarity", "support")).lower()
                    if polarity not in {"support", "refute"}:
                        raise ValueError(f"unsupported claim polarity: {polarity}")
                    claim_id = _stable_id("claim", text.casefold())
                    cursor = self.db.execute(
                        "INSERT OR IGNORE INTO claims VALUES (?, ?, ?)",
                        (claim_id, text, "asserted"),
                    )
                    added_claims += cursor.rowcount
                    evidence_items = item.get("evidence", [])
                    if isinstance(evidence_items, (str, dict)):
                        evidence_items = [evidence_items]
                    for evidence_item in evidence_items:
                        evidence = (
                            {"content": evidence_item}
                            if isinstance(evidence_item, str)
                            else evidence_item
                        )
                        content = str(evidence.get("content", evidence.get("text", ""))).strip()
                        source_ref = str(evidence.get("source_ref", evidence.get("source", "")))
                        tool = evidence.get("tool_invocation", evidence.get("tool"))
                        if not content:
                            content = text
                        evidence_id = _stable_id("evidence", content, source_ref, str(tool or ""))
                        cursor = self.db.execute(
                            "INSERT OR IGNORE INTO evidence VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                evidence_id,
                                content,
                                source_ref,
                                str(tool) if tool else None,
                                run_id,
                                str(event.sequence),
                            ),
                        )
                        added_evidence += cursor.rowcount
                        self.db.execute(
                            "INSERT OR IGNORE INTO provenance VALUES (?, ?, ?)",
                            (evidence_id, run_id, str(event.sequence)),
                        )
                        if tool:
                            self.db.execute(
                                "INSERT OR IGNORE INTO invocations VALUES (?, ?)",
                                (evidence_id, str(tool)),
                            )
                        relation = "supports" if polarity == "support" else "refutes"
                        edge_id = _stable_id("edge", claim_id, evidence_id, relation)
                        cursor = self.db.execute(
                            "INSERT OR IGNORE INTO edges VALUES (?, ?, ?, ?)",
                            (edge_id, claim_id, evidence_id, relation),
                        )
                        added_edges += cursor.rowcount
        return {"claims": added_claims, "evidence": added_evidence, "edges": added_edges}

    def claims_report(self) -> list[dict[str, Any]]:
        result = []
        for claim in self.db.execute("SELECT * FROM claims ORDER BY id"):
            edges = self.db.execute(
                "SELECT e.id AS edge_id,e.relation,v.* FROM edges e "
                "JOIN evidence v ON v.id=e.evidence_id "
                "WHERE e.claim_id=? ORDER BY e.id",
                (claim["id"],),
            )
            result.append(
                {
                    "id": claim["id"],
                    "text": claim["text"],
                    "polarity": claim["polarity"],
                    "evidence": [
                        {
                            "edge_id": row["edge_id"],
                            "relation": row["relation"],
                            "id": row["id"],
                            "content": row["content"],
                            "source_ref": row["source_ref"],
                            "tool_invocation": row["tool_invocation"],
                            "source": {
                                "id": _stable_id("source", row["source_ref"]),
                                "uri": row["source_ref"],
                                "kind": "artifact" if row["source_ref"] else "event",
                            },
                            "tool_invocations": [
                                value[0]
                                for value in self.db.execute(
                                    "SELECT invocation FROM invocations WHERE evidence_id=? "
                                    "ORDER BY invocation", (row["id"],)
                                )
                            ],
                            "provenance": [
                                dict(p)
                                for p in self.db.execute(
                                    "SELECT run_id,event_id FROM provenance WHERE evidence_id=? "
                                    "ORDER BY run_id,event_id",
                                    (row["id"],),
                                )
                            ],
                        }
                        for row in edges
                    ],
                }
            )
        return result

    def support(self, claim_id: str) -> dict[str, Any] | None:
        return next((claim for claim in self.claims_report() if claim["id"] == claim_id), None)

    def contradictions(self) -> list[dict[str, Any]]:
        claims = self.claims_report()
        found = []
        for claim in claims:
            supporting = [e for e in claim["evidence"] if e["relation"] == "supports"]
            refuting = [e for e in claim["evidence"] if e["relation"] == "refutes"]
            if supporting and refuting:
                found.append(
                    {
                        "claim_id": claim["id"],
                        "claim": claim["text"],
                        "support": supporting,
                        "refutation": refuting,
                    }
                )
        return found

    def explanation(self, claim_id: str, max_hops: int = 2) -> list[dict[str, Any]]:
        if max_hops < 1:
            raise ValueError("max_hops must be positive")
        claim = self.support(claim_id)
        if claim is None:
            return []
        return [
            {
                "claim_id": claim_id,
                "edge_id": evidence["edge_id"],
                "evidence_id": evidence["id"],
                "relation": evidence["relation"],
                "content": evidence["content"],
                "source_ref": evidence["source_ref"],
                "tool_invocations": evidence["tool_invocations"],
                "provenance": evidence["provenance"],
            }
            for evidence in claim["evidence"]
        ]

    def report(self) -> dict[str, Any]:
        return {"claims": self.claims_report(), "contradictions": self.contradictions()}

    def close(self) -> None:
        self.db.close()


__all__ = ["Claim", "Evidence", "EvidenceEdge", "EvidenceGraph", "SourceReference"]
