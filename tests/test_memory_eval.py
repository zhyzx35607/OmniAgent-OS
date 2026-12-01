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
