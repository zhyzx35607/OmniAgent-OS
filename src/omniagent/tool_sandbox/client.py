"""Attach immutable run identity and policy provenance to sandbox requests."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SandboxInvocation:
    run_id: str
    policy: dict[str, Any]
    executable: str
    args: tuple[str, ...]
    cwd: str
    destinations: tuple[str, ...] = ()

    def request(self) -> dict[str, Any]:
        """Return the wire request with policy provenance embedded."""
        if not self.run_id or self.policy.get("run_id") != self.run_id:
            raise ValueError("run_id must match the policy run_id")
        return {
            "policy": self.policy,
            "executable": self.executable,
            "args": list(self.args),
            "cwd": self.cwd,
            "destinations": list(self.destinations),
        }


def invoke(invocation: SandboxInvocation, binary: str | Path) -> dict[str, Any]:
    """Execute exactly one JSON request and return its structured audit record."""
    completed = subprocess.run(
        [str(binary)],
        input=json.dumps(invocation.request(), sort_keys=True) + "\n",
        text=True,
        capture_output=True,
        check=False,
        timeout=(invocation.policy["limits"]["timeout_ms"] / 1000) + 10,
    )
    if completed.returncode != 0 or not completed.stdout:
        raise RuntimeError("sandbox boundary failed before producing an audit record")
    record = json.loads(completed.stdout)
    if record.get("run_id") != invocation.run_id:
        raise RuntimeError("sandbox audit record run_id mismatch")
    return record
