import sqlite3

from omniagent.artifacts import LineageIndex, LineageRecord


def test_branching_queries_are_bounded_deterministic_and_non_destructive(tmp_path):
    path = tmp_path / "lineage.sqlite"
    index = LineageIndex(path)
    for key, parents, run in [("root", (), "r1"), ("b", ("root",), "r2"),
                              ("a", ("root",), "r3"), ("leaf", ("a", "b"), "r4")]:
        index.record(LineageRecord(key, parents, run, {"op": "derive"}))
    before = sqlite3.connect(path).execute("select count(*) from lineage").fetchone()[0]
    assert index.traverse("leaf")["artifacts"] == ["a", "b", "root"]
    assert index.traverse("root", direction="descendants")["artifacts"] == ["a", "b", "leaf"]
    assert index.traverse("root", direction="descendants", max_depth=1)["truncated"]
    plan = index.plan_invalidation(["a"])
    assert plan["paths"]["leaf"] == ["a", "leaf"]
    assert plan["deletes_data"] is False
    assert sqlite3.connect(path).execute("select count(*) from lineage").fetchone()[0] == before
