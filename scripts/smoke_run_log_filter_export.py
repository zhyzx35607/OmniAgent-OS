#!/usr/bin/env python3
"""通过真实 CLI 验证运行日志筛选和导出。"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = {
    "schema_version": 1,
    "id": "log-filter-export-smoke",
    "max_concurrency": 2,
    "tasks": [
        {
            "id": "publish",
            "payload": {
                "operation": "write_file",
                "filename": "smoke-output.txt",
                "input": "run-log-smoke-keyword: jade-orbit-714",
            },
        },
        {
            "id": "blocked",
            "required_capabilities": ["unavailable-capability"],
            "payload": {"operation": "copy", "input": "unreachable"},
        },
    ],
}
EXPECTED_ERROR = "missing capabilities: unavailable-capability"


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    return environment


def _run_cli(
    arguments: list[str], environment: dict[str, str], cwd: Path
) -> tuple[str, str]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    rendered_command = shlex.join(command)
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"命令失败（退出码 {completed.returncode}）：{rendered_command}\n"
            f"{completed.stderr}"
        )
    return completed.stdout, rendered_command


def _parse_json_output(output: str, command: str) -> dict[str, Any]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError as error:
        raise AssertionError(f"命令未输出有效 JSON：{command}") from error
    assert isinstance(value, dict), f"命令未输出 JSON 对象：{command}"
    return value


def _steps(result: dict[str, Any]) -> list[dict[str, Any]]:
    steps = result.get("steps")
    assert isinstance(steps, list), "筛选结果缺少步骤列表"
    return steps


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()
    executed_commands: list[str] = []

    with tempfile.TemporaryDirectory(
        prefix="run-log-filter-export-", dir=temporary_root
    ) as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"
        workflow_path = temporary_dir / "workflow.json"
        workflow_path.write_text(
            json.dumps(WORKFLOW, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        create_output, command = _run_cli(
            [
                "run-replay",
                "create",
                "--workflow",
                str(workflow_path),
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
            ],
            environment,
            temporary_dir,
        )
        executed_commands.append(command)
        created = _parse_json_output(create_output, command)
        run_id = created.get("run_id")
        assert isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id), (
            "CLI 未返回有效的运行 ID"
        )

        json_path = temporary_dir / "filtered-logs.json"
        json_output, command = _run_cli(
            [
                "run-replay",
                "logs",
                run_id,
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
                "--step",
                "publish",
                "--format",
                "json",
                "--output",
                str(json_path),
            ],
            environment,
            temporary_dir,
        )
        executed_commands.append(command)
        assert str(json_path) in json_output, "JSON 导出未回显指定的文件路径"
        assert json_path.is_file(), "JSON 筛选结果未生成"
        json_result = _parse_json_output(json_path.read_text(encoding="utf-8"), command)
        assert json_result.get("run_id") == run_id, "JSON 导出运行 ID 不匹配"
        assert json_result.get("filters", {}).get("step_ids") == ["publish"], (
            "JSON 导出的步骤筛选条件不匹配"
        )
        assert json_result.get("match_count") == 1, "JSON 导出匹配步骤数不正确"
        published_steps = _steps(json_result)
        assert [step.get("step_id") for step in published_steps] == ["publish"], (
            "JSON 导出未按步骤筛选"
        )
        assert published_steps[0].get("status") == "succeeded", "publish 步骤未成功"
        assert published_steps[0].get("output", {}).get("content") == (
            "run-log-smoke-keyword: jade-orbit-714"
        ), "JSON 导出缺少预期的步骤输出"

        filtered_output, command = _run_cli(
            [
                "run-replay",
                "logs",
                run_id,
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
                "--status",
                "failed",
                "--keyword",
                "unavailable-capability",
                "--format",
                "json",
            ],
            environment,
            temporary_dir,
        )
        executed_commands.append(command)
        failure_result = _parse_json_output(filtered_output, command)
        assert failure_result.get("filters", {}).get("status") == "failed", (
            "状态筛选条件未保留"
        )
        assert failure_result.get("filters", {}).get("keywords") == [
            "unavailable-capability"
        ], "关键词筛选条件未保留"
        assert failure_result.get("match_count") == 1, "状态和关键词筛选未返回单个步骤"
        failed_steps = _steps(failure_result)
        assert [step.get("step_id") for step in failed_steps] == ["blocked"], (
            "状态和关键词筛选未匹配预期的失败步骤"
        )
        assert failed_steps[0].get("error") == EXPECTED_ERROR, "失败步骤错误内容不匹配"
        assert failure_result.get("failed_steps") == [
            {"步骤ID": "blocked", "状态": "失败", "错误": EXPECTED_ERROR}
        ], "筛选结果缺少失败步骤上下文"
        assert EXPECTED_ERROR in failure_result.get("error_summary", ""), (
            "筛选结果缺少错误摘要"
        )

        markdown_path = temporary_dir / "filtered-logs.md"
        markdown_output, command = _run_cli(
            [
                "run-replay",
                "logs",
                run_id,
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
                "--steps",
                "publish",
                "blocked",
                "--format",
                "markdown",
                "--output",
                str(markdown_path),
            ],
            environment,
            temporary_dir,
        )
        executed_commands.append(command)
        assert str(markdown_path) in markdown_output, "Markdown 导出未回显指定的文件路径"
        assert markdown_path.is_file(), "Markdown 筛选结果未生成"
        markdown = markdown_path.read_text(encoding="utf-8")
        assert f"# 运行日志：`{run_id}`" in markdown, "Markdown 标题或运行 ID 不匹配"
        assert "- 匹配步骤：2" in markdown, "Markdown 匹配步骤摘要不正确"
        assert "### `publish`" in markdown and "### `blocked`" in markdown, (
            "Markdown 未包含 --steps 指定的步骤"
        )
        assert "## 失败与错误上下文" in markdown, "Markdown 缺少失败上下文章节"
        assert f"- `blocked` （失败）：`{EXPECTED_ERROR}`" in markdown, (
            "Markdown 缺少失败步骤错误"
        )
        assert f"错误摘要：`步骤 blocked 失败：{EXPECTED_ERROR}`" in markdown, (
            "Markdown 缺少错误摘要"
        )

    print("执行命令：")
    for command in executed_commands:
        print(f"  {command}")
    print("核验通过：步骤、状态和关键词筛选，以及 JSON/Markdown 导出与失败上下文。")
    print(f"临时运行记录和导出文件已清理（目录位于 {temporary_root} 下）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
