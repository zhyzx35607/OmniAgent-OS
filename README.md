# OmniAgent-OS

Deterministic graph execution, capability-gated tools, a durable event ledger, and provider failover in a small Python package.

## Install

```sh
python -m pip install -e '.[dev]'
```

## Runtime

Nodes are Python callables that receive mutable state and a seeded `random.Random` instance. Each node can route to one or more successor nodes. The current runtime follows the first listed successor, which supports cyclic state machines with explicit termination in node behavior or a step limit. Pause results contain a serializable checkpoint suitable for persistence and resume.

```python
from omniagent import GraphRuntime, Node


def add(state, rng):
    state["count"] = state.get("count", 0) + 1
    return state


runtime = GraphRuntime([Node("add", add)], "add")
result = runtime.run(max_steps=1)
```

`EventLedger` stores structured events in SQLite and optionally mirrors them to JSONL. `ToolSandbox` checks capability grants and JSON-schema inputs before running a tool with a timeout. `LLMRouter` retries providers with exponential backoff and opens per-provider circuits after repeated failures. OpenAI Responses, OpenAI Chat Completions, Anthropic Messages, and Gemini generate-content adapters are available in `omniagent.providers`. Credentials are provided by the caller.

## CLI

```sh
omniagent run "Summarize the incident" --trace trace.sqlite
omniagent trace --store trace.sqlite
omniagent replay cli-run --store trace.sqlite
omniagent eval
```

The CLI uses an offline deterministic mock by default and requires no API credentials.

## Checks

```sh
ruff check .
pytest -q
```
