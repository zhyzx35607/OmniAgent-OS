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
omniagent distributed demo --store distributed.sqlite
omniagent sandbox demo
omniagent approval-inbox demo --store approvals.json
omniagent approval-inbox list --store approvals.json
omniagent approval-inbox show ITEM_ID --store approvals.json
omniagent approval-inbox approve ITEM_ID --store approvals.json
omniagent approval-inbox smoke --store approval-smoke.json
omniagent eval run --suite examples/suite.json --format markdown
omniagent eval run --suite examples/suite.json --baseline examples/baseline.json --format json
omniagent knowledge ingest incident-42 --trace-store trace.sqlite --store evidence.sqlite
omniagent knowledge claims --store evidence.sqlite
omniagent knowledge contradictions --store evidence.sqlite
```

The CLI uses an offline deterministic mock by default and requires no API credentials. Evaluation suites are JSON
objects with a `name` and a non-empty `scenarios` array. Each scenario accepts `id`, `input`, `expected` (a required
substring, list of substrings, or object values), and optional `expected_tools`. Agent responses are evaluated by
`EvalArena` and may include `output`, `tool_calls`, `input_tokens`, and `output_tokens`. Pass@k is the fraction of
scenarios with at least one successful attempt. Reports include tool-call accuracy, token totals, latency, and
scenario-level regression details against an optional baseline.

`omniagent.memory` provides a SQLite knowledge graph with bounded breadth-first multi-hop traversal, BM25-style
lexical plus deterministic hashed-vector retrieval fused with reciprocal rank fusion, and sentence-level citation
verification. `CitationVerifier` reports supported, contradicted, and unsupported claims; verification is a lexical
evidence heuristic and should be calibrated for a specific corpus.

`omniagent distributed demo` runs a local fault-injection scenario. A worker is killed during a leased task, a new
coordinator reconstructs state from the SQLite event log, and another worker completes the task. Assignments,
heartbeats, lease expiry, cancellation, and results use protocol version 1 messages. Committed results are
transactionally keyed by task idempotency key, so replay and stale worker responses cannot add a second result.

`omniagent approval-inbox demo` creates a pending launch-brief change and prints a current-versus-proposed diff.
Use `list`, `show`, `approve`, `reject`, or `request-changes` to review it; decisions and resumed execution are
recorded in the originating run ledger beside the JSON inbox. `smoke` runs the complete local proposal, approval,
and selective-resume flow and checks that the downstream publish artifact uses the approved draft.

## Checks

```sh
ruff check .
pytest -q
```
