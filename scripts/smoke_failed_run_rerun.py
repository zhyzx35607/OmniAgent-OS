#!/usr/bin/env python3
"""Exercise a saved failed run and its CLI-generated rerun command."""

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
API_SECRET = "smoke-api-secret"
BEARER_SECRET = "smoke-bearer-secret"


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
        timeout=300,
    )
    if result.returncode:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {shlex.join(command)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def run_cli_command(
    environment: dict[str, str],
    working_directory: Path,
    command_text: str,
    command_log: list[dict[str, Any]],
) -> subprocess.CompletedProcess[str]:
    command = shlex.split(command_text)
    result = subprocess.run(
        command,
        cwd=working_directory,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    command_log.append({"command": command_text, "result": result})
    if result.returncode:
        raise RuntimeError(
            f"CLI command failed ({result.returncode}): {command_text}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def run_cli(
    environment: dict[str, str],
    working_directory: Path,
    command_log: list[dict[str, Any]],
    *arguments: str,
) -> subprocess.CompletedProcess[str]:
    command_text = shlex.join(["omniagent", *arguments])
    return run_cli_command(
        environment, working_directory, command_text, command_log
    )


def run_cli_json(
    environment: dict[str, str],
    working_directory: Path,
    command_log: list[dict[str, Any]],
    *arguments: str,
) -> dict[str, Any]:
    result = run_cli(
        environment, working_directory, command_log, *arguments
    )
    try:
        value = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("CLI returned non-JSON output") from error
    if not isinstance(value, dict):
        raise RuntimeError("CLI did not return a JSON object")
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
    sanitized = sanitized.replace(API_SECRET, "[redacted]")
    sanitized = sanitized.replace(BEARER_SECRET, "[redacted]")
    sanitized = re.sub(
        r"(?i)([\"']?\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|"
        r"client[_-]?secret|secret|password|token)\b[\"']?\s*[=:]\s*[\"']?)"
        r"([^\"'\s,;]+)",
        r"\1[redacted]",
        sanitized,
    )
    sanitized = re.sub(
        r"(?i)\bBearer\s+[^\s,;]+", "Bearer [redacted]", sanitized
    )
    return sanitized


def print_command_log(
    command_log: list[dict[str, Any]],
    working_directory: Path,
    source_id: str,
    rerun_id: str,
) -> None:
    for index, entry in enumerate(command_log, start=1):
        result = entry["result"]
        command = sanitize_cli_text(
            entry["command"], working_directory, source_id, rerun_id
        )
        print(f"CLI command {index}:")
        print(f"  command: {command}")
        print(f"  exit code: {result.returncode}")
        for label, output in (("stdout", result.stdout), ("stderr", result.stderr)):
            if not output:
                continue
            print(f"  {label}:")
            safe_output = sanitize_cli_text(
                output, working_directory, source_id, rerun_id
            )
            for line in safe_output.rstrip("\n").splitlines():
                print(f"    {line}")


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    environment["PIP_NO_INPUT"] = "1"
    for key in tuple(environment):
        if any(marker in key.upper() for marker in ("API_KEY", "TOKEN", "SECRET")):
            environment.pop(key, None)

    with tempfile.TemporaryDirectory(
        prefix="failed run rerun smoke-", dir=temporary_root
    ) as temporary:
        working_directory = Path(temporary)
        virtual_environment = working_directory / "isolated venv"
        venv.EnvBuilder(with_pip=True).create(virtual_environment)
        venv_bin = virtual_environment / (
            "Scripts" if os.name == "nt" else "bin"
        )
        environment["PATH"] = os.pathsep.join(
            (str(venv_bin), environment.get("PATH", ""))
        )
        venv_python = venv_bin / ("python.exe" if os.name == "nt" else "python")
        run_command(
            environment,
            working_directory,
            [str(venv_python), "-m", "pip", "install", "--editable", str(ROOT)],
        )
        installed_cli = shutil.which("omniagent", path=environment["PATH"])
        if installed_cli is None:
            raise RuntimeError("Editable install did not provide the omniagent entry point")
        if virtual_environment.resolve() not in Path(installed_cli).resolve().parents:
            raise RuntimeError("omniagent entry point is outside the isolated venv")

        command_log: list[dict[str, Any]] = []
        workflow_directory = working_directory / "workflow definitions"
        workflow_directory.mkdir()
        workflow_path = workflow_directory / "launch workflow.json"
        workflow_path.write_text(
            json.dumps(WORKFLOW, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        runs = working_directory / "run records"
        artifacts = working_directory / "artifact store"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        # The first failure is produced by the CLI's normal workflow executor.
        output_blocker = working_directory / "workflow-output"
        output_blocker.write_text("block output directory", encoding="utf-8")
        source_summary = run_cli_json(
            environment,
            working_directory,
            command_log,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        source_id = source_summary.get("run_id")
        if not isinstance(source_id, str) or not re.fullmatch(r"[a-f0-9]{32}", source_id):
            raise RuntimeError("CLI returned an invalid source run ID")
        if source_summary.get("status") != "failed":
            raise RuntimeError("The output blocker did not fail the source run")

        source_path = runs / f"{source_id}.json"
        if not source_path.is_file():
            raise RuntimeError("CLI did not save the failed source run")
        source_record = json.loads(source_path.read_text(encoding="utf-8"))
        if source_record.get("kind") != "original" or source_record.get("source_run_id"):
            raise RuntimeError("Source run has unexpected provenance")
        if source_record.get("status") != "failed":
            raise RuntimeError("Saved source run is not failed")
        saved_input = (
            source_record.get("workflow", {}).get("tasks", [{}])[0]
            .get("payload", {})
            .get("input")
        )
        original_content = WORKFLOW["tasks"][0]["payload"]["input"]
        if saved_input != original_content:
            raise RuntimeError("Saved source run did not preserve its configured input")
        if source_record.get("steps", {}).get("publish", {}).get("status") != "failed":
            raise RuntimeError("The publish task was not saved as failed")

        source_bytes_before_rerun = source_path.read_bytes()
        source_result = run_cli(
            environment,
            working_directory,
            command_log,
            "run-replay",
            "show",
            source_id,
            *stores,
        )
        source = json.loads(source_result.stdout)
        if source.get("status") != "failed":
            raise RuntimeError("CLI show did not report the failed source run")
        source_steps = {
            step.get("step_id"): step for step in source.get("steps", [])
        }
        failed_publish = source_steps.get("publish", {})
        if failed_publish.get("status") != "failed":
            raise RuntimeError("CLI show did not report the failed publish task")
        if not isinstance(failed_publish.get("error"), str) or not failed_publish["error"]:
            raise RuntimeError("CLI show did not include the failure detail")
        if not any(
            failure.get("步骤ID") == "publish"
            and failure.get("状态") == "失败"
            for failure in source.get("失败步骤", [])
        ):
            raise RuntimeError("CLI show did not include publish in its failure summary")

        plan = run_cli_json(
            environment,
            working_directory,
            command_log,
            "run-replay",
            "plan",
            source_id,
            *stores,
        )
        expected_plan_input = {
            "step_id": "publish",
            "value": original_content,
            "source": "configured",
        }
        if plan.get("inputs") != [expected_plan_input]:
            raise RuntimeError("CLI plan did not show the configured source input")

        launch = source.get("replay_action", {}).get("launch")
        if not isinstance(launch, str):
            raise RuntimeError("CLI show did not return a rerun command")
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
            raise RuntimeError("CLI show returned an unexpected rerun command")

        # Add the corrected input to the exact command supplied by `show`, then
        # execute that printed command through the isolated venv's PATH.
        input_override = f"publish={json.dumps(CORRECTED_CONTENT, ensure_ascii=False)}"
        rerun_command = shlex.join([*launch_parts, "--input", input_override])
        if shlex.split(rerun_command) != [*expected_launch, "--input", input_override]:
            raise RuntimeError("Printed rerun command did not preserve its arguments")
        output_blocker.unlink()
        print("Executing rerun command:")
        print(rerun_command)
        rerun_result = run_cli_command(
            environment, working_directory, rerun_command, command_log
        )
        if not rerun_result.stdout.strip():
            raise RuntimeError("Rerun command returned no summary")
        if "新运行状态：成功（succeeded）" not in rerun_result.stdout:
            raise RuntimeError("Printed rerun command did not report success")

        rerun_records = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in runs.glob("*.json")
            if path.name != source_path.name
        ]
        linked_records = [
            record for record in rerun_records
            if record.get("source_run_id") == source_id
        ]
        if len(linked_records) != 1:
            raise RuntimeError("Expected exactly one CLI-created linked rerun")
        rerun_record = linked_records[0]
        rerun_id = rerun_record.get("run_id")
        if not isinstance(rerun_id, str) or not re.fullmatch(r"[a-f0-9]{32}", rerun_id):
            raise RuntimeError("CLI returned an invalid rerun run ID")
        if rerun_id == source_id:
            raise RuntimeError("Rerun reused the source run ID")
        if rerun_record.get("kind") != "replay" or rerun_record.get("status") != "succeeded":
            raise RuntimeError("CLI did not save a successful replay run")
        if rerun_record.get("input_overrides") != {"publish": CORRECTED_CONTENT}:
            raise RuntimeError("CLI did not save the corrected input override")

        rerun = run_cli_json(
            environment,
            working_directory,
            command_log,
            "run-replay",
            "show",
            rerun_id,
            *stores,
        )
        if source_path.read_bytes() != source_bytes_before_rerun:
            raise RuntimeError("Rerunning modified the source run record")
        if rerun.get("status") != "succeeded" or rerun.get("source_run_id") != source_id:
            raise RuntimeError("CLI show did not report a successful linked rerun")
        if rerun.get("linked_runs", {}).get("source_run_id") != source_id:
            raise RuntimeError("Rerun details did not link to the source run")
        rerun_steps = {
            step.get("step_id"): step for step in rerun.get("steps", [])
        }
        publish = rerun_steps.get("publish", {})
        if publish.get("status") != "succeeded":
            raise RuntimeError("CLI show did not report the successful publish task")
        input_details = publish.get("input")
        if not isinstance(input_details, dict):
            raise RuntimeError("Successful task input details were not preserved")
        input_payload = input_details.get("payload")
        if (
            not isinstance(input_payload, dict)
            or input_payload.get("input") != CORRECTED_CONTENT
            or not publish.get("input_artifact")
        ):
            raise RuntimeError("Successful task input details were not preserved")
        expected_output = {
            "filename": "result.txt",
            "path": str(working_directory / "workflow-output" / rerun_id / "result.txt"),
            "content": CORRECTED_CONTENT,
        }
        if publish.get("output") != expected_output or not publish.get("output_artifact"):
            raise RuntimeError("Successful task output details were not preserved")

        output_path = Path(expected_output["path"])
        if not output_path.is_file():
            raise RuntimeError("Rerun did not create the expected output file")
        actual_content = output_path.read_text(encoding="utf-8")
        if actual_content != CORRECTED_CONTENT:
            raise RuntimeError("Rerun output file did not contain the corrected input")
        if rerun.get("已生成成果路径") != [str(output_path)]:
            raise RuntimeError("CLI show did not report the generated output path")

        # Supplemental compatibility checks for a historical record whose
        # input artifact is absent and whose saved error contains credentials.
        legacy_runs = working_directory / "legacy run records"
        legacy_runs.mkdir()
        legacy_stores = ("--runs", str(legacy_runs), "--artifacts", str(artifacts))
        legacy_record = json.loads(source_path.read_text(encoding="utf-8"))
        legacy_record["steps"]["publish"].pop("input_ref", None)
        legacy_record["outcomes"]["outcomes"][0]["error"] = (
            f"request failed with api_key={API_SECRET} and Bearer {BEARER_SECRET}"
        )
        (legacy_runs / source_path.name).write_text(
            json.dumps(legacy_record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        legacy_show_result = run_cli(
            environment,
            working_directory,
            command_log,
            "run-replay",
            "show",
            source_id,
            *legacy_stores,
        )
        legacy_show = json.loads(legacy_show_result.stdout)
        legacy_step = {
            step.get("step_id"): step for step in legacy_show.get("steps", [])
        }.get("publish", {})
        safe_error = "request failed with api_key=[redacted] and Bearer [redacted]"
        if legacy_step.get("input") is not None or legacy_step.get("input_artifact") is not None:
            raise RuntimeError("CLI show did not tolerate the missing saved input artifact")
        if legacy_step.get("error") != safe_error:
            raise RuntimeError("CLI show did not redact the legacy failure detail")
        if API_SECRET in legacy_show_result.stdout or BEARER_SECRET in legacy_show_result.stdout:
            raise RuntimeError("CLI show exposed a credential value")
        if "[redacted]" not in legacy_show_result.stdout:
            raise RuntimeError("CLI show did not display the redacted failure detail")

        legacy_plan = run_cli_json(
            environment,
            working_directory,
            command_log,
            "run-replay",
            "plan",
            source_id,
            *legacy_stores,
        )
        if legacy_plan.get("inputs") != [expected_plan_input]:
            raise RuntimeError("CLI plan did not recover input from the saved workflow")
        if source_path.read_bytes() != source_bytes_before_rerun:
            raise RuntimeError("Compatibility checks modified the source run record")

        print_command_log(command_log, working_directory, source_id, rerun_id)
        print(
            "Passed: the CLI created and inspected a failed run, then executed its "
            "printed rerun command with corrected input. The rerun succeeded with "
            "linked run and successful task details, and legacy missing-input and "
            "credential-redaction checks passed. The original run record remained "
            "byte-for-byte unchanged."
        )

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"Failed run rerun smoke failed: {error}") from error
