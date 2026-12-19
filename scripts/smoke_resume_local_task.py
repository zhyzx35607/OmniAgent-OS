#!/usr/bin/env python3
"""Verify confirmed local task resume preserves completed work and reports status."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PREPARED_TEXT = "第一步已准备的成果"
REPORT_NAME = "续跑报告.txt"
COMPLETION_SUFFIX = "（第三步完成）"


def invoke_cli(
    environment: dict[str, str],
    workspace: Path,
    *arguments: str,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "omniagent.cli", *arguments],
        cwd=workspace,
        env=environment,
        input=input_text,
        check=False,
        capture_output=True,
        text=True,
    )


def run_json_cli(
    environment: dict[str, str], workspace: Path, *arguments: str
) -> dict[str, Any]:
    result = invoke_cli(environment, workspace, *arguments)
    if result.returncode:
        raise RuntimeError(
            f"CLI 命令失败（{result.returncode}）：{' '.join(arguments)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回 JSON：{result.stdout!r}") from error


def steps_by_id(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["step_id"]: step for step in run.get("steps", [])}


def attempts_by_task(record: dict[str, Any]) -> dict[str, int]:
    outcomes = record.get("outcomes", {}).get("outcomes", [])
    return {outcome["task_id"]: outcome["attempts"] for outcome in outcomes}


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(
        prefix="resume-local-task-smoke-", dir=temporary_root
    ) as temporary:
        workspace = Path(temporary)
        workflow_path = workspace / "workflow.json"
        runs = workspace / "runs"
        artifacts = workspace / "artifacts"
        stores = ("--runs", str(runs), "--artifacts", str(artifacts))
        workflow = {
            "schema_version": 1,
            "id": "resume-local-task-smoke",
            "tasks": [
                {
                    "id": "prepare",
                    "payload": {"operation": "copy", "input": PREPARED_TEXT},
                },
                {
                    "id": "write_report",
                    "depends_on": ["prepare"],
                    "payload": {"operation": "write_file", "filename": REPORT_NAME},
                },
                {
                    "id": "finish",
                    "depends_on": ["write_report"],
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

        blocker = workspace / "workflow-output"
        blocker.write_text("暂时阻止第二步创建输出目录", encoding="utf-8")
        created = run_json_cli(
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
        initial_record_bytes = record_path.read_bytes()
        initial_record = json.loads(initial_record_bytes)
        initial = run_json_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )
        initial_steps = steps_by_id(initial)
        prepare_ref = initial_record["steps"]["prepare"].get("output_ref")
        initial_attempts = attempts_by_task(initial_record)

        if created.get("status") != "failed" or initial.get("status") != "failed":
            raise RuntimeError("第二步受阻后未保存失败运行")
        if initial_steps.get("prepare", {}).get("status") != "succeeded":
            raise RuntimeError("第一步未成功保存成果")
        if initial_steps.get("write_report", {}).get("status") != "failed":
            raise RuntimeError("第二步未因输出目录阻塞而失败")
        if initial_steps.get("finish", {}).get("status") != "skipped":
            raise RuntimeError("第二步失败后第三步未被跳过")
        if not prepare_ref:
            raise RuntimeError("第一步没有可复用的成果引用")

        running_record = dict(initial_record)
        running_record["status"] = "running"
        record_path.write_text(
            json.dumps(running_record, ensure_ascii=False), encoding="utf-8"
        )
        running = invoke_cli(
            environment, workspace, "run-replay", "resume", run_id, *stores
        )
        running_message = (
            f"运行 {run_id} 仍在运行中，不能重复续跑；"
            "请等待当前执行结束后再查看状态。"
        )
        if running.returncode != 2 or running_message not in running.stderr:
            raise RuntimeError(
                f"运行中任务未显示清楚的中文提示：{running.stderr.strip()!r}"
            )
        record_path.write_bytes(initial_record_bytes)

        blocker.unlink()
        resumed = invoke_cli(
            environment,
            workspace,
            "run-replay",
            "resume",
            run_id,
            *stores,
            input_text="yes\n",
        )
        if resumed.returncode:
            raise RuntimeError(
                f"确认续跑失败（{resumed.returncode}）："
                f"{resumed.stderr.strip() or resumed.stdout.strip()}"
            )
        resumed_result = json.loads(resumed.stdout)
        expected_plan = (
            "本次将执行的步骤（失败步骤及其下游）：\n"
            "  - write_report\n"
            "  - finish\n"
            "已完成并保留的步骤（不会重新执行）：\n  - prepare"
        )
        if expected_plan not in resumed.stderr:
            raise RuntimeError(f"续跑预览未明确列出步骤计划：{resumed.stderr!r}")
        if "确认重试上述失败步骤并继续？[y/N]" not in resumed.stderr:
            raise RuntimeError("续跑前没有请求明确确认")
        progress_steps = {
            line.split("步骤 ", 1)[1].split("，", 1)[0]
            for line in resumed.stderr.splitlines()
            if line.startswith("恢复进度：步骤 ")
        }
        if progress_steps != {"write_report", "finish"}:
            raise RuntimeError(f"续跑执行了非预期步骤：{sorted(progress_steps)!r}")
        for step_id in ("write_report", "finish"):
            success_line = f"恢复进度：步骤 {step_id}，状态：成功"
            if success_line not in resumed.stderr:
                raise RuntimeError(f"续跑未报告步骤 {step_id} 成功")
        if resumed_result.get("run_id") != run_id or resumed_result.get("status") != "succeeded":
            raise RuntimeError(f"续跑未在原记录中成功完成：{resumed_result!r}")

        final = run_json_cli(
            environment, workspace, "run-replay", "show", run_id, *stores
        )
        final_record = json.loads(record_path.read_text(encoding="utf-8"))
        final_steps = steps_by_id(final)
        if final.get("status") != "succeeded":
            raise RuntimeError("成功状态未持久化")
        if final_steps["prepare"].get("output") != initial_steps["prepare"].get("output"):
            raise RuntimeError("第一步成果内容发生变化")
        if final_record["steps"]["prepare"].get("output_ref") != prepare_ref:
            raise RuntimeError("第一步成果引用发生变化")
        if attempts_by_task(final_record).get("prepare") != initial_attempts.get("prepare"):
            raise RuntimeError("第一步被重新执行")
        final_statuses = [
            final_steps[step_id]["status"]
            for step_id in ("prepare", "write_report", "finish")
        ]
        if final_statuses != ["succeeded", "succeeded", "succeeded"]:
            raise RuntimeError("续跑后的步骤状态不完整")

        report_path = workspace / "workflow-output" / run_id / REPORT_NAME
        if not report_path.is_file():
            raise RuntimeError("第二步没有生成报告文件")
        if report_path.read_text(encoding="utf-8") != PREPARED_TEXT:
            raise RuntimeError("第二步生成的报告内容不正确")

        completed = invoke_cli(
            environment, workspace, "run-replay", "resume", run_id, *stores
        )
        completed_message = f"运行 {run_id} 已完成，无需续跑；请使用 show 查看已保存结果。"
        if completed.returncode != 2 or completed_message not in completed.stderr:
            raise RuntimeError(
                f"已完成任务未显示清楚的中文提示：{completed.stderr.strip()!r}"
            )

    print("通过：真实 CLI 经输入 yes 明确确认后，仅重新执行第二、三步。")
    print("通过：第一步成果内容、成果引用和执行次数均保持不变。")
    print(f"运行中提示：{running_message}")
    print(f"已完成提示：{completed_message}")
    print(f"运行编号：{run_id}")
    print(f"最终输出：{final_steps['finish'].get('output')}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"本地任务续跑冒烟验证失败：{error}") from error
