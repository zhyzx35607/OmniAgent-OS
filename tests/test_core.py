import pytest

from omniagent.router import LLMRouter
from omniagent.runtime import GraphRuntime, Node
from omniagent.sandbox import PolicyDenied, Tool, ToolSandbox
from omniagent.trace import EventLedger


def test_cycle_checkpoint_resume_matches_continuous_run(tmp_path):
    def increment(state, rng):
        state["value"] = state.get("value", 0) + rng.randint(1, 4)
        return state

    nodes = [Node("step", increment, ["step"])]
    uninterrupted = GraphRuntime([Node("step", increment, ["step"])], "step").run(
        seed=19, max_steps=8
    )
    ledger = EventLedger(tmp_path / "trace.db", tmp_path / "trace.jsonl")
    runtime = GraphRuntime(nodes, "step", ledger=ledger)
    paused = runtime.run(seed=19, max_steps=8, pause_after=3)
    resumed = runtime.run(
        checkpoint=paused["checkpoint"], seed=19, max_steps=8, run_id=paused["run_id"]
    )
    assert resumed["state"] == uninterrupted["state"]
    events = ledger.events(paused["run_id"])
    assert len(events) == 9
    assert (
        runtime.replay(
            [
                {"kind": event.kind, "payload": event.payload}
                for event in events
                if event.kind == "node.completed"
            ],
            seed=19,
        )
        == []
    )


def test_sandbox_enforces_capability_schema_and_redacts_secrets():
    tool = Tool(
        "lookup",
        "data.read",
        {
            "type": "object",
            "required": ["key"],
            "properties": {"key": {"type": "string"}},
            "additionalProperties": False,
        },
        lambda args: {"value": "token-123"},
    )
    sandbox = ToolSandbox([tool], secrets=["token-123"])
    with pytest.raises(PolicyDenied):
        sandbox.execute("lookup", {"key": "x"}, capabilities=set())
    with pytest.raises(ValueError):
        sandbox.execute("lookup", {"extra": 3}, capabilities={"data.read"})
    assert sandbox.execute("lookup", {"key": "x"}, capabilities={"data.read"}) == {
        "value": "[REDACTED]"
    }


def test_ledger_replay_diff_and_failover(tmp_path):
    ledger = EventLedger(tmp_path / "events.db", tmp_path / "events.jsonl")
    ledger.append("a", "value", 1, {"x": 1})
    ledger.append("b", "value", 1, {"x": 2})
    assert ledger.diff("a", "b")[0]["left"]["payload"] == {"x": 1}

    class Broken:
        def generate(self, prompt, **options):
            raise OSError("offline")

    class Working:
        def generate(self, prompt, **options):
            return prompt + "!"

    router = LLMRouter({"primary": Broken(), "backup": Working()}, retries=0)
    assert router.generate("ok", order=["primary", "backup"]) == "ok!"
