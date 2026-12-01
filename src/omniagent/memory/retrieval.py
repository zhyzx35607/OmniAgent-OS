"""Dependency-free lexical/vector retrieval and reciprocal rank fusion."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)


@dataclass(frozen=True)
class RetrievalResult:
    id: str
    text: str
    score: float
    sources: tuple[str, ...]


def _tokens(text: str) -> list[str]:
    return [token.lower() for token in TOKEN_RE.findall(text)]


def _vector(text: str, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    for token, count in Counter(_tokens(text)).items():
        digest = hashlib.blake2b(token.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "little") % dimensions
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign * (1 + math.log(count))
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector] if norm else vector


def reciprocal_rank_fusion(
    rankings: Iterable[Iterable[str]], *, k: int = 60, weights: Iterable[float] | None = None
) -> list[tuple[str, float]]:
    if k <= 0:
        raise ValueError("k must be positive")
    ranked = [list(items) for items in rankings]
    ranking_weights = list(weights) if weights is not None else [1.0] * len(ranked)
    if len(ranking_weights) != len(ranked) or any(weight < 0 for weight in ranking_weights):
        raise ValueError("weights must be non-negative and match rankings")
    scores: dict[str, float] = {}
    for items, weight in zip(ranked, ranking_weights, strict=True):
        for rank, item in enumerate(items, start=1):
            scores[item] = scores.get(item, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda entry: (-entry[1], entry[0]))


class HybridRetriever:
    """BM25-style term scoring plus deterministic hashed-vector cosine search."""

    def __init__(self, documents: Iterable[tuple[str, str]] = (), *, dimensions: int = 256) -> None:
        if dimensions < 8:
            raise ValueError("dimensions must be at least 8")
        self.dimensions = dimensions
        self.documents: dict[str, str] = {}
        for doc_id, text in documents:
            self.add(doc_id, text)

    def add(self, doc_id: str, text: str) -> None:
        if not doc_id or doc_id in self.documents:
            raise ValueError("document id must be non-empty and unique")
        self.documents[doc_id] = text

    def search(self, query: str, *, limit: int = 10, rrf_k: int = 60) -> list[RetrievalResult]:
        if limit < 1:
            raise ValueError("limit must be positive")
        if not self.documents or not _tokens(query):
            return []
        query_terms = Counter(_tokens(query))
        docs = {key: Counter(_tokens(value)) for key, value in self.documents.items()}
        avg_len = sum(sum(doc.values()) for doc in docs.values()) / len(docs)
        lexical_scores = {}
        for doc_id, terms in docs.items():
            length = sum(terms.values())
            score = 0.0
            for term, frequency in query_terms.items():
                df = sum(term in item for item in docs.values())
                idf = math.log(1 + (len(docs) - df + 0.5) / (df + 0.5))
                denominator = frequency + 1.2 * (1 - 0.75 + 0.75 * length / max(avg_len, 1))
                score += idf * frequency * 2.2 / denominator
            lexical_scores[doc_id] = score
        lexical = sorted(self.documents, key=lambda key: (-lexical_scores[key], key))
        query_vector = _vector(query, self.dimensions)
        dense_scores = {
            key: sum(
                a * b
                for a, b in zip(query_vector, _vector(text, self.dimensions), strict=True)
            )
            for key, text in self.documents.items()
        }
        dense = sorted(self.documents, key=lambda key: (-dense_scores[key], key))
        fused = reciprocal_rank_fusion((lexical, dense), k=rrf_k)
        lexical_rank = {doc_id: rank for rank, doc_id in enumerate(lexical, 1)}
        dense_rank = {doc_id: rank for rank, doc_id in enumerate(dense, 1)}
        return [
            RetrievalResult(
                doc_id,
                self.documents[doc_id],
                score,
                ("bm25", "hashed_vector"),
            )
            for doc_id, score in fused[:limit]
            if lexical_rank[doc_id] and dense_rank[doc_id]
        ]
