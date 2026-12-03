# Agent trace graph

Trace graph events use schema version 1. Each event has a stable ID derived from
its run ID, per-run sequence number, and event type. Wall-clock nanoseconds are
retained for audit; monotonic nanoseconds drive durations and critical paths.
Run and step lifecycle events, nested span parents, causal event links, tool
attempt numbers, terminal states, and structured failure provenance are
validated before graph queries run. Failed events carry a `failure` object with
non-empty `source` and `message` values.

The Rust crate provides durable, append-only storage:

```rust
use omniagent_trace_graph::{Store, TraceEvent};

let mut store = Store::open("traces", 8 * 1024 * 1024)?;
let event = TraceEvent::new("run-42", 0, "run_started", 1_700_000_000, 0);
store.append(&event)?;
let recovered = store.recover()?;
let first_events = store.scan_range("run-42", 0, 99, 100)?;
# Ok::<(), Box<dyn std::error::Error>>(())
```

The store writes `segment-<20-digit-index>.jsonl` files. Each line wraps one
event with a SHA-256 checksum over its compact canonical JSON. Appends are
synced before returning. Reopening a store keeps the valid prefix, truncates a
corrupt or incomplete tail, and removes later segments. A store path supports
one writer at a time; callers must serialize concurrent writers.

The Python package is `omniagent.trace_graph`. `TraceEvent.create(...)` derives
the same event ID as Rust, while `validate_trace(...)` checks event lifecycles,
span parents, causal links, and retries. The graph API exposes
`deterministic_topological_order`, `critical_path`, `fan_out`,
`failed_tool_attribution`, and `latency_decomposition`.

Install the package, then use the JSONL CLI:

```sh
omniagent-trace-graph ingest trace.jsonl --output canonical.jsonl
omniagent-trace-graph replay canonical.jsonl
omniagent-trace-graph summary canonical.jsonl
omniagent-trace-graph critical-path canonical.jsonl --run-id run-42
```

Input and query output are bounded. `--recover-tail` explicitly discards one
invalid final JSONL record after validating the remaining trace; corruption in
an earlier record remains an error.
