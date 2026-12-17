#!/usr/bin/env python3
"""通过真实 run-replay CLI 验证步骤时间线与旧记录兼容。"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SUCCESS_STEP = "prepare"
FAILURE_STEP = "unavailable_dependency"
INPUT_TEXT = "Timeline smoke input."
MISSING_CAPABILITY = "smoke-only-unavailable-capability"


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        environment.pop(key, None)
    return environment


def _run_cli(arguments: list[str], environment: dict[str, str]) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令失败（退出码 {completed.returncode}）：{' '.join(command)}\n"
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    return completed.stdout


def _parse_json_object(output: str, source: str) -> dict[str, Any]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{source} 未返回有效 JSON：{output!r}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"{source} 未返回 JSON 对象：{output!r}")
    return value


def _timeline_rows(output: str) -> list[list[str]]:
    rows = []
    for line in output.splitlines():
        parts = [part.strip() for part in line.split("|")]
        if (
            len(parts) == 5
            and (parts[0].isdigit() or parts[0] == "未记录")
            and parts[1] in {SUCCESS_STEP, FAILURE_STEP}
        ):
            rows.append(parts)
    return rows


def _remove_timeline_data(record: dict[str, Any]) -> None:
    timeline_keys = {
        "timeline",
        "execution_timeline",
        "step_timeline",
        "steps_timeline",
        "execution_attempts",
    }
    for key in timeline_keys:
        record.pop(key, None)

    for key, value in list(record.items()):
        if key in timeline_keys:
            record.pop(key, None)
        elif isinstance(value, list) and any(
            isinstance(item, dict)
            and "step_id" in item
            and any(
                field in item
                for field in ("start_order", "started_at", "step_started_at")
            )
            for item in value
        ):
            record.pop(key, None)
        elif isinstance(value, dict):
            for child_key, child in list(value.items()):
                if child_key in timeline_keys or (
                    isinstance(child, list)
                    and any(
                        isinstance(item, dict)
                        and "step_id" in item
                        and any(
                            field in item
                            for field in ("start_order", "started_at", "step_started_at")
                        )
                        for item in child
                    )
                ):
                    value.pop(child_key, None)


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()

    with tempfile.TemporaryDirectory(prefix="run-timeline-", dir=temporary_root) as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"
        workflow_path = temporary_dir / "workflow.json"
        workflow = {
            "schema_version": 1,
            "id": "run-timeline-smoke",
            "max_concurrency": 1,
            "tasks": [
                {
                    "id": SUCCESS_STEP,
                    "payload": {"operation": "copy", "input": INPUT_TEXT},
                },
                {
                    "id": FAILURE_STEP,
                    "depends_on": [SUCCESS_STEP],
                    "required_capabilities": [MISSING_CAPABILITY],
                    "payload": {"operation": "copy", "input": "must not run"},
                },
            ],
        }
        workflow_path.write_text(
            json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        stores = ["--runs", str(runs), "--artifacts", str(artifacts)]
        created = _parse_json_object(
            _run_cli(
                [
                    "run-replay",
                    "create",
                    "--workflow",
                    str(workflow_path),
                    *stores,
                ],
                environment,
            ),
            "create",
        )
        run_id = created.get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise RuntimeError(f"create 未返回有效的运行 ID：{run_id!r}")
        if created.get("status") != "failed":
            raise RuntimeError(f"冒烟工作流未按预期失败：{created!r}")

        timeline_output = _run_cli(
            ["run-replay", "timeline", run_id, "--runs", str(runs)], environment
        )
        rows = _timeline_rows(timeline_output)
        if len(rows) != 2:
            raise RuntimeError(f"timeline 未展示恰好两个步骤：{timeline_output!r}")
        if [row[1] for row in rows] != [SUCCESS_STEP, FAILURE_STEP]:
            raise RuntimeError(f"timeline 步骤顺序错误：{rows!r}")
        if "成功（succeeded）" not in rows[0][2]:
            raise RuntimeError(f"timeline 未标记成功步骤：{rows[0]!r}")
        if "失败（failed）" not in rows[1][2]:
            raise RuntimeError(f"timeline 未标记失败步骤：{rows[1]!r}")
        try:
            started_at = datetime.fromisoformat(rows[0][3])
        except ValueError as error:
            raise RuntimeError(
                f"已启动步骤的开始时间不是 ISO 格式：{rows[0][3]!r}"
            ) from error
        if started_at.tzinfo is None:
            raise RuntimeError(f"已启动步骤的开始时间缺少时区：{rows[0][3]!r}")
        duration_match = re.fullmatch(r"(\d+(?:\.\d+)?) 秒", rows[0][4])
        if duration_match is None:
            raise RuntimeError(f"已启动步骤耗时未以秒显示：{rows[0][4]!r}")
        duration = float(duration_match.group(1))
        if not math.isfinite(duration) or duration < 0:
            raise RuntimeError(f"已启动步骤耗时不是有效非负数：{rows[0][4]!r}")
        if rows[1][0] != "未记录" or rows[1][3:] != ["未记录", "未记录"]:
            raise RuntimeError(f"未启动步骤应将顺序、开始时间和耗时显示为未记录：{rows[1]!r}")
        if [row[0] for row in rows] != ["1", "未记录"]:
            raise RuntimeError(f"timeline 开始顺序错误：{rows!r}")
        if (
            "部分时间线字段未记录" not in timeline_output
            or FAILURE_STEP not in timeline_output
        ):
            raise RuntimeError(
                f"timeline 未提示失败步骤尚无时间线记录：{timeline_output!r}"
            )

        shown = _parse_json_object(
            _run_cli(["run-replay", "show", run_id, *stores], environment), "show"
        )
        steps = shown.get("steps")
        if shown.get("run_id") != run_id or shown.get("status") != "failed":
            raise RuntimeError(f"show 的运行信息不匹配：{shown!r}")
        if not isinstance(steps, list) or [step.get("step_id") for step in steps] != [
            SUCCESS_STEP,
            FAILURE_STEP,
        ]:
            raise RuntimeError(f"show 步骤顺序或数量不匹配：{steps!r}")
        if steps[0].get("status") != "succeeded" or steps[0].get("output") != INPUT_TEXT:
            raise RuntimeError(f"show 成功步骤输入/输出不匹配：{steps[0]!r}")
        if steps[0].get("input", {}).get("payload", {}).get("input") != INPUT_TEXT:
            raise RuntimeError(f"show 成功步骤未返回输入：{steps[0]!r}")
        if steps[1].get("status") != "failed" or steps[1].get("output") is not None:
            raise RuntimeError(f"show 失败步骤状态或输出不匹配：{steps[1]!r}")
        if steps[1].get("input", {}).get("payload", {}).get("input") != "must not run":
            raise RuntimeError(f"show 失败步骤未返回输入：{steps[1]!r}")

        record_path = runs / f"{run_id}.json"
        record = _parse_json_object(record_path.read_text(encoding="utf-8"), "运行记录")
        _remove_timeline_data(record)
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        legacy_output = _run_cli(
            ["run-replay", "timeline", run_id, "--runs", str(runs)], environment
        )
        if "提示：" not in legacy_output or not any(
            message in legacy_output for message in ("未记录", "缺少", "旧记录")
        ):
            raise RuntimeError(f"旧记录时间线缺少兼容提示：{legacy_output!r}")

    print(
        f"运行时间线 smoke 通过：{run_id} 按顺序显示成功/失败步骤，"
        "已启动步骤时间有效、未启动步骤标记为未记录，"
        "show 输入/输出兼容，旧记录提示正常。"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"运行时间线 smoke 失败：{error}") from error
