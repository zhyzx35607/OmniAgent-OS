"""Deterministic, self-contained broker demonstration."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
import tempfile
from pathlib import Path

from . import (
    ExecutionRequest,
    FilesystemCapability,
    LocalBackend,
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
    parser.add_argument("mode", choices=("demo", "resolve"))
    parser.add_argument("--workspace")
    parser.add_argument("--command", help="command line to resolve (shell-quoted syntax)")
    args = parser.parse_args()
    if args.mode == "demo":
        print(run_demo(args.workspace), end="")
        return
    if not args.workspace or not args.command:
        parser.error("resolve requires --workspace and --command")
    root = Path(args.workspace).resolve()
    broker = SandboxBroker(Policy(
        filesystem=(FilesystemCapability(str(root), read=True, write=True),),
        processes=(ProcessCapability(Path(sys.executable).name),),
        limits=ResourceLimits(),
    ))
    request = ExecutionRequest("dry-run", str(root), tuple(shlex.split(args.command)),
                               limits=ResourceLimits())
    print(json.dumps({"decision": broker.resolve(request).to_dict(),
                      "backend": LocalBackend.capabilities().__dict__}, sort_keys=True))


if __name__ == "__main__":
    main()
