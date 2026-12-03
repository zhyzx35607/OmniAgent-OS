# Shareable run review

Run the two-execution quickstart from the repository root. It writes a self-contained HTML
report to `run-review.html`.

```sh
PYTHONPATH=src python3 -m omniagent.run_review.quickstart
```

Add `--open` to open the report after it is written, or pass `--output review.html` to choose a
different destination. The quickstart executes two real `omniagent run` tasks with different
instructions, records each answer and elapsed time, and uses the public trace-graph API to build
completed trace bundles. The sample provider is offline. Token and cost measurements are omitted
because these sample runs do not record them.

Compare two existing run bundles with the CLI:

```sh
PYTHONPATH=src python3 -m omniagent.run_review compare RUN_A RUN_B --html review.html
PYTHONPATH=src python3 -m omniagent.run_review compare RUN_A RUN_B --html review.html --open
```

Each input can be a directory containing `run.json` or a direct path to that manifest. Its trace
must be completed trace-graph JSONL. The manifest can link the final answer and UTF-8 text
artifacts to event IDs in the trace. Those links jump to the contributing events in the report.
Elapsed time comes from the trace graph's monotonic timestamps. Token counts and cost appear only
when recorded in the manifest.

The manifest format is shown below.

```json
{
  "run_id": "run-a",
  "trace": "trace.jsonl",
  "final_answer": {"text": "The answer", "event_id": "evt_..."},
  "artifacts": [
    {"name": "summary.txt", "path": "artifacts/summary.txt", "event_id": "evt_..."}
  ],
  "measurements": {
    "input_tokens": 120,
    "output_tokens": 24,
    "total_tokens": 144,
    "cost_usd": 0.0003
  }
}
```

Trace and artifact paths are relative to the run directory and must stay within it. Every linked
event ID must exist in the completed trace. Supported measurements are `input_tokens`,
`output_tokens`, `total_tokens`, and `cost_usd`. Missing measurements appear as unavailable.
