"""Deterministic, self-contained broker demonstration."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from . import (
    ExecutionRequest,
    FilesystemCapability,
    NetworkCapability,
    Policy,
    ProcessCapability,
    ResourceLimits,
    SandboxBroker,
)


def run_demo(workspace: str | None = None) -> str:
    with tempfile.TemporaryDirectory(prefix="omniagent-broker-") as temporary:
        root = Path(workspace).resolve() if workspace else Path(temporary) / "workspace"
        root.mkdir(parents=True, exist_ok=True)
        policy = Policy(
            filesystem=(FilesystemCapability(str(root), read=True, write=True),),
            processes=(ProcessCapability(Path(sys.executable).name),),
            network=(NetworkCapability("https", "example.org", (443,)),),
            limits=ResourceLimits(wall_seconds=1, output_bytes=128),
        )
        broker = SandboxBroker(policy)
        broker.execute(ExecutionRequest(
            "demo-allow", str(root), (sys.executable, "-c", "print('broker-ok')"),
            limits=ResourceLimits(wall_seconds=1, output_bytes=128),
        ))
        broker.execute(ExecutionRequest(
            "demo-deny", str(root), (sys.executable, "-c", "pass"),
            network=("https://denied.example/",),
            limits=ResourceLimits(wall_seconds=1, output_bytes=128),
        ))
        return broker.decision_jsonl()


def main() -> None:
    parser = argparse.ArgumentParser(prog="omniagent-sandbox-broker")
    parser.add_argument("demo", choices=("demo",))
    parser.add_argument("--workspace")
    args = parser.parse_args()
    print(run_demo(args.workspace), end="")


if __name__ == "__main__":
    main()
