"""Deterministic smoke benchmark over the checked-in temporal evidence corpus."""

from omniagent.memory import HybridRetriever

CORPUS = [
    ("paris-old", "Paris is the capital of France", "1900-01-01", "2023-12-31", "2020-01-01"),
    ("paris-current", "Paris remains the capital of France", "2024-01-01", None, "2024-01-01"),
    ("rome", "Rome is the capital of Italy", "1900-01-01", None, "2022-01-01"),
]


def run() -> dict[str, list[str]]:
    retriever = HybridRetriever()
    for doc_id, text, start, end, observed in CORPUS:
        retriever.add(doc_id, text, valid_from=start, valid_to=end, observed_at=observed)
    query = "capital of France"
    return {
        "unconstrained": [item.id for item in retriever.search(query)],
        "as_of_2020": [item.id for item in retriever.search(query, as_of="2020-06-01")],
    }


if __name__ == "__main__":
    print(run())
