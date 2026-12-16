#!/usr/bin/env python3
"""Exercise task recipe import, preview, approval, and execution through the CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from omniagent.submission import open_artifact  # noqa: E402
from omniagent.trace import EventLedger  # noqa: E402


def _cli(
    environment: dict[str, str], *arguments: str, accepted_exit_codes: tuple[int, ...] = ()
) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode not in {0, *accepted_exit_codes}:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"command failed ({result.returncode}): {' '.join(command)}\n{detail}")
    return result.stdout.strip()


def _json_output(output: str) -> Any:
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"expected JSON from omniagent, got: {output[:300]}") from error


def main() -> int:
    environment = os.environ.copy()
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["OMNIAGENT_MODEL"] = "local-text"
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(ROOT / "src"), environment.get("PYTHONPATH")))
    )

    definition = ROOT / "examples/task_recipes/summarize-local-text.json"
    sample = (ROOT / "examples/task_recipes/example-report.txt").read_text(encoding="utf-8")
    replacement = (
        "Cedar Valley will open a community greenhouse on May 18. The $420,000 project "
        "includes accessible garden beds and free weekend workshops. Registration begins "
        "April 20, and the greenhouse can host 40 visitors at a time."
    )

    with tempfile.TemporaryDirectory(prefix="task-recipe-cli-smoke-") as temporary:
        work = Path(temporary)
        document = work / "replacement-report.txt"
        document.write_text(replacement + "\n", encoding="utf-8")
        store = work / "recipes"
        trace = work / "runs.sqlite"
        scheduler = work / "scheduler.jsonl"
        artifacts = work / "artifacts"

        imported = _json_output(
            _cli(environment, "recipe", "import", str(definition), "--store", str(store))
        )
        recipe_id = imported.get("id")
        if recipe_id != "summarize-local-text":
            raise RuntimeError(f"unexpected imported recipe: {imported}")

        library = _json_output(_cli(environment, "recipe", "list", "--store", str(store)))
        if not any(item.get("id") == recipe_id for item in library):
            raise RuntimeError("imported recipe is missing from the recipe library")

        preview = _cli(
            environment,
            "recipe",
            "preview",
            recipe_id,
            "--file",
            f"document={document}",
            "--store",
            str(store),
        )
        if replacement not in preview or sample in preview:
            raise RuntimeError("recipe preview did not substitute the selected text file")

        run_arguments = (
            "recipe",
            "run",
            recipe_id,
            "--file",
            f"document={document}",
            "--trace",
            str(trace),
            "--scheduler",
            str(scheduler),
            "--artifacts",
            str(artifacts),
            "--store",
            str(store),
        )
        pending = _json_output(
            _cli(environment, *run_arguments, accepted_exit_codes=(1,))
        )
        if pending.get("status") != "approval_required" or pending.get("artifacts"):
            raise RuntimeError(f"recipe did not stop at its approval gate: {pending}")

        result = _json_output(_cli(environment, *run_arguments, "--approve"))
        run_id = result.get("run_id")
        if result.get("status") != "completed" or not run_id:
            raise RuntimeError(f"approved recipe task did not complete: {result}")
        if run_id == pending.get("run_id"):
            raise RuntimeError("approved recipe launch reused the pending run identifier")
        if result.get("decision", {}).get("outcome") != "require_approval":
            raise RuntimeError("recipe launch did not preserve its approval decision")

        references = result.get("artifacts", [])
        if len(references) != 1 or not references[0].get("digest"):
            raise RuntimeError("completed recipe task did not publish its output artifact")
        artifact = open_artifact(
            references[0], artifacts, authorized_runs=[run_id]
        ).decode("utf-8")
        events = EventLedger(trace).events(run_id)
        completion = next((event for event in events if event.kind == "llm.completed"), None)
        if completion is None:
            raise RuntimeError("recipe execution is missing its model completion event")
        if completion.payload.get("provider") != "local-text":
            raise RuntimeError("recipe execution did not use the deterministic local provider")
        if replacement not in completion.payload.get("prompt", "") or sample in completion.payload.get(
            "prompt", ""
        ):
            raise RuntimeError("recipe execution used stale or incorrect file content")
        if artifact != completion.payload.get("output") or "Cedar Valley" not in artifact:
            raise RuntimeError("published artifact does not match the replacement file output")

        history = _json_output(
            _cli(environment, "recipe", "show", recipe_id, "--store", str(store))
        ).get("history", [])
        if len(history) != 1 or history[0].get("run_id") != run_id or history[0].get(
            "status"
        ) != "completed":
            raise RuntimeError(f"recipe run history is incorrect: {history}")

        scheduler_events = [
            json.loads(line) for line in scheduler.read_text(encoding="utf-8").splitlines()
        ]
        completed_ids = {
            event.get("data", {}).get("task_id")
            for event in scheduler_events
            if event.get("kind") == "task.completed"
        }
        if completed_ids != {run_id}:
            raise RuntimeError(f"scheduler did not record only the approved run: {completed_ids}")

        print(
            json.dumps(
                {
                    "ok": True,
                    "provider": completion.payload["provider"],
                    "recipe_id": recipe_id,
                    "run_id": run_id,
                    "approval": "required before dispatch and explicitly approved",
                    "artifact_digest": references[0]["digest"],
                },
                indent=2,
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"task recipe CLI smoke failed: {error}") from error
