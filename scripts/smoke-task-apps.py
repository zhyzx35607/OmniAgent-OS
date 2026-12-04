#!/usr/bin/env python3
"""Exercise task-app creation and two approved, model-backed runs through the CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _cli(*arguments: str, env: dict[str, str]) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        if "HTTP Error 403: Forbidden" in detail:
            raise RuntimeError(
                "the configured model endpoint returned HTTP 403; check model access and retry"
            )
        raise RuntimeError(f"command failed ({result.returncode}): {detail}")
    return result.stdout.strip()


def _json_output(output: str) -> dict[str, Any]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"expected JSON from omniagent, got: {output[:300]}") from error
    if not isinstance(value, dict):
        raise RuntimeError("expected a JSON object from omniagent")
    return value


def _run(environment: dict[str, str], *arguments: str) -> dict[str, Any]:
    return _json_output(_cli(*arguments, env=environment))


def main() -> int:
    environment = os.environ.copy()
    provider = environment.get("OMNIAGENT_PROVIDER", "openai-chat")
    model = environment.get("OMNIAGENT_MODEL") or environment.get("OPENAI_MODEL") or "gpt-4o-mini"
    if provider in {"mock", "offline"}:
        raise SystemExit(
            "task-app smoke requires a real configured model; mock/offline is disabled"
        )
    if provider.startswith("openai-") and not environment.get("OPENAI_API_KEY"):
        raise SystemExit("task-app smoke requires OPENAI_API_KEY for a real model run")
    if provider == "anthropic" and not environment.get("ANTHROPIC_API_KEY"):
        raise SystemExit("task-app smoke requires ANTHROPIC_API_KEY for a real model run")
    if provider == "gemini" and not environment.get("GEMINI_API_KEY"):
        raise SystemExit("task-app smoke requires GEMINI_API_KEY for a real model run")

    source_document = (
        "Harbor Station will replace its diesel backup generator with a battery system "
        "by October. The project budget is $420,000. Facilities will test the backup "
        "system monthly, and the procurement team must select a supplier by June 15."
    )
    first_document = (
        "Pine Clinic will extend weekday hours until 8 p.m. starting May 1. The pilot "
        "will run for twelve weeks with two nurses per evening. The clinic will review "
        "wait times and staffing costs before deciding whether to keep the new hours."
    )
    second_document = (
        "The science museum will reopen its east wing on September 10 after a six-month "
        "renovation. The $2.4 million project adds an accessible entrance and a new "
        "climate gallery. School visits must be booked online beginning August 1."
    )

    python_path = str(ROOT / "src")
    if environment.get("PYTHONPATH"):
        python_path += os.pathsep + environment["PYTHONPATH"]
    environment["PYTHONPATH"] = python_path

    scratch = ROOT / ".test-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="task-app-smoke-", dir=scratch) as temporary:
        work = Path(temporary)
        trace = str(work / "runs.sqlite")
        scheduler = str(work / "scheduler.jsonl")
        artifacts = str(work / "artifacts")
        apps = str(work / "task-apps")

        source_prompt = "Summarize the supplied document:\n\n" + source_document
        source = _run(
            environment,
            "run",
            source_prompt,
            "--trace",
            trace,
            "--scheduler",
            scheduler,
            "--artifacts",
            artifacts,
            "--model",
            model,
        )
        source_run_id = source.get("run_id")
        if not source_run_id or source.get("status") != "completed" or not source.get("output"):
            raise RuntimeError(f"source task did not complete successfully: {source}")
        if source.get("provider") == "mock":
            raise RuntimeError("source task unexpectedly ran with the mock provider")

        created = _run(
            environment,
            "task-app",
            "create",
            "Document summary",
            "--run-id",
            str(source_run_id),
            "--trace",
            trace,
            "--store",
            apps,
            "--field",
            "document=" + source_document,
            "--label",
            "document=Document text",
            "--description",
            "Export check api_key=task-app-smoke-secret-sentinel",
        )
        app = created.get("app", {})
        app_id = app.get("id") or created.get("id") or created.get("app_id")
        if not app_id:
            raise RuntimeError(f"task app creation did not return an app id: {created}")

        library = json.loads(_cli("task-app", "list", "--store", apps, env=environment))
        if not any(item.get("id") == app_id for item in library):
            raise RuntimeError("task app is missing from the saved library")

        _run(
            environment,
            "task-app",
            "edit",
            str(app_id),
            "--label",
            "document=Document to summarize",
            "--default",
            "document=" + source_document,
            "--store",
            apps,
        )
        preview = _cli(
            "task-app",
            "preview",
            str(app_id),
            "--input",
            "document=" + first_document,
            "--store",
            apps,
            env=environment,
        )
        if first_document not in preview:
            raise RuntimeError("task-app preview did not render the supplied document")

        export_path = work / "task-app-definition.json"
        _cli(
            "task-app",
            "export",
            str(app_id),
            str(export_path),
            "--store",
            apps,
            env=environment,
        )
        exported_text = export_path.read_text(encoding="utf-8")
        exported_definition = json.loads(exported_text)
        if "task-app-smoke-secret-sentinel" in exported_text:
            raise RuntimeError("task app export retained the secret sentinel")
        if "history" in exported_definition:
            raise RuntimeError("task app export included run history")

        completed: list[dict[str, Any]] = []
        for document in (first_document, second_document):
            result = _run(
                environment,
                "task-app",
                "run",
                str(app_id),
                "--input",
                "document=" + document,
                "--trace",
                trace,
                "--scheduler",
                scheduler,
                "--artifacts",
                artifacts,
                "--store",
                apps,
                "--approve",
            )
            if result.get("status") != "completed" or not result.get("output"):
                raise RuntimeError(f"task-app run did not complete: {result}")
            if result.get("decision", {}).get("outcome") != "require_approval":
                raise RuntimeError("task-app run did not pass through the approval policy")
            if not result.get("artifacts"):
                raise RuntimeError("task-app run did not publish an output artifact")
            completed.append(result)

        run_ids = [item["run_id"] for item in completed]
        if len(set(run_ids + [str(source_run_id)])) != 3:
            raise RuntimeError("source and task-app submissions did not create distinct runs")
        scheduler_events = [
            json.loads(line) for line in Path(scheduler).read_text(encoding="utf-8").splitlines()
        ]
        scheduled_runs = {
            event["data"]["task_id"]
            for event in scheduler_events
            if event.get("kind") == "task.completed"
        }
        if not set(run_ids + [str(source_run_id)]).issubset(scheduled_runs):
            raise RuntimeError("one or more model runs did not complete through the scheduler")
        digests = [item["artifacts"][0]["digest"] for item in completed]
        if len(set(digests)) != 2:
            raise RuntimeError("different inputs did not produce distinct artifacts")

        history_output = _cli("task-app", "history", str(app_id), "--store", apps, env=environment)
        try:
            history = json.loads(history_output)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"expected JSON task-app history: {history_output[:300]}") from error
        if not isinstance(history, list):
            raise RuntimeError("task-app history did not return a list")
        history_ids = {entry.get("run_id") for entry in history}
        if not set(run_ids).issubset(history_ids):
            raise RuntimeError("task-app history is missing one or more completed runs")

        published = scratch / f"task-app-smoke-{source_run_id}"
        shutil.copytree(work, published)
        output_dir = published / "outputs"
        output_dir.mkdir()
        output_links = []
        for result in completed:
            output_path = output_dir / f"{result['run_id']}.txt"
            _cli(
                "task-app",
                "open",
                str(app_id),
                "--run-id",
                str(result["run_id"]),
                "--artifacts",
                str(published / "artifacts"),
                "--store",
                str(published / "task-apps"),
                "--output",
                str(output_path),
                env=environment,
            )
            if output_path.read_text(encoding="utf-8").strip() != result["output"].strip():
                raise RuntimeError(f"opened artifact differs from run output {result['run_id']}")
            output_links.append(str(output_path.resolve()))

        print(
            json.dumps(
                {
                    "ok": True,
                    "provider": source.get("provider"),
                    "model": source.get("model", model),
                    "source_run_id": source_run_id,
                    "app_id": app_id,
                    "runs": [
                        {
                            "run_id": item["run_id"],
                            "artifact": item["artifacts"][0],
                            "output_link": output_links[index],
                        }
                        for index, item in enumerate(completed)
                    ],
                    "workspace": str(published.resolve()),
                    "opened_outputs": len(completed),
                    "approval": "approved through existing capability policy",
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
        raise SystemExit(f"task-app smoke failed: {error}") from error
