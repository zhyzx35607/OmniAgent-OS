"""Run the JSONL scenarios and assert their machine-readable audit outcomes."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
fixture = root / "fixtures" / "scenarios.jsonl"
binary = Path(sys.argv[1]).resolve()
result = subprocess.run(
    [binary], input=fixture.read_text(), text=True, capture_output=True, check=True
)
records = [json.loads(line) for line in result.stdout.splitlines()]
expected = [
    ("fixture-allow-0001", "allow", "exited"),
    ("fixture-traversal-0002", "deny", "denied"),
    ("fixture-executable-0003", "deny", "denied"),
    ("fixture-timeout-0004", "allow", "timeout"),
    ("fixture-output-budget-0005", "allow", "exited"),
]
actual = [(r["run_id"], r["decision"], r["termination"]) for r in records]
assert actual == expected, actual
assert records[0]["stdout"] == "ok"
assert records[4]["stdout"] == "0123" and records[4]["stdout_truncated"]
assert all(len(r["stdout"].encode()) <= 32 for r in records)
assert all(len(r["stderr"].encode()) <= 32 for r in records)
assert all(r["policy_version"] == 1 for r in records)
print(json.dumps(records, sort_keys=True, separators=(",", ":")))
