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

Runs use the configured provider (`OMNIAGENT_PROVIDER`, default `openai-chat`) and require
`OPENAI_API_KEY` for OpenAI. Set `OPENAI_BASE_URL` for a compatible endpoint and select a model with
`OPENAI_MODEL` or `OMNIAGENT_MODEL` (default `gpt-4o-mini`); `--provider` and `--model` can override
those choices for one run. Use `--offline` to explicitly select the deterministic mock.

## Compare completed runs

The folder-task workspace saves completed runs and their files. Start it with
`omniagent folder-tasks web`, then choose two runs in **Compare runs** to review their instructions,
outcomes, metrics, text diffs, and image previews. Notes and a preferred run are saved with the
comparison. Download either run's finished files from the comparison.

The CLI saves the same comparison and can export a self-contained HTML summary.

```sh
omniagent compare RUN_A RUN_B --data-dir .folder_tasks \
  --html comparison.html --prefer RUN_B --notes "Keep the clearer draft."
```

Two small agent-run tasks and their complete commands are in
[`examples/result_compare/README.md`](examples/result_compare/README.md).

## Reusable task apps

Create a small form from a completed run by replacing the parts of its original request that should
change next time. Each `--field` names an exact substring from that request; its default is the
original text. Labels and defaults can be edited after creation, and `preview` shows the request
that will be submitted.

```sh
omniagent run "Summarize this document: $DOCUMENT" --trace runs.sqlite \
  --scheduler scheduler.jsonl --artifacts artifacts
omniagent task-app create "Document summary" \
  --run-id <successful-run-id-from-run-output> --trace runs.sqlite \
  --field document="$DOCUMENT" \
  --label document="Document to summarize" \
  --default document="Paste a document here"
omniagent task-app list
omniagent task-app preview <app-id> --input document="$NEXT_DOCUMENT"
omniagent task-app run <app-id> --input document="$NEXT_DOCUMENT" \
  --trace runs.sqlite --scheduler scheduler.jsonl --artifacts artifacts --approve
omniagent task-app history <app-id>
omniagent task-app open <app-id> --run-id <new-run-id> --artifacts artifacts
```

Task apps keep their editable request template, named fields, defaults, and safe execution settings.
They do not export credentials or captured conversation history. Use `task-app edit` to change labels,
defaults, descriptions, or the template, or use `task-app export` and `task-app import` to edit and
move a definition as JSON. A policy that requires approval blocks submission until you repeat the
run with `--approve`.

Evaluation suites are JSON objects with a `name` and a non-empty `scenarios` array. Each scenario accepts `id`, `input`, `expected` (a required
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

## Answering task questions

When an agent needs a missing choice, it can pause its current folder task and add a question to
the task workspace. The run keeps its source and earlier work; submitting an answer continues the
same task. Start the workspace with `omniagent folder-tasks web --data-dir .folder_tasks` and open
`http://127.0.0.1:8765/folder-tasks` to see pending questions and their answer transcript.

The CLI can list or answer questions from the same data directory:

```sh
omniagent folder-tasks questions --data-dir .folder_tasks
omniagent folder-tasks answer QUESTION_ID "Spanish" --data-dir .folder_tasks
```

For a task started with `omniagent folder-tasks run`, the command prints its `.runtime` data
directory together with the answer command. Give the agent an instruction such as “Ask me which
output language to use before producing the result; do not choose one yourself” to request that
missing choice.

## Checks

```sh
ruff check .
pytest -q
```
