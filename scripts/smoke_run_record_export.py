#!/usr/bin/env python3
"""通过真实 CLI 验证已保存运行记录的 JSON/Markdown 导出。"""

from __future__ import annotations

import json
import math
import os
import re
import shlex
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
    for name in ("OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        environment.pop(name, None)
    return environment


def _invoke_cli(
    arguments: list[str], environment: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], str]:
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
    return completed, shlex.join(command)


def _run_cli(arguments: list[str], environment: dict[str, str]) -> str:
    completed, command = _invoke_cli(arguments, environment)
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令失败（退出码 {completed.returncode}）：{command}\n"
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    return completed.stdout


def _parse_json_object(value: str | bytes, source: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AssertionError(f"{source} 未包含有效 JSON") from error
    assert isinstance(parsed, dict), f"{source} 未包含 JSON 对象"
    return parsed


def _assert_duration(value: Any, source: str) -> None:
    assert isinstance(value, (int, float)) and not isinstance(value, bool), (
        f"{source} 缺少数值耗时"
    )
    assert math.isfinite(value) and value >= 0, f"{source} 耗时不是有效非负数"


def _duration_label(value: int | float) -> str:
    return f"{value:g} 毫秒"


def _verify_json_export(exported: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
    assert exported.get("run_id") == run_id, "JSON 导出的运行 ID 不匹配"
    assert exported.get("status") == "succeeded", "JSON 导出的运行状态不是成功"
    _assert_duration(exported.get("duration_ms"), "JSON 导出的运行")

    steps = exported.get("steps")
    assert isinstance(steps, list), "JSON 导出缺少步骤列表"
    assert [step.get("step_id") for step in steps] == list(EXPECTED_OUTPUTS), (
        "JSON 导出的步骤顺序或数量不正确"
    )
    for step in steps:
        step_id = step["step_id"]
        assert step.get("status") == "succeeded", f"JSON 导出的步骤 {step_id} 未成功"
        assert step.get("output") == EXPECTED_OUTPUTS[step_id], (
            f"JSON 导出的步骤 {step_id} 输出不匹配"
        )
        _assert_duration(step.get("duration_ms"), f"JSON 导出的步骤 {step_id}")
    assert steps[-1].get("output") == EXPECTED_OUTPUTS["publish"], (
        "JSON 导出缺少最终结果"
    )
    return steps


def _verify_markdown_export(
    report: str, run_id: str, steps: list[dict[str, Any]]
) -> None:
    assert report.startswith("# 工作流运行报告"), "Markdown 报告标题不正确"
    assert run_id in report, "Markdown 报告运行 ID 不匹配"
    for index, step in enumerate(steps, 1):
        step_id = step["step_id"]
        heading = f"### 第 {index} 步：{step_id}"
        assert heading in report, f"Markdown 报告缺少步骤 {step_id}"
        section = report.split(heading, 1)[1].split("\n### ", 1)[0]
        assert "- 状态：成功" in section, f"Markdown 报告中的步骤 {step_id} 未成功"
        assert f"- 耗时：{_duration_label(step['duration_ms'])}" in section, (
            f"Markdown 报告缺少步骤 {step_id} 的实际耗时"
        )
        assert EXPECTED_OUTPUTS[step_id] in section, (
            f"Markdown 报告缺少步骤 {step_id} 的实际输出"
        )
    assert "\n## 最终结果\n" in report, "Markdown 报告缺少最终结果章节"
    final_result = report.split("\n## 最终结果\n", 1)[1]
    assert EXPECTED_OUTPUTS["publish"] in final_result, "Markdown 报告最终结果不匹配"


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()

    with tempfile.TemporaryDirectory(prefix="run-record-export-", dir=temporary_root) as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"
        stores = ["--runs", str(runs), "--artifacts", str(artifacts)]

        create_output = _run_cli(
            [
                "run-replay",
                "create",
                "--workflow",
                str(WORKFLOW_PATH),
                *stores,
            ],
            environment,
        )
        created = _parse_json_object(create_output, "创建命令输出")
        run_id = created.get("run_id")
        assert isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id), (
            "创建命令未返回有效的运行 ID"
        )
        assert created.get("status") == "succeeded", "冒烟工作流未成功完成"

        record_path = runs / f"{run_id}.json"
        assert record_path.is_file(), "CLI 未保存运行记录"
        saved_record = record_path.read_bytes()
        _parse_json_object(saved_record, "已保存运行记录")

        history_empty, history_command = _invoke_cli(
            [
                "run-replay",
                "history",
                "--runs",
                str(runs),
                "--name",
                "no-matching-run",
                "--format",
                "text",
            ],
            environment,
        )
        assert history_empty.returncode == 0, f"历史查询失败：{history_command}"
        assert "未找到符合条件的运行记录" in history_empty.stdout, (
            "无匹配历史查询缺少清晰提示"
        )

        json_path = temporary_dir / "run.json"
        _run_cli(
            [
                "run-replay",
                "export",
                run_id,
                *stores,
                "--format",
                "json",
                "--output",
                str(json_path),
            ],
            environment,
        )
        assert json_path.is_file(), "JSON 导出文件未生成"
        json_export = _parse_json_object(json_path.read_bytes(), "JSON 导出文件")
        steps = _verify_json_export(json_export, run_id)
        assert record_path.read_bytes() == saved_record, "JSON 导出修改了已保存运行记录"

        markdown_path = temporary_dir / "run.md"
        _run_cli(
            [
                "run-replay",
                "export",
                run_id,
                *stores,
                "--format",
                "markdown",
                "--output",
                str(markdown_path),
            ],
            environment,
        )
        assert markdown_path.is_file(), "Markdown 导出文件未生成"
        _verify_markdown_export(markdown_path.read_text(encoding="utf-8"), run_id, steps)
        assert record_path.read_bytes() == saved_record, "Markdown 导出修改了已保存运行记录"

        missing_run_id = "f" * 32
        missing_output = temporary_dir / "missing.json"
        assert not missing_output.exists()
        missing_result, command = _invoke_cli(
            [
                "run-replay",
                "export",
                missing_run_id,
                *stores,
                "--format",
                "json",
                "--output",
                str(missing_output),
            ],
            environment,
        )
        assert missing_result.returncode != 0, f"缺失运行导出意外成功：{command}"
        error_payload = _parse_json_object(missing_result.stderr, "缺失运行导出的错误提示")
        message = error_payload.get("error", "")
        assert "未找到运行记录" in message, "缺失运行导出缺少清晰提示"
        assert "omniagent run-replay history" in message, "缺失运行提示缺少历史查询示例"
        assert "omniagent run-replay export" in message, "缺失运行提示缺少导出命令示例"
        assert not missing_output.exists(), "缺失运行导出错误地创建了输出文件"
        assert record_path.read_bytes() == saved_record, "缺失运行导出修改了已保存运行记录"

    print("run-replay export smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
