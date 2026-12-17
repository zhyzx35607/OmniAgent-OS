#!/usr/bin/env python3
"""Exercise recipe reruns, input overrides, history, and secret redaction."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SECRET_SENTINEL = "recipe-rerun-smoke-secret-sentinel"


def run_cli(
    environment: dict[str, str], workspace: Path, *arguments: str
) -> dict[str, Any]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=workspace,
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

    with tempfile.TemporaryDirectory(prefix="recipe-rerun-smoke-") as temporary:
        workspace = Path(temporary)
        store = workspace / "recipes"
        trace = workspace / "runs.sqlite"
        scheduler = workspace / "scheduler.jsonl"
        artifacts = workspace / "artifacts"
        definition = workspace / "recipe.json"
        original_file = workspace / "original.txt"
        replacement_file = workspace / "replacement.txt"
        definition.write_text(
            json.dumps(
                {
                    "version": 1,
                    "id": "recipe-rerun-smoke",
                    "name": "Local rerun smoke test",
                    "description": "Verify saved input reuse and overrides.",
                    "instruction_template": "Summarize for {{audience}}:\n{{document}}",
                    "fields": [
                        {"name": "audience", "label": "Audience", "required": True},
                        {
                            "name": "document",
                            "label": "Text file",
                            "required": True,
                            "kind": "attachment",
                        },
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        original_file.write_text("Original local source.", encoding="utf-8")
        replacement_file.write_text("Replacement local source.", encoding="utf-8")
        stores = ("--store", str(store))
        run_options = (
            *stores,
            "--trace",
            str(trace),
            "--scheduler",
            str(scheduler),
            "--artifacts",
            str(artifacts),
            "--offline",
            "--approve",
        )

        run_cli(environment, workspace, "recipe", "import", str(definition), *stores)
        original = run_cli(
            environment,
            workspace,
            "recipe",
            "run",
            "recipe-rerun-smoke",
            "--input",
            f"audience=finance api_key={SECRET_SENTINEL}",
            "--file",
            f"document={original_file}",
            *run_options,
        )
        if original.get("status") != "completed":
            raise RuntimeError(f"Original local run did not complete: {original}")

        before = run_cli(
            environment, workspace, "recipe", "show", "recipe-rerun-smoke", *stores
        )
        if len(before.get("history", [])) != 1:
            raise RuntimeError("The original run was not available through recipe show")

        rerun = run_cli(
            environment,
            workspace,
            "recipe",
            "rerun",
            "recipe-rerun-smoke",
            original["run_id"],
            "--input",
            "audience=engineering",
            "--file",
            f"document={replacement_file}",
            *run_options,
        )
        if rerun.get("status") != "completed":
            raise RuntimeError(f"Overridden local rerun did not complete: {rerun}")
        if rerun.get("run_id") == original["run_id"]:
            raise RuntimeError("Rerun reused the original run ID")
        if rerun.get("source_run_id") != original["run_id"]:
            raise RuntimeError("Rerun did not retain its source run ID")

        after = run_cli(
            environment, workspace, "recipe", "show", "recipe-rerun-smoke", *stores
        )
        records = {record["run_id"]: record for record in after.get("history", [])}
        if set(records) != {original["run_id"], rerun["run_id"]}:
            raise RuntimeError("History does not contain exactly the original and new runs")
        if records[original["run_id"]] != before["history"][0]:
            raise RuntimeError("The original history record changed during rerun")
        if records[original["run_id"]]["inputs"] != {
            "audience": "finance api_key=[redacted]",
            "document": "Original local source.",
        }:
            raise RuntimeError("The original input values were not retained and redacted")
        if records[rerun["run_id"]].get("source_run_id") != original["run_id"]:
            raise RuntimeError("The history entry does not link to the original run")
        if records[rerun["run_id"]]["inputs"] != {
            "audience": "engineering",
            "document": "Replacement local source.",
        }:
            raise RuntimeError("The rerun history does not contain the overridden inputs")
        if SECRET_SENTINEL in json.dumps(after, ensure_ascii=False):
            raise RuntimeError("Recipe history leaked the secret sentinel")

        print(
            "Recipe rerun smoke passed: source and new runs are queryable, "
            "overrides apply, and history is redacted."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
