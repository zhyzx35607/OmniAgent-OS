#!/usr/bin/env python3
"""通过真实 CLI 运行工作流，并验证 Markdown/HTML 报告导出。"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / "examples" / "run-replay" / "workflow.json"
EXPECTED_OUTPUTS = {
    "research": "The launch is scheduled for 18 June.",
    "draft": "Launch update: The launch is scheduled for 18 June.",
    "publish": "Launch update: The launch is scheduled for 18 June. [ready]",
}
SENSITIVE_ENVIRONMENT = {
    name: f"RUN_REPORT_SMOKE_SENTINEL_{name}_VALUE"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "APP_PASSWORD",
        "CUSTOM_SECRET",
        "OMNIAGENT_ENDPOINT",
    )
}


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name, value in SENSITIVE_ENVIRONMENT.items():
        environment[name] = value
    return environment


def _run_cli(arguments: list[str], environment: dict[str, str]) -> tuple[str, str]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    rendered_command = shlex.join(command)
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if completed.returncode:
        safe_stderr = completed.stderr
        for sentinel in SENSITIVE_ENVIRONMENT.values():
            safe_stderr = safe_stderr.replace(sentinel, "[redacted]")
        raise RuntimeError(
            f"命令失败（退出码 {completed.returncode}）：{rendered_command}\n{safe_stderr}"
        )
    return completed.stdout, rendered_command


def _parse_json_output(output: str, command: str) -> dict[str, object]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError as error:
        raise AssertionError(f"命令未输出有效 JSON：{command}") from error
    assert isinstance(value, dict), f"命令未输出 JSON 对象：{command}"
    return value


def _assert_no_sensitive_environment(content: str | bytes, source: str) -> None:
    text = content.decode("utf-8") if isinstance(content, bytes) else content
    leaked_names = [name for name in SENSITIVE_ENVIRONMENT if name.casefold() in text.casefold()]
    leaked_values = [value for value in SENSITIVE_ENVIRONMENT.values() if value in text]
    assert not leaked_names, f"{source} 包含敏感环境变量名：{', '.join(leaked_names)}"
    assert not leaked_values, f"{source} 包含合成敏感值"


def _verify_markdown(report: str, objective: str, run_id: str) -> None:
    assert report.startswith("# 工作流运行报告"), "缺少 Markdown 报告标题"
    assert run_id in report, "报告不属于本次运行"
    assert objective in report, "报告缺少任务目标"
    for index, (step_id, output) in enumerate(EXPECTED_OUTPUTS.items(), 1):
        heading = f"### 第 {index} 步：{step_id}"
        assert heading in report, f"报告缺少步骤 {step_id}"
        section = report.split(heading, 1)[1].split("\n### ", 1)[0]
        assert "- 状态：成功" in section, f"步骤 {step_id} 未成功"
        assert output in section, f"报告缺少步骤 {step_id} 的实际输出"
    final_result = report.split("\n## 最终结果\n", 1)[1]
    assert EXPECTED_OUTPUTS["publish"] in final_result, "报告缺少最终结果"


def _verify_html(report: str, objective: str, run_id: str) -> None:
    assert report.startswith("<!doctype html>"), "HTML 报告格式不正确"
    assert run_id in report, "HTML 报告不属于本次运行"
    assert objective in report, "HTML 报告缺少任务目标"
    assert EXPECTED_OUTPUTS["publish"] in report, "HTML 报告缺少最终结果"


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()
    executed_commands: list[str] = []

    with tempfile.TemporaryDirectory(prefix="run-report-export-", dir=temporary_root) as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"

        create_output, command = _run_cli(
            [
                "run-replay",
                "create",
                "--workflow",
                str(WORKFLOW_PATH),
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
            ],
            environment,
        )
        executed_commands.append(command)
        created = _parse_json_output(create_output, command)
        run_id = created.get("run_id")
        assert isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id), (
            "CLI 未返回有效的运行 ID"
        )
        assert created.get("status") == "succeeded", "工作流未成功完成"

        show_output, command = _run_cli(
            [
                "run-replay",
                "show",
                run_id,
                "--runs",
                str(runs),
                "--artifacts",
                str(artifacts),
            ],
            environment,
        )
        executed_commands.append(command)
        detail = _parse_json_output(show_output, command)
        assert detail.get("run_id") == run_id, "运行详情 ID 不匹配"
        assert detail.get("status") == "succeeded", "运行详情状态不是成功"
        steps = detail.get("steps")
        assert isinstance(steps, list), "运行详情缺少步骤"
        assert [step.get("step_id") for step in steps] == list(EXPECTED_OUTPUTS), (
            "运行详情中的步骤顺序或数量不正确"
        )
        for step in steps:
            step_id = step["step_id"]
            assert step.get("status") == "succeeded", f"步骤 {step_id} 未成功"
            assert step.get("output") == EXPECTED_OUTPUTS[step_id], (
                f"步骤 {step_id} 的实际输出不匹配"
            )

        record_path = runs / f"{run_id}.json"
        assert record_path.is_file(), "CLI 未保存运行记录"
        _assert_no_sensitive_environment(create_output, "创建命令输出")
        _assert_no_sensitive_environment(show_output, "运行详情")
        _assert_no_sensitive_environment(record_path.read_bytes(), "运行记录")

        workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
        for format_name, extension in (("markdown", "md"), ("html", "html")):
            report_path = temporary_dir / f"report.{extension}"
            export_output, command = _run_cli(
                [
                    "run-report",
                    run_id,
                    "--format",
                    format_name,
                    "--output",
                    str(report_path),
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                ],
                environment,
            )
            executed_commands.append(command)
            export_result = _parse_json_output(export_output, command)
            assert export_result.get("运行编号") == run_id, f"{format_name} 导出 ID 不匹配"
            assert export_result.get("报告文件") == str(report_path), (
                f"{format_name} 导出未回显指定的报告路径"
            )
            assert report_path.is_file(), f"{format_name} 报告未生成"
            report = report_path.read_text(encoding="utf-8")
            if format_name == "markdown":
                _verify_markdown(report, workflow["objective"], run_id)
            else:
                _verify_html(report, workflow["objective"], run_id)
            _assert_no_sensitive_environment(export_output, f"{format_name} 导出输出")
            _assert_no_sensitive_environment(report, f"{format_name} 报告")

    print("执行命令：")
    for command in executed_commands:
        print(f"  {command}")
    print(
        "核验通过：三步运行成功、详情输出匹配、Markdown/HTML 报告导出，"
        "且未泄露环境变量名或哨兵值。"
    )
    print(f"临时运行记录与报告已清理（目录位于 {temporary_root} 下）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
