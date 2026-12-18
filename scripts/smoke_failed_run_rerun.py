#!/usr/bin/env python3
"""Exercise rerunning a failed saved workflow from its CLI show action."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import venv
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {
    "schema_version": 1,
    "id": "smoke-failed-run-rerun",
    "objective": "Write a deterministic local output",
    "tasks": [
        {
            "id": "publish",
            "payload": {
                "operation": "write_file",
                "filename": "result.txt",
                "input": "The launch is scheduled for 18 June.",
            },
        }
    ],
}
CORRECTED_CONTENT = "The launch has moved to 25 June."


def run_command(
    environment: dict[str, str],
    working_directory: Path,
    command: list[str],
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=working_directory,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {shlex.join(command)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def run_cli(
    environment: dict[str, str], working_directory: Path, *arguments: str
) -> subprocess.CompletedProcess[str]:
    return run_command(
        environment,
        working_directory,
        ["omniagent", *arguments],
    )


def run_cli_json(
    environment: dict[str, str], working_directory: Path, *arguments: str
) -> dict[str, Any]:
    result = run_cli(environment, working_directory, *arguments)
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"CLI did not return a JSON object: {value!r}")
    return value


def parse_cli_json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {text!r}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"CLI did not return a JSON object: {value!r}")
    return value


def sanitize_cli_text(
    text: str,
    working_directory: Path,
    source_id: str,
    rerun_id: str | None = None,
) -> str:
    sanitized = text.replace(str(working_directory), "<TEMP>")
    sanitized = sanitized.replace(source_id, "<SOURCE_RUN_ID>")
    if rerun_id:
        sanitized = sanitized.replace(rerun_id, "<RERUN_RUN_ID>")
    return sanitized


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    environment["PIP_NO_INPUT"] = "1"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
    ):
        environment.pop(key, None)

    with tempfile.TemporaryDirectory(
        prefix="failed run rerun smoke-", dir=temporary_root
    ) as temporary:
        working_directory = Path(temporary)
        environment["PATH"] = os.pathsep.join(
            (str(working_directory / "isolated venv" / ("Scripts" if os.name == "nt" else "bin")),
             environment.get("PATH", ""))
        )
        virtual_environment = working_directory / "isolated venv"
        venv.EnvBuilder(with_pip=True).create(virtual_environment)
        venv_python = virtual_environment / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python"
        )
        run_command(
            environment,
            working_directory,
            [str(venv_python), "-m", "pip", "install", "--editable", str(ROOT)],
        )
        installed_cli = shutil.which("omniagent", path=environment["PATH"])
        if installed_cli is None:
            raise RuntimeError("Editable install did not provide the omniagent entry point")
        if virtual_environment.resolve() not in Path(installed_cli).resolve().parents:
            raise RuntimeError(
                f"omniagent entry point is outside the isolated venv: {installed_cli}"
            )

        workflow_path = working_directory / "workflow.json"
        workflow_path.write_text(
            json.dumps(WORKFLOW, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        runs = working_directory / "run records"
        artifacts = working_directory / "artifact store"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        output_blocker = working_directory / "workflow-output"
        output_blocker.write_text("block output directory", encoding="utf-8")
        source_summary = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        source_id = source_summary.get("run_id")
        if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{32}", source_id):
            raise RuntimeError(f"CLI returned an invalid source run ID: {source_id!r}")
        if source_summary.get("status") != "failed":
            raise RuntimeError(f"Output blocker did not fail the source run: {source_summary!r}")

        source_path = runs / f"{source_id}.json"
        if not source_path.is_file():
            raise RuntimeError(f"Source run record was not saved: {source_path}")
        source_bytes_before_rerun = source_path.read_bytes()
        source_record = json.loads(source_bytes_before_rerun)
        if source_record.get("kind") != "original" or source_record.get("source_run_id"):
            raise RuntimeError(f"Unexpected source run provenance: {source_record!r}")
        if source_record.get("status") != "failed":
            raise RuntimeError(f"Source record is not failed: {source_record!r}")
        saved_workflow_input = (
            source_record.get("workflow", {}).get("tasks", [{}])[0]
            .get("payload", {})
            .get("input")
        )
        original_content = WORKFLOW["tasks"][0]["payload"]["input"]
        if saved_workflow_input != original_content:
            raise RuntimeError(
                f"Source run did not preserve its workflow input: {saved_workflow_input!r}"
            )
        failed_step = source_record.get("steps", {}).get("publish", {})
        if failed_step.get("status") != "failed":
            raise RuntimeError(f"Publish step did not fail: {failed_step!r}")

        # Simulate an older saved record without its input artifact and a
        # credential-bearing error supplied by an upstream executor. The CLI
        # must still show enough workflow context to plan a corrected rerun,
        # while redacting credentials from the failure details.
        failed_step.pop("input_ref", None)
        source_record["outcomes"]["outcomes"][0]["error"] = (
            "request failed with api_key=smoke-api-secret and "
            "Bearer smoke-bearer-secret"
        )
        source_path.write_text(
            json.dumps(source_record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        source_bytes_before_rerun = source_path.read_bytes()

        source_result = run_cli(
            environment,
            working_directory,
            "run-replay",
            "show",
            source_id,
            *stores,
        )
        source = parse_cli_json(source_result.stdout)
        if source.get("status") != "failed":
            raise RuntimeError("CLI did not show the failed source run")
        if source.get("steps", [{}])[0].get("status") != "failed":
            raise RuntimeError("CLI did not show the failed publish step")
        source_step = source["steps"][0]
        if source_step.get("input") is not None or source_step.get("input_artifact") is not None:
            raise RuntimeError("CLI did not tolerate the missing saved input artifact")
        safe_error = "request failed with api_key=[redacted] and Bearer [redacted]"
        if source_step.get("error") != safe_error:
            raise RuntimeError("CLI did not redact credentials in the failed step detail")
        if (
            "smoke-api-secret" in source_result.stdout
            or "smoke-bearer-secret" in source_result.stdout
        ):
            raise RuntimeError("CLI show output exposed credential values")
        if "[redacted]" not in source_result.stdout:
            raise RuntimeError("CLI show output did not expose the redacted error detail")

        plan = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "plan",
            source_id,
            *stores,
        )
        planned_inputs = plan.get("inputs", [])
        if planned_inputs != [
            {
                "step_id": "publish",
                "value": WORKFLOW["tasks"][0]["payload"]["input"],
                "source": "configured",
            }
        ]:
            raise RuntimeError("CLI plan did not recover the configured input")

        launch = source.get("replay_action", {}).get("launch")
        if not isinstance(launch, str):
            raise RuntimeError(f"CLI show did not return a launch command: {source!r}")
        launch_parts = shlex.split(launch)
        expected_launch = [
            "omniagent",
            "run-replay",
            "rerun",
            source_id,
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
        ]
        if launch_parts != expected_launch:
            raise RuntimeError(f"Unexpected show launch command: {launch!r}")
        if "--input" in launch_parts:
            raise RuntimeError("Show launch unexpectedly requires an explicit input override")

        output_blocker.unlink()
        rerun_command = [
            *launch_parts,
            "--input",
            f"publish={json.dumps(CORRECTED_CONTENT, ensure_ascii=False)}",
        ]
        rerun_result = run_command(
            environment,
            working_directory,
            rerun_command,
        )
        if (
            "smoke-api-secret" in rerun_result.stdout
            or "smoke-bearer-secret" in rerun_result.stdout
        ):
            raise RuntimeError("Rerun CLI output exposed credential values")
        rerun_records = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in runs.glob("*.json")
            if path.name != source_path.name
        ]
        linked_records = [
            record for record in rerun_records if record.get("source_run_id") == source_id
        ]
        if len(linked_records) != 1:
            raise RuntimeError(
                f"Expected exactly one rerun linked to {source_id}: {linked_records!r}"
            )
        rerun_record = linked_records[0]
        rerun_id = rerun_record.get("run_id")
        if not isinstance(rerun_id, str) or not re.fullmatch(r"[a-f0-9]{32}", rerun_id):
            raise RuntimeError(f"CLI returned an invalid rerun ID: {rerun_id!r}")
        if rerun_id == source_id:
            raise RuntimeError("Rerun reused the source run ID")
        if rerun_record.get("kind") != "replay" or rerun_record.get("status") != "succeeded":
            raise RuntimeError(f"Unexpected rerun record: {rerun_record!r}")
        if rerun_record.get("source_run_id") != source_id:
            raise RuntimeError(f"Rerun record is not linked to its source: {rerun_record!r}")
        if rerun_record.get("input_overrides") != {"publish": CORRECTED_CONTENT}:
            raise RuntimeError(f"Rerun did not save the corrected input: {rerun_record!r}")
        saved_rerun_input = (
            rerun_record.get("workflow", {}).get("tasks", [{}])[0]
            .get("payload", {})
            .get("input")
        )
        if saved_rerun_input != CORRECTED_CONTENT:
            raise RuntimeError(f"Rerun workflow input was not corrected: {rerun_record!r}")

        rerun = run_cli_json(
            environment,
            working_directory,
            "run-replay",
            "show",
            rerun_id,
            *stores,
        )
        if source_path.read_bytes() != source_bytes_before_rerun:
            raise RuntimeError("Rerun modified the source run record")
        if rerun.get("status") != "succeeded" or rerun.get("source_run_id") != source_id:
            raise RuntimeError(f"CLI did not show the successful linked rerun: {rerun!r}")
        if rerun.get("linked_runs", {}).get("source_run_id") != source_id:
            raise RuntimeError(f"Rerun detail does not link to its source: {rerun!r}")
        rerun_steps = {step["step_id"]: step for step in rerun.get("steps", [])}
        publish = rerun_steps.get("publish", {})
        if publish.get("status") != "succeeded":
            raise RuntimeError(f"Publish did not succeed in the rerun: {publish!r}")

        output_path = working_directory / "workflow-output" / rerun_id / "result.txt"
        if not output_path.is_file():
            raise RuntimeError(f"Rerun output file was not created: {output_path}")
        actual_content = output_path.read_text(encoding="utf-8")
        if actual_content != CORRECTED_CONTENT:
            raise RuntimeError(f"Rerun output content differed: {actual_content!r}")
        if publish.get("output", {}).get("content") != CORRECTED_CONTENT:
            raise RuntimeError(f"CLI did not show the expected rerun output: {publish!r}")
        if rerun.get("已生成成果路径") != [str(output_path)]:
            raise RuntimeError(f"CLI did not show the rerun output path: {rerun!r}")
        if not rerun_result.stdout.strip():
            raise RuntimeError("Rerun command returned no summary")

        sanitized_command = sanitize_cli_text(
            shlex.join(rerun_command), working_directory, source_id, rerun_id
        )
        print("Rerun CLI execution (sanitized):")
        print(f"  command: {sanitized_command}")
        print(f"  exit code: {rerun_result.returncode}")
        print("  stdout:")
        for line in rerun_result.stdout.rstrip().splitlines():
            print(
                "    "
                + sanitize_cli_text(line, working_directory, source_id, rerun_id)
            )
        if rerun_result.stderr.strip():
            print("  stderr:")
            for line in rerun_result.stderr.rstrip().splitlines():
                print(
                    "    "
                    + sanitize_cli_text(line, working_directory, source_id, rerun_id)
                )

        print("Source run <SOURCE_RUN_ID>: status=failed, publish=failed")
        print(f"  failure detail: {source_step['error']}")
        print(
            "Rerun run <RERUN_RUN_ID>: status=succeeded, source=<SOURCE_RUN_ID>, "
            "output="
            f"{sanitize_cli_text(str(output_path), working_directory, source_id, rerun_id)}, "
            f"content={actual_content!r}"
        )

    print(
        "Passed: show launch reran a failed run with a corrected input override "
        "into a distinct linked run with expected output."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Failed run rerun smoke failed: {error}") from error
