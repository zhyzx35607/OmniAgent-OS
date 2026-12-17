#!/usr/bin/env python3
"""通过真实 CLI 验证运行摘要、文件保存与原有 JSON 详情。"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / "examples" / "run-replay" / "workflow.json"
EXPECTED_OUTPUTS = {
    "research": "The launch is scheduled for 18 June.",
    "draft": "Launch update: The launch is scheduled for 18 June.",
    "publish": "Launch update: The launch is scheduled for 18 June. [ready]",
}


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for key in ("OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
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


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()
    with tempfile.TemporaryDirectory(prefix="run-summary-", dir=temporary_root) as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"
        stores = ["--runs", str(runs), "--artifacts", str(artifacts)]
        create_summary_path = temporary_dir / "created-summary.txt"

        create_output = _run_cli(
            [
                "run-replay",
                "create",
                "--workflow",
                str(WORKFLOW_PATH),
                "--summary-output",
                str(create_summary_path),
                *stores,
            ],
            environment,
        )
        history_output = _run_cli(
            ["run-replay", "history", "--runs", str(runs), "--format", "json"],
            environment,
        )
        try:
            history = json.loads(history_output)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"history 未返回有效 JSON：{history_output!r}") from error
        if not isinstance(history, list) or len(history) != 1 or not isinstance(history[0], dict):
            raise RuntimeError(f"history 未返回本次唯一运行：{history!r}")
        run_id = history[0].get("run_id")
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise RuntimeError(f"history 未返回有效的运行 ID：{run_id!r}")
        if history[0].get("status") != "succeeded":
            raise RuntimeError(f"冒烟工作流未成功完成：{history[0].get('status')!r}")

        for expected in ("运行摘要", "运行 ID：", run_id, "状态：", "成功", "关键输出："):
            if expected not in create_output:
                raise RuntimeError(f"创建摘要缺少 {expected!r}：{create_output!r}")
        if EXPECTED_OUTPUTS["publish"] not in create_output:
            raise RuntimeError(f"创建摘要缺少实际最终输出：{create_output!r}")
        if not re.search(r"耗时：\s*\d+(?:\.\d+)?\s*(?:秒|s)(?=\s|$)", create_output):
            raise RuntimeError(f"创建摘要缺少以秒表示的耗时：{create_output!r}")
        if not create_output.endswith("\n"):
            raise RuntimeError("创建摘要缺少末尾换行")
        if create_summary_path.read_bytes() != create_output.encode("utf-8"):
            raise RuntimeError("创建命令保存的 UTF-8 摘要与标准输出不完全相同")

        record_path = runs / f"{run_id}.json"
        if not record_path.is_file():
            raise RuntimeError(f"CLI 未持久化运行记录：{record_path}")
        record = _parse_json_object(record_path.read_text(encoding="utf-8"), "持久化运行记录")
        if record.get("run_id") != run_id or record.get("status") != "succeeded":
            raise RuntimeError(f"持久化运行记录 ID 或状态不匹配：{record!r}")
        duration = record.get("duration_ms")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or duration < 0
        ):
            raise RuntimeError(f"持久化运行记录缺少有效的非负 duration_ms：{duration!r}")

        show_output = _run_cli(["run-replay", "show", run_id, *stores], environment)
        detail = _parse_json_object(show_output, "show")
        if detail.get("run_id") != run_id or detail.get("status") != "succeeded":
            raise RuntimeError(f"原有 show JSON 的运行信息不匹配：{detail!r}")
        steps = detail.get("steps")
        if not isinstance(steps, list) or [step.get("step_id") for step in steps] != list(
            EXPECTED_OUTPUTS
        ):
            raise RuntimeError(f"原有 show JSON 的步骤顺序或数量不匹配：{steps!r}")
        for step in steps:
            step_id = step["step_id"]
            if step.get("status") != "succeeded" or step.get("output") != EXPECTED_OUTPUTS[step_id]:
                raise RuntimeError(f"原有 show JSON 的步骤状态或输出不匹配：{step!r}")

        saved_summary_path = temporary_dir / "saved-summary.txt"
        summary_output = _run_cli(
            ["run-replay", "summary", run_id, "--output", str(saved_summary_path), *stores],
            environment,
        )
        if summary_output != create_output:
            raise RuntimeError("已保存运行的摘要与创建时的标准输出不完全相同")
        if saved_summary_path.read_bytes() != create_output.encode("utf-8"):
            raise RuntimeError("已保存运行的 UTF-8 摘要文件与创建时的标准输出不完全相同")

    print(
        f"运行摘要 smoke 通过：{run_id} 三步成功，耗时已持久化，"
        "摘要及文件完全一致，JSON 详情兼容。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
