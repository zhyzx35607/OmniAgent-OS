#!/usr/bin/env python3
"""通过真实 CLI 运行工作流，并验证 Markdown/HTML 报告导出。"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SUCCESS_STEP_ID = "prepare"
FAILED_STEP_ID = "unavailable"
SUCCESS_OUTPUT = "Prepared report-export smoke context."
FAILURE_CAPABILITY = "run-report-export-smoke-unavailable-capability"
OBJECTIVE = "验证失败工作流报告导出及筛选。"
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
    assert "- 状态：失败" in report, "报告缺少失败运行状态"
    successful_heading = f"### 第 1 步：{SUCCESS_STEP_ID}"
    assert successful_heading in report, f"报告缺少步骤 {SUCCESS_STEP_ID}"
    successful_section = report.split(successful_heading, 1)[1].split("\n### ", 1)[0]
    assert "- 状态：成功" in successful_section, "前置步骤未成功"
    assert SUCCESS_OUTPUT in successful_section, "报告缺少前置步骤输出"
    failed_heading = f"### 第 2 步：{FAILED_STEP_ID}"
    assert failed_heading in report, f"报告缺少失败步骤 {FAILED_STEP_ID}"
    failed_section = report.split(failed_heading, 1)[1].split("\n### ", 1)[0]
    assert "- 状态：失败" in failed_section, "失败步骤状态不正确"
    assert "- 失败说明：" in failed_section, "报告缺少步骤失败说明"
    assert FAILURE_CAPABILITY in failed_section, "报告缺少能力检查失败原因"
    assert re.search(r"- 耗时：[0-9.]+ 毫秒", failed_section), "报告缺少失败步骤耗时"
    assert "运行失败，未生成最终结果" in report, "报告缺少失败运行结果说明"


def _verify_html(report: str, objective: str, run_id: str) -> None:
    assert report.startswith("<!doctype html>"), "HTML 报告格式不正确"
    assert run_id in report, "HTML 报告不属于本次运行"
    assert objective in report, "HTML 报告缺少任务目标"
    assert "状态：失败" in report, "HTML 报告缺少失败运行状态"
    assert SUCCESS_OUTPUT in report, "HTML 报告缺少前置步骤输出"
    assert FAILED_STEP_ID in report, "HTML 报告缺少失败步骤"
    assert FAILURE_CAPABILITY in report, "HTML 报告缺少能力检查失败原因"
    assert "运行失败，未生成最终结果" in report, "HTML 报告缺少失败运行结果说明"


def _start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "omniagent.cli",
            "folder-tasks",
            "web",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--data-dir",
            str(data_dir),
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    assert process.stdout is not None
    startup_lines: queue.Queue[str | None] = queue.Queue()

    def collect_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            startup_lines.put(line)
        startup_lines.put(None)

    threading.Thread(target=collect_output, daemon=True).start()
    captured: list[str] = []
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        try:
            line = startup_lines.get(timeout=min(0.1, deadline - time.monotonic()))
        except queue.Empty:
            continue
        if line is None:
            break
        captured.append(line)
        match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
        if match:
            return process, f"http://127.0.0.1:{match.group(1)}"

    output = "".join(captured).strip()
    if process.poll() is None:
        output = output or "30 秒内没有收到启动输出"
    else:
        output = output or f"进程以退出码 {process.returncode} 结束"
    _stop_server(process)
    raise RuntimeError(f"工作区应用未能启动：{output[-1000:]}")


def _stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _download_report(base: str, path: str) -> tuple[bytes, object, int]:
    request = Request(base + path, headers={"Accept": "text/markdown, text/html"})
    try:
        with urlopen(request, timeout=15) as response:
            return response.read(), response.headers, response.status
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def _verify_http_download(
    base: str,
    path: str,
    report_path: Path,
    *,
    extension: str,
    run_id: str,
    objective: str,
    filtered: bool = False,
) -> None:
    body, headers, status = _download_report(base, path)
    assert status == 200, f"{path} 返回 HTTP {status}"
    expected_content_type = (
        "text/markdown; charset=utf-8"
        if extension == "md"
        else "text/html; charset=utf-8"
    )
    assert headers.get("Content-Type") == expected_content_type, (
        f"{path} Content-Type 不匹配：{headers.get('Content-Type')}"
    )
    filename = f"workflow-run-{run_id}.{extension}"
    expected_disposition = f"attachment; filename*=UTF-8''{filename}"
    assert headers.get("Content-Disposition") == expected_disposition, (
        f"{path} Content-Disposition 不匹配：{headers.get('Content-Disposition')}"
    )
    assert headers.get("Content-Length") == str(len(body)), (
        f"{path} Content-Length 与下载大小不匹配"
    )
    report_path.write_bytes(body)
    assert report_path.is_file(), f"{path} 未保存下载报告"
    report = report_path.read_text(encoding="utf-8")
    if extension == "md":
        if filtered:
            assert report.startswith("# 工作流运行报告"), "筛选 Markdown 报告标题不正确"
            assert run_id in report, "筛选 Markdown 报告不属于本次运行"
            assert objective in report, "筛选 Markdown 报告缺少任务目标"
            assert "- 状态：失败" in report, "筛选 Markdown 报告缺少运行失败状态"
            heading = f"### 第 1 步：{FAILED_STEP_ID}"
            assert heading in report, "筛选 Markdown 报告缺少所选失败步骤"
            section = report.split(heading, 1)[1].split("\n### ", 1)[0]
            assert "- 状态：失败" in section, "筛选 Markdown 报告缺少失败步骤状态"
            assert "- 失败说明：" in section, "筛选 Markdown 报告缺少失败说明"
            assert FAILURE_CAPABILITY in section, "筛选 Markdown 报告缺少失败原因"
            assert re.search(r"- 耗时：[0-9.]+ 毫秒", section), "筛选报告缺少步骤耗时"
            step_headings = re.findall(
                r"^### 第 \d+ 步：([^\r\n]+)$", report, re.MULTILINE
            )
            assert step_headings == [FAILED_STEP_ID], (
                f"筛选 Markdown 报告包含非选中步骤：{step_headings}"
            )
            assert f"### 第 1 步：{SUCCESS_STEP_ID}" not in report, (
                "筛选 Markdown 报告包含未选中的步骤章节"
            )
        else:
            _verify_markdown(report, objective, run_id)
    else:
        _verify_html(report, objective, run_id)
    _assert_no_sensitive_environment(body, f"HTTP {extension} 下载报告")
    _assert_no_sensitive_environment(str(dict(headers.items())), f"HTTP {extension} 下载响应头")


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()
    executed_commands: list[str] = []

    with tempfile.TemporaryDirectory(prefix="run-report-export-", dir=temporary_root) as temporary:
        temporary_dir = Path(temporary)
        environment["TMPDIR"] = str(temporary_dir)
        workspace = temporary_dir / "workspace"
        runs = workspace / "run-replay"
        artifacts = workspace / "run-replay-artifacts"
        workflow = {
            "schema_version": 1,
            "id": "run-report-export-smoke",
            "objective": OBJECTIVE,
            "tasks": [
                {
                    "id": SUCCESS_STEP_ID,
                    "payload": {"operation": "copy", "input": SUCCESS_OUTPUT},
                },
                {
                    "id": FAILED_STEP_ID,
                    "depends_on": [SUCCESS_STEP_ID],
                    "required_capabilities": [FAILURE_CAPABILITY],
                    "payload": {
                        "operation": "copy",
                        "input": "This step must fail its capability check.",
                    },
                },
            ],
        }
        workflow_path = temporary_dir / "workflow.json"
        workflow_path.write_text(json.dumps(workflow), encoding="utf-8")
        server, base_url = _start_server(workspace, environment)
        try:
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
            )
            executed_commands.append(command)
            created = _parse_json_output(create_output, command)
            run_id = created.get("run_id")
            assert isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id), (
                "CLI 未返回有效的运行 ID"
            )
            assert created.get("status") == "failed", "工作流未按预期失败"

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
            assert detail.get("status") == "failed", "运行详情状态不是失败"
            steps = detail.get("steps")
            assert isinstance(steps, list), "运行详情缺少步骤"
            assert [step.get("step_id") for step in steps] == [
                SUCCESS_STEP_ID,
                FAILED_STEP_ID,
            ], (
                "运行详情中的步骤顺序或数量不正确"
            )
            successful_step, failed_step = steps
            assert successful_step.get("status") == "succeeded", "前置步骤未成功"
            assert successful_step.get("output") == SUCCESS_OUTPUT, "前置步骤输出不匹配"
            assert failed_step.get("status") == "failed", "目标步骤未失败"
            assert FAILURE_CAPABILITY in str(failed_step.get("error")), (
                "失败步骤缺少能力检查失败原因"
            )
            assert isinstance(failed_step.get("duration_ms"), (int, float)), (
                "失败步骤缺少耗时"
            )

            record_path = runs / f"{run_id}.json"
            assert record_path.is_file(), "CLI 未保存运行记录"
            _assert_no_sensitive_environment(create_output, "创建命令输出")
            _assert_no_sensitive_environment(show_output, "运行详情")
            _assert_no_sensitive_environment(record_path.read_bytes(), "运行记录")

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

            _verify_http_download(
                base_url,
                f"/api/run-replay/{run_id}/report.md?{urlencode({'step': FAILED_STEP_ID})}",
                temporary_dir / "report.http.filtered.md",
                extension="md",
                run_id=run_id,
                objective=workflow["objective"],
                filtered=True,
            )
            _verify_http_download(
                base_url,
                f"/api/run-replay/{run_id}/report.html",
                temporary_dir / "report.http.html",
                extension="html",
                run_id=run_id,
                objective=workflow["objective"],
            )
        finally:
            _stop_server(server)

    print("执行命令：")
    for command in executed_commands:
        print(f"  {command}")
    print(
        "核验通过：失败运行详情、Markdown/HTML 报告导出及步骤筛选，"
        "且未泄露环境变量名或哨兵值。"
    )
    print(f"临时运行记录与报告已清理（目录位于 {temporary_root} 下）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
