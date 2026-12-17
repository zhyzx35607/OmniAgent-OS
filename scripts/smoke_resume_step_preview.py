#!/usr/bin/env python3
"""通过真实 CLI 验证失败工作流恢复预览及随后续跑。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PREPARE_STEP = "准备内容"
WRITE_STEP = "写入报告"
FINISH_STEP = "完成"
PREPARED_TEXT = "已准备的内容"
FILE_NAME = "报告.txt"
COMPLETION_SUFFIX = " [已完成]"


def _tree_snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def run_cli(
    environment: dict[str, str],
    workspace: Path,
    *arguments: str,
    captured_output: list[str] | None = None,
    parse_json: bool = True,
) -> Any:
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
    if captured_output is not None:
        captured_output.append(result.stdout + result.stderr)
    if not parse_json:
        return result.stdout
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI returned non-JSON output: {result.stdout!r}") from error


def _steps_by_id(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["step_id"]: step for step in run.get("steps", [])}


def _outcomes_by_id(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        outcome["task_id"]: outcome
        for outcome in record.get("outcomes", {}).get("outcomes", [])
    }


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(
        prefix="resume-step-preview-smoke-", dir=temporary_root
    ) as temporary:
        workspace = Path(temporary)
        workflow_path = workspace / "workflow.json"
        runs = workspace / "runs"
        artifacts = workspace / "artifacts"
        workflow = {
            "schema_version": 1,
            "id": "resume-step-preview-smoke",
            "tasks": [
                {
                    "id": PREPARE_STEP,
                    "payload": {"operation": "copy", "input": PREPARED_TEXT},
                },
                {
                    "id": WRITE_STEP,
                    "depends_on": [PREPARE_STEP],
                    "payload": {"operation": "write_file", "filename": FILE_NAME},
                },
                {
                    "id": FINISH_STEP,
                    "depends_on": [WRITE_STEP],
                    "payload": {
                        "operation": "append",
                        "suffix": COMPLETION_SUFFIX,
                    },
                },
            ],
        }
        workflow_path.write_text(
            json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))

        resume_help = run_cli(
            environment,
            workspace,
            "run-replay",
            "resume",
            "--help",
            parse_json=False,
        )
        required_help_lines = {
            '  omniagent run-replay resume "$RUN_ID" --preview',
            '  omniagent run-replay resume "$RUN_ID"',
        }
        missing_help_lines = required_help_lines - set(resume_help.splitlines())
        if missing_help_lines or "--runs" not in resume_help:
            raise RuntimeError(
                "Resume help omitted the preview/resume examples or store options: "
                f"{sorted(missing_help_lines)!r}\n{resume_help}"
            )

        blocker = workspace / "workflow-output"
        blocker.write_text("temporarily blocks workflow output", encoding="utf-8")
        created = run_cli(
            environment,
            workspace,
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        )
        run_id = created["run_id"]
        record_path = runs / f"{run_id}.json"
        record_before = json.loads(record_path.read_text(encoding="utf-8"))
        detail_before = run_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )
        initial_steps = _steps_by_id(detail_before)

        if created.get("status") != "failed" or detail_before.get("status") != "failed":
            raise RuntimeError("The blocked workflow did not persist a failed run")
        for step_id, expected_status in (
            (PREPARE_STEP, "succeeded"),
            (WRITE_STEP, "failed"),
            (FINISH_STEP, "skipped"),
        ):
            if initial_steps.get(step_id, {}).get("status") != expected_status:
                raise RuntimeError(
                    f"Unexpected initial status for {step_id}: "
                    f"{initial_steps.get(step_id, {}).get('status')!r}"
                )
        if not record_before["steps"][PREPARE_STEP].get("output_ref"):
            raise RuntimeError("The successful prepare step did not persist its output")

        record_bytes_before = record_path.read_bytes()
        runs_before = _tree_snapshot(runs)
        artifacts_before = _tree_snapshot(artifacts)
        preview_output: list[str] = []
        preview = run_cli(
            environment,
            workspace,
            "run-replay",
            "resume",
            run_id,
            "--preview",
            *stores,
            captured_output=preview_output,
            parse_json=False,
        )

        shown_failures = detail_before.get("失败步骤", [])
        expected_reason = next(
            (
                step.get("错误")
                for step in shown_failures
                if step.get("步骤ID") == WRITE_STEP
            ),
            None,
        )
        if not expected_reason:
            raise RuntimeError("Preview did not report the persisted failure reason")
        preview_lines = set(preview.splitlines())
        required_preview_lines = {
            f"续跑计划预览（只读）：运行 {run_id}",
            "原运行状态：失败",
            "失败步骤（续跑时将重试）：",
            f"  - {WRITE_STEP}：{expected_reason}",
            "待执行步骤（失败步骤及其下游）——正式续跑时将重新执行：",
            f"  - {WRITE_STEP}",
            f"  - {FINISH_STEP}",
            "复用的成功步骤（不会重新执行）：",
            f"  - {PREPARE_STEP}",
            "原记录中已跳过步骤（历史状态）：",
            f"  - {FINISH_STEP}",
        }
        missing_preview_lines = required_preview_lines - preview_lines
        if missing_preview_lines:
            raise RuntimeError(
                "Preview omitted expected plan details: "
                f"{sorted(missing_preview_lines)!r}\n{preview}"
            )
        if record_path.read_bytes() != record_bytes_before:
            raise RuntimeError("Preview modified the saved run record")
        if _tree_snapshot(runs) != runs_before:
            raise RuntimeError("Preview changed files in the runs store")
        if _tree_snapshot(artifacts) != artifacts_before:
            raise RuntimeError("Preview changed files in the artifacts store")
        detail_after_preview = run_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )
        if detail_after_preview != detail_before:
            raise RuntimeError("Preview changed the saved run detail")

        blocker.unlink()
        resume_output: list[str] = []
        resumed = run_cli(
            environment,
            workspace,
            "run-replay",
            "resume",
            run_id,
            *stores,
            captured_output=resume_output,
        )
        final = run_cli(environment, workspace, "run-replay", "show", run_id, *stores)
        final_record = json.loads(record_path.read_text(encoding="utf-8"))
        final_steps = _steps_by_id(final)

        if resumed.get("run_id") != run_id or resumed.get("status") != "succeeded":
            raise RuntimeError(f"Resume did not complete the original run: {resumed!r}")
        if final.get("status") != "succeeded" or final_record.get("status") != "succeeded":
            raise RuntimeError("The resumed status was not persisted as succeeded")
        initial_prepare_ref = record_before["steps"][PREPARE_STEP].get("output_ref")
        final_prepare_ref = final_record["steps"][PREPARE_STEP].get("output_ref")
        if final_prepare_ref != initial_prepare_ref:
            raise RuntimeError("Resume did not preserve the successful prepare artifact")
        initial_outcomes = _outcomes_by_id(record_before)
        final_outcomes = _outcomes_by_id(final_record)
        initial_prepare_attempts = initial_outcomes[PREPARE_STEP].get("attempts")
        final_prepare_attempts = final_outcomes[PREPARE_STEP].get("attempts")
        if final_prepare_attempts != initial_prepare_attempts:
            raise RuntimeError(
                "Resume re-executed the successful step that preview marked for reuse"
            )
        for step_id in (WRITE_STEP, FINISH_STEP):
            progress_line = f"恢复进度：步骤 {step_id}，状态：成功"
            if progress_line not in "".join(resume_output):
                raise RuntimeError(
                    f"Resume CLI did not report Chinese success progress for {step_id}"
                )
        final_statuses = [
            final_steps[step_id]["status"]
            for step_id in (PREPARE_STEP, WRITE_STEP, FINISH_STEP)
        ]
        if final_statuses != [
            "succeeded",
            "succeeded",
            "succeeded",
        ]:
            raise RuntimeError("Resume did not complete every workflow step")

        report_path = workspace / "workflow-output" / run_id / FILE_NAME
        expected_report = {
            "content": PREPARED_TEXT,
            "filename": FILE_NAME,
            "path": str(report_path),
        }
        if final_steps[WRITE_STEP].get("output") != expected_report:
            raise RuntimeError("The resumed report step produced unexpected output")
        expected_final_output = (
            json.dumps(
                expected_report,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + COMPLETION_SUFFIX
        )
        if final_steps[FINISH_STEP].get("output") != expected_final_output:
            raise RuntimeError("The resumed final step produced unexpected output")
        if (
            not report_path.is_file()
            or report_path.read_text(encoding="utf-8") != PREPARED_TEXT
        ):
            raise RuntimeError("The resumed write step did not produce the expected file")

    print("通过：真实 CLI 预览未修改运行记录，成功步骤将跳过复用，失败及后续步骤恢复成功。")
    print(f"运行 ID：{run_id}")
    print(f"预览执行步骤：{WRITE_STEP}、{FINISH_STEP}")
    print(f"预览复用步骤：{PREPARE_STEP}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"恢复步骤预览冒烟失败：{error}") from error
