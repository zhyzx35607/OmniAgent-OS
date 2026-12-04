#!/usr/bin/env python3
"""Run a source task, save its reusable instructions, then execute them on a new file."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from omniagent.submission import open_artifact  # noqa: E402
from omniagent.task_recipes import TaskRecipe, TaskRecipeStore  # noqa: E402
from omniagent.trace import EventLedger  # noqa: E402


def _cli(
    environment: dict[str, str], *arguments: str, accepted_exit_codes: tuple[int, ...] = ()
) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "omniagent.cli", *arguments],
        cwd=ROOT,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode not in {0, *accepted_exit_codes}:
        detail = result.stderr.strip() or result.stdout.strip()
        if "HTTP Error 403: Forbidden" in detail:
            raise RuntimeError(
                "the configured model endpoint returned HTTP 403; check model access and retry"
            )
        if "HTTP Error 404: Not Found" in detail:
            raise RuntimeError(
                "the configured model endpoint returned HTTP 404; check that its URL and "
                "provider request path match"
            )
        raise RuntimeError(f"command failed ({result.returncode}): {detail}")
    return result.stdout.strip()


def _json_output(output: str) -> Any:
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"expected JSON from omniagent, got: {output[:300]}") from error


def _require_live_provider(environment: dict[str, str]) -> tuple[str, str]:
    provider = environment.get("OMNIAGENT_PROVIDER", "openai-responses").lower()
    if provider in {"mock", "offline"}:
        raise RuntimeError("recipe smoke requires a real configured model, not mock/offline")
    key_name = {
        "openai-chat": "OPENAI_API_KEY",
        "openai-responses": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }.get(provider)
    if key_name is None:
        raise RuntimeError(f"recipe smoke does not support provider {provider!r}")
    if not environment.get(key_name) and not environment.get("OMNIAGENT_API_KEY"):
        raise RuntimeError(
            f"recipe smoke requires {key_name} or OMNIAGENT_API_KEY for a live model"
        )
    base_url_name = {
        "openai-chat": "OPENAI_BASE_URL",
        "openai-responses": "OPENAI_BASE_URL",
        "anthropic": "ANTHROPIC_BASE_URL",
        "gemini": "GEMINI_BASE_URL",
    }[provider]
    endpoint = environment.get("OMNIAGENT_ENDPOINT") or environment.get(base_url_name)
    if endpoint:
        parsed_endpoint = urlsplit(endpoint)
        if parsed_endpoint.scheme not in {"http", "https"} or not parsed_endpoint.hostname:
            raise RuntimeError("configured model endpoint must be a complete HTTP or HTTPS URL")
    model = (
        environment.get("OMNIAGENT_MODEL")
        or environment.get("OPENAI_MODEL")
        or "gpt-4.1-mini"
    )
    return provider, model


def main() -> int:
    environment = os.environ.copy()
    provider, model = _require_live_provider(environment)
    environment["OMNIAGENT_PROVIDER"] = provider
    environment["OMNIAGENT_MODEL"] = model
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(ROOT / "src"), environment.get("PYTHONPATH")))
    )

    first_text = (
        "Redwood County will replace the West Ridge bridge deck in April. The $3.2 million "
        "project will close one lane for six weeks, preserve a pedestrian path, and add "
        "stormwater drains. The county will publish weekly traffic updates during construction."
    )
    second_text = (
        "The Blue Harbor observatory will open a public astronomy garden on November 12. "
        "The $640,000 project adds four accessible telescopes and evening lessons for "
        "local schools. Reservations begin October 1, and the garden can host 80 visitors "
        "at a time."
    )

    scratch = ROOT / ".test-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="task-recipes-smoke-", dir=scratch) as temporary:
        work = Path(temporary)
        first_file = work / "first-report.txt"
        second_file = work / "second-report.txt"
        first_file.write_text(first_text + "\n", encoding="utf-8")
        second_file.write_text(second_text + "\n", encoding="utf-8")
        trace = work / "runs.sqlite"
        scheduler = work / "scheduler.jsonl"
        artifacts = work / "artifacts"
        store_path = work / "recipes"
        store = TaskRecipeStore(store_path)

        instructions = (
            "Summarize the supplied text file in plain language. State its central point "
            "and include up to three key details.\n\nText file content:\n"
            + first_file.read_text(encoding="utf-8")
        )
        source = _json_output(
            _cli(
                environment,
                "run",
                instructions,
                "--trace",
                str(trace),
                "--scheduler",
                str(scheduler),
                "--artifacts",
                str(artifacts),
                "--provider",
                provider,
                "--model",
                model,
            )
        )
        source_run_id = source.get("run_id")
        if source.get("status") != "completed" or not source_run_id or not source.get("output"):
            raise RuntimeError(f"source task did not complete successfully: {source}")
        if source.get("provider") in {"mock", "offline"}:
            raise RuntimeError("source task unexpectedly used the mock provider")

        recipe = TaskRecipe.from_task(
            name="Summarize a local text file",
            instructions=instructions,
            fields=[
                {
                    "name": "document",
                    "source": first_file.read_text(encoding="utf-8"),
                    "label": "Text file",
                    "default": "",
                    "required": True,
                    "kind": "attachment",
                }
            ],
            description="Summarize a user-supplied UTF-8 text file.",
        )
        store.save(recipe)
        saved_definition = json.dumps(recipe.to_dict(), sort_keys=True)
        if first_text in saved_definition or "source_run_id" in recipe.to_dict():
            raise RuntimeError("saved recipe retained source input or execution state")

        library = _json_output(
            _cli(environment, "recipe", "list", "--store", str(store_path))
        )
        if not any(item.get("id") == recipe.id for item in library):
            raise RuntimeError("saved recipe is missing from the recipe library")

        preview = _cli(
            environment,
            "recipe",
            "preview",
            recipe.id,
            "--file",
            f"document={second_file}",
            "--store",
            str(store_path),
        )
        if second_text not in preview or first_text in preview:
            raise RuntimeError("recipe preview did not substitute the newly selected file")

        common_arguments = (
            "recipe",
            "run",
            recipe.id,
            "--file",
            f"document={second_file}",
            "--trace",
            str(trace),
            "--scheduler",
            str(scheduler),
            "--artifacts",
            str(artifacts),
            "--store",
            str(store_path),
        )
        approval = _json_output(
            _cli(environment, *common_arguments, accepted_exit_codes=(1,))
        )
        if approval.get("status") != "approval_required":
            raise RuntimeError(f"recipe bypassed the existing approval policy: {approval}")
        if approval.get("artifacts"):
            raise RuntimeError("approval-required recipe unexpectedly produced an artifact")

        result = _json_output(_cli(environment, *common_arguments, "--approve"))
        recipe_run_id = result.get("run_id")
        if result.get("status") != "completed" or not recipe_run_id or not result.get("output"):
            raise RuntimeError(f"recipe task did not complete successfully: {result}")
        if recipe_run_id == source_run_id or recipe_run_id == approval.get("run_id"):
            raise RuntimeError("recipe launch reused a prior execution identifier")
        if result.get("decision", {}).get("outcome") != "require_approval":
            raise RuntimeError("recipe launch did not preserve the existing approval decision")

        references = result.get("artifacts", [])
        if not references or not references[0].get("digest"):
            raise RuntimeError("recipe task did not publish an output artifact")
        source_references = source.get("artifacts", [])
        if not source_references or references[0]["digest"] == source_references[0].get("digest"):
            raise RuntimeError("recipe task did not publish a distinct artifact for the new file")
        artifact = open_artifact(
            references[0], artifacts, authorized_runs=[recipe_run_id]
        ).decode("utf-8")
        if artifact != result["output"]:
            raise RuntimeError("published artifact does not match the completed recipe output")

        events = EventLedger(trace).events(recipe_run_id)
        llm_completion = next((event for event in events if event.kind == "llm.completed"), None)
        if llm_completion is None or second_text not in llm_completion.payload.get("prompt", ""):
            raise RuntimeError("new recipe execution did not submit the second file to the model")
        if first_text in llm_completion.payload.get("prompt", ""):
            raise RuntimeError("new recipe execution retained the original file input")

        run_history = store.run_history(recipe.id)
        if not any(item.get("run_id") == recipe_run_id for item in run_history):
            raise RuntimeError("recipe history is missing the newly completed task")
        if any(
            "request" in item or "output" in item or "artifacts" in item
            for item in run_history
        ):
            raise RuntimeError("recipe history retained prior input or task output")

        completed_scheduler_tasks = set()
        for line in scheduler.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            if event.get("kind") == "task.completed":
                completed_scheduler_tasks.add(event.get("data", {}).get("task_id"))
        if not {source_run_id, recipe_run_id}.issubset(completed_scheduler_tasks):
            raise RuntimeError(
                "source and recipe tasks did not both complete through the scheduler"
            )
        if approval.get("run_id") in completed_scheduler_tasks:
            raise RuntimeError("approval-pending request was dispatched before approval")

        print(
            json.dumps(
                {
                    "ok": True,
                    "provider": source.get("provider"),
                    "model": source.get("model", model),
                    "source_run_id": source_run_id,
                    "recipe_id": recipe.id,
                    "recipe_run_id": recipe_run_id,
                    "artifact_digest": references[0]["digest"],
                    "approval": "required before dispatch and explicitly approved",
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
        raise SystemExit(f"task recipe smoke failed: {error}") from error
