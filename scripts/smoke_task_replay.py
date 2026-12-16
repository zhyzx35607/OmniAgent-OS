#!/usr/bin/env python3
"""Exercise saved workflow creation and full replay through the real CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "run-replay" / "workflow.json"
OVERRIDE = "The launch moves to 25 June."


def run_cli(environment: dict[str, str], *arguments: str) -> dict[str, Any]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise RuntimeError(
            f"CLI failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(prefix="task-replay-smoke-") as temporary:
        temporary_path = Path(temporary)
        runs = temporary_path / "runs"
        artifacts = temporary_path / "artifacts"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        source_summary = run_cli(
            environment,
            "run-replay",
            "create",
            "--workflow",
            str(WORKFLOW),
            *stores,
        )
        source_id = source_summary["run_id"]
        replay_summary = run_cli(
            environment,
            "run-replay",
            "replay",
            source_id,
            "--input",
            f"research={json.dumps(OVERRIDE)}",
            *stores,
        )
        replay_id = replay_summary["run_id"]

        source = run_cli(environment, "run-replay", "show", source_id, *stores)
        replay = run_cli(environment, "run-replay", "show", replay_id, *stores)
        comparison = run_cli(
            environment,
            "run-replay",
            "compare",
            source_id,
            replay_id,
            "--format",
            "json",
            *stores,
        )

        assert source_id != replay_id
        assert replay_summary["source_run_id"] == source_id
        assert source["status"] == replay["status"] == "succeeded"
        assert source["linked_runs"]["replay_run_ids"] == [replay_id]
        assert replay["linked_runs"]["source_run_id"] == source_id

        source_steps = {step["step_id"]: step for step in source["steps"]}
        replay_steps = {step["step_id"]: step for step in replay["steps"]}
        expected_source = "Launch update: The launch is scheduled for 18 June. [ready]"
        expected_replay = "Launch update: The launch moves to 25 June. [ready]"
        assert source_steps["publish"]["output"] == expected_source
        assert replay_steps["research"]["output"] == OVERRIDE
        assert replay_steps["publish"]["output"] == expected_replay

        assert comparison["left"]["status"] == comparison["right"]["status"] == "succeeded"
        assert comparison["final_result"]["changed"] is True
        assert comparison["final_result"]["left"]["outputs"]["publish"] == expected_source
        assert comparison["final_result"]["right"]["outputs"]["publish"] == expected_replay

    print("Passed: saved run replayed via CLI, linked, and produced the expected changed output.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Task replay smoke failed: {error}") from error
