"""Citation support, contradiction, and unsupported-claim checks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .retrieval import _tokens

CITATION_RE = re.compile(r"\[([\w.-]+)\]")


@dataclass(frozen=True)
class VerificationResult:
    score: float
    supported_claims: int
    contradicted_claims: int
    unsupported_claims: int
    hallucination: bool
    findings: tuple[dict[str, object], ...]


class CitationVerifier:
    """Verify sentence-level claims against cited evidence text."""

    def __init__(self, evidence: dict[str, str], *, support_threshold: float = 0.35) -> None:
        if not 0 < support_threshold <= 1:
            raise ValueError("support_threshold must be in (0, 1]")
        self.evidence = evidence
        self.support_threshold = support_threshold

    @staticmethod
    def _similarity(claim: str, evidence: str) -> float:
        claim_terms = set(_tokens(claim)) - {
            "the", "a", "an", "is", "are", "was", "were", "of", "to", "and"
        }
        evidence_terms = set(_tokens(evidence))
        return len(claim_terms & evidence_terms) / len(claim_terms) if claim_terms else 0.0

    def verify(self, output: str) -> VerificationResult:
        claims = [
            part.strip()
            for part in re.findall(r"[^.!?]+(?:[.!?]\s*\[[\w.-]+\])?", output)
            if part.strip()
        ]
        findings = []
        supported = contradicted = unsupported = 0
        for claim in claims:
            citation_ids = CITATION_RE.findall(claim)
            statement = CITATION_RE.sub("", claim).strip()
            cited = [(item, self.evidence[item]) for item in citation_ids if item in self.evidence]
            similarity = max((self._similarity(statement, text) for _, text in cited), default=0.0)
            contrary = any(
                self._similarity(statement, text) >= self.support_threshold
                and any(word in text.lower() for word in ("not", "never", "false", "denied"))
                and not any(
                    word in statement.lower() for word in ("not", "never", "false", "denied")
                )
                for _, text in cited
            )
            if contrary:
                status = "contradicted"
                contradicted += 1
            elif cited and similarity >= self.support_threshold:
                status = "supported"
                supported += 1
            else:
                status = "unsupported"
                unsupported += 1
            findings.append(
                {
                    "claim": statement,
                    "citations": citation_ids,
                    "status": status,
                    "support": round(similarity, 4),
                }
            )
        total = len(claims)
        score = (supported / total) if total else 1.0
        return VerificationResult(
            score,
            supported,
            contradicted,
            unsupported,
            bool(contradicted or unsupported),
            tuple(findings),
        )
