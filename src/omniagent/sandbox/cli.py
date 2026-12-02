"""Offline capability-scoped sandbox fixtures."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..policy import NetworkCapability
from .executor import (
    ExecutionRequest,
    LocalExecutionBackend,
    SandboxPolicy,
)


def run_fixtures() -> list[dict[str, object]]:
    python = str(Path(sys.executable).resolve())
    policy = SandboxPolicy(
        allow_subprocess=True,
        allowed_executables=(python,),
        allowed_network=(NetworkCapability("example.invalid", (443,)),),
    )
    backend = LocalExecutionBackend()
    workspace = str(Path.cwd())
    fixtures = (
        ExecutionRequest((python, "-c", "print('fixture-ok')"), workspace,
                         run_id="fixture-allowed"),
        ExecutionRequest((python, "-c", "print('must-not-run')"), workspace,
                         run_id="fixture-denied",
                         network=(NetworkCapability("denied.invalid", (443,)),)),
    )
    return [backend.execute(request, policy).to_dict() for request in fixtures]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", action="store_true", help="run deterministic local fixtures")
    parser.parse_args()
    for result in run_fixtures():
        print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
