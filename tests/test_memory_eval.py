import sqlite3

from omniagent.eval import EvalArena
from omniagent.eval.arena import compare_results
from omniagent.memory import (
    CitationVerifier,
    HybridRetriever,
    KnowledgeGraph,
    reciprocal_rank_fusion,
)


def test_graph_traversal_recalls_two_hop_entity(tmp_path):
    graph = KnowledgeGraph(tmp_path / "knowledge.sqlite")
    graph.add_entity("ada", "Ada")
    graph.add_entity("engine", "Analytical Engine")
    graph.add_entity("babbage", "Charles Babbage")
    graph.add_relation("ada", "engine", "wrote_program_for")
    graph.add_relation("engine", "babbage", "designed_by")
    assert [entity.id for entity, _ in graph.traverse("ada", max_hops=2)] == ["engine", "babbage"]
    graph.close()


def test_hybrid_search_and_rrf_promote_consensus():
    ranking = reciprocal_rank_fusion([["a", "b"], ["b", "a"]])
    assert ranking[0][0] == "a"  # stable id tie-break
    results = HybridRetriever(
        [("graph", "Ada Lovelace wrote the first analytical engine program"),
         ("other", "Weather report for tomorrow")]
    ).search("analytical engine program")
    assert results[0].id == "graph"
    assert results[0].sources == ("bm25", "hashed_vector")


def test_citation_verifier_marks_support_contradiction_and_hallucination():
    verifier = CitationVerifier(
        {"s1": "Ada Lovelace wrote the first program.", "s2": "The engine was not completed."}
    )
    result = verifier.verify(
        "Ada Lovelace wrote the first program. [s1] The engine was completed. [s2] "
        "Birds can fly. [missing]"
    )
    assert (result.supported_claims, result.contradicted_claims, result.unsupported_claims) == (
        1,
        1,
        1,
    )
    assert result.hallucination


def test_eval_metrics_and_regression_diff_are_deterministic():
    suite = {"name": "smoke", "scenarios": [
        {"id": "ok", "input": "alpha", "expected": "alpha", "expected_tools": ["lookup"]},
        {"id": "bad", "input": "beta", "expected": "missing"},
    ]}
    result = EvalArena(
        lambda scenario: {
            "output": scenario["input"],
            "tool_calls": ["lookup"],
            "input_tokens": 1,
            "output_tokens": 1,
        }
    ).run(suite, pass_k=2)
    baseline = {"suite": "old", "pass_at_k": 1.0, "tool_call_accuracy": 1.0,
                "input_tokens": 2, "output_tokens": 2, "latency_ms": 0,
                "scenarios": [{"id": "ok", "passed": True}, {"id": "bad", "passed": True}]}
    diff = compare_results(result, baseline)
    assert result["pass_at_k"] == 0.5
    assert result["tool_call_accuracy"] == 0.5
    assert diff["regressions"] == ["bad"]


def test_temporal_assertions_observation_validity_supersession_and_migration(tmp_path):
    path = tmp_path / "legacy.sqlite"
    legacy = sqlite3.connect(path)
    legacy.executescript(
        "CREATE TABLE entities (id TEXT PRIMARY KEY, label TEXT NOT NULL, "
        "properties TEXT NOT NULL);"
        "CREATE TABLE relations (source TEXT NOT NULL, target TEXT NOT NULL, "
        "predicate TEXT NOT NULL, properties TEXT NOT NULL, PRIMARY KEY(source,target,predicate));"
        "INSERT INTO entities VALUES ('person','Person','{}');"
        "INSERT INTO entities VALUES ('old','Old','{}');"
        "INSERT INTO relations VALUES ('person','old','lives_in','{}');"
    )
    legacy.commit()
    legacy.close()
    graph = KnowledgeGraph(path)
    graph.add_entity("new", "New")
    old = graph.assert_fact("person", "lives_in", "old", observed_at="2024-03-01",
                            valid_from="2024-01-01", valid_to="2024-12-31", source="email")
    new = graph.assert_fact("person", "lives_in", "new", observed_at="2024-06-01",
                            valid_from="2024-04-01", source="interview", supersedes=old.id)
    assert [fact.id for fact in graph.query_assertions(subject="person", as_of="2024-04-01",
                                                        observed_as_of="2024-04-01")] == [old.id]
    current = graph.query_assertions(subject="person", as_of="2024-04-01")
    assert [fact.id for fact in current] == [new.id]
    assert [fact.id for fact in graph.query_assertions(
        subject="person", interval=("2024-12-31", "2025-01-01"))] == [new.id]
    assert [fact.id for fact in graph.assertion_history("person")] == [old.id, new.id]
    graph.close()
    reopened = KnowledgeGraph(path)
    assert reopened.connection.execute("SELECT version FROM schema_version").fetchone()[0] == 1
    assert reopened.get_entity("person") is not None
    reopened.close()


def test_temporal_traversal_and_retrieval_filter_before_ranking():
    graph = KnowledgeGraph()
    graph.add_entity("a", "A")
    graph.add_entity("past", "Past")
    graph.add_entity("current", "Current")
    graph.assert_fact("a", "related", "past", observed_at="2020-01-01",
                      valid_from="2019-01-01", valid_to="2020-12-31")
    graph.assert_fact("a", "related", "current", observed_at="2022-01-01",
                      valid_from="2021-01-01")
    assert [entity.id for entity, _ in graph.traverse_temporal("a", as_of="2020-12-31")] == ["past"]
    retriever = HybridRetriever()
    retriever.add("old", "Paris is the capital of France", valid_to="2020-12-31",
                  observed_at="2019-01-01", source="archive")
    retriever.add("new", "Paris is the capital of France", valid_from="2021-01-01",
                  observed_at="2022-01-01", source="gazette")
    assert [item.id for item in retriever.search("capital France")] == ["new", "old"]
    result = retriever.search("capital France", as_of="2020-12-31")[0]
    assert (result.id, result.source, result.valid_to) == ("old", "archive", "2020-12-31")
    assert (
        retriever.search(
            "capital France", as_of="2020-12-31", observed_as_of="2018-01-01"
        )
        == []
    )
