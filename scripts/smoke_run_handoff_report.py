#!/usr/bin/env python3
"""通过真实 CLI、HTTP 服务和浏览器验证运行交接报告导出。"""

from __future__ import annotations

import argparse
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
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SUCCESS_STEP = "prepare"
ARTIFACT_STEP = "write_artifact"
FAILED_STEP = "unavailable_dependency"
UNSTARTED_STEP = "blocked_followup"
SUCCESS_OBJECTIVE = "验证成功运行的交接摘要、实际事件和文件产物。"
FAILURE_OBJECTIVE = "验证失败运行的交接摘要、实际事件和文件产物。"
SUCCESS_OUTPUT = "Prepared run-handoff smoke context."
ARTIFACT_NAME = "handoff-evidence.txt"
ARTIFACT_CONTENT = "Artifact created by the run-handoff smoke test.\n"
FAILURE_CAPABILITY = "run-handoff-smoke-unavailable-capability"
SENSITIVE_ENVIRONMENT = {
    name: f"RUN_HANDOFF_SMOKE_SENTINEL_{name}_VALUE"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "CUSTOM_SECRET",
    )
}


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    for name, value in SENSITIVE_ENVIRONMENT.items():
        environment[name] = value
    return environment


def _redact(text: str) -> str:
    for value in SENSITIVE_ENVIRONMENT.values():
        text = text.replace(value, "[redacted]")
    return text


def _run_cli(
    arguments: list[str], environment: dict[str, str], working_directory: Path
) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    completed = subprocess.run(
        command,
        cwd=working_directory,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    print(f"$ {shlex.join(command)}")
    print(f"exit code: {completed.returncode}")
    if completed.returncode:
        raise RuntimeError(
            f"命令失败（退出码 {completed.returncode}）：{shlex.join(command)}\n"
            f"{_redact(completed.stderr.strip() or completed.stdout.strip())}"
        )
    return completed.stdout


def _parse_json_object(output: str, source: str) -> dict[str, object]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{source} 未返回有效 JSON：{output!r}") from error
    if not isinstance(value, dict):
        raise RuntimeError(f"{source} 未返回 JSON 对象：{output!r}")
    return value


def _snapshot_store(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _snapshot_stores(runs: Path, artifacts: Path) -> dict[str, dict[str, bytes]]:
    return {
        "runs": _snapshot_store(runs),
        "artifacts": _snapshot_store(artifacts),
    }


def _assert_stores_unchanged(
    before: dict[str, dict[str, bytes]],
    after: dict[str, dict[str, bytes]],
    export_source: str,
) -> None:
    assert after == before, f"{export_source}交接报告修改了 run-replay 或 run-replay-artifacts 存储"


def _print_report_sample(label: str, report: str) -> None:
    print(f"\n--- {label} sample ---")
    print(_redact(report).rstrip())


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
    output_lines: queue.Queue[str | None] = queue.Queue()

    def collect_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output_lines.put(line)
        output_lines.put(None)

    threading.Thread(target=collect_output, daemon=True).start()
    captured: list[str] = []
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        try:
            line = output_lines.get(timeout=min(0.1, deadline - time.monotonic()))
        except queue.Empty:
            continue
        if line is None:
            break
        captured.append(line)
        match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
        if match:
            return process, f"http://127.0.0.1:{match.group(1)}"

    output = "".join(captured).strip()
    if process.poll() is None:
        output = output or "30 秒内没有收到启动输出"
    else:
        output = output or f"进程以退出码 {process.returncode} 结束"
    _stop_server(process)
    raise RuntimeError(f"本地工作区应用未能启动：{output[-1000:]}")


def _stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _download_report(base_url: str, run_id: str) -> tuple[bytes, object, int]:
    path = f"/api/run-replay/{run_id}/handoff.md"
    request = Request(base_url + path, headers={"Accept": "text/markdown"})
    print(f"GET {base_url}{path}")
    try:
        with urlopen(request, timeout=15) as response:
            print(f"HTTP status: {response.status}")
            return response.read(), response.headers, response.status
    except HTTPError as error:
        print(f"HTTP status: {error.code}")
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{_redact(detail)}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def _browser_download_report(
    base_url: str,
    run_id: str,
    evidence_dir: Path,
    expected_report: bytes,
) -> dict[str, object]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise RuntimeError(
            "网页下载冒烟需要 Playwright；请运行 "
            "`python -m pip install -e '.[dev,browser]'` 和 "
            "`python -m playwright install chromium`"
        ) from error

    page_errors: list[str] = []
    console_errors: list[str] = []
    failed_requests: list[str] = []
    http_errors: list[dict[str, object]] = []
    page_url = f"{base_url}/run-replay/{run_id}"
    expected_href = f"/api/run-replay/{run_id}/handoff.md"
    browser_download_path = evidence_dir / "failed-browser-download.md"
    screenshot_path = evidence_dir / "handoff-download.png"
    verification_path = evidence_dir / "browser-verification.json"
    for path in (browser_download_path, screenshot_path, verification_path):
        path.unlink(missing_ok=True)

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as error:
            raise RuntimeError(
                "无法启动 Chromium；请运行 `python -m playwright install chromium`"
            ) from error
        try:
            page = browser.new_page(
                accept_downloads=True,
                viewport={"width": 1440, "height": 1000},
            )
            page.on("pageerror", lambda error: page_errors.append(_redact(str(error))))
            page.on(
                "console",
                lambda message: console_errors.append(_redact(message.text))
                if message.type == "error"
                else None,
            )
            page.on(
                "requestfailed",
                lambda request: failed_requests.append(
                    _redact(f"{request.method} {request.url}: {request.failure}")
                ),
            )

            def record_response(response: object) -> None:
                response_url = response.url
                if response.status >= 400:
                    http_errors.append(
                        {
                            "url": _redact(response_url),
                            "status": response.status,
                        }
                    )

            page.on("response", record_response)
            response = page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
            assert response is not None and response.status == 200, (
                f"运行详情页未成功加载：HTTP {response.status if response else '无响应'}"
            )
            handoff_link = page.locator("#run-handoff-report")
            handoff_link.wait_for(state="visible", timeout=15000)
            href = handoff_link.get_attribute("href")
            assert href == expected_href, f"网页交接下载链接不正确：{href!r}"

            with page.expect_download(timeout=15000) as download_info:
                handoff_link.click()
            download = download_info.value
            failure = download.failure()
            download.save_as(browser_download_path)
            page.screenshot(path=screenshot_path, full_page=True)

            browser_url = f"{base_url}{expected_href}"
            browser_response = page.request.get(
                browser_url,
                headers={"Accept": "text/markdown"},
                timeout=15000,
            )
            response_headers = browser_response.headers
            browser_response_body = browser_response.body()
            downloaded_bytes = browser_download_path.read_bytes()
            result: dict[str, object] = {
                "run_id": run_id,
                "page_url": page_url,
                "page_status": response.status,
                "handoff_href": href,
                "download": {
                    "url": download.url,
                    "filename": download.suggested_filename,
                    "failure": failure,
                    "response_status": browser_response.status,
                    "content_type": response_headers.get("content-type"),
                    "content_disposition": response_headers.get("content-disposition"),
                    "content_length": response_headers.get("content-length"),
                    "bytes": len(downloaded_bytes),
                    "matches_cli_report": downloaded_bytes == expected_report,
                    "response_matches_download": browser_response_body == downloaded_bytes,
                },
                "checks": {
                    "page_errors": page_errors,
                    "console_errors": console_errors,
                    "failed_requests": failed_requests,
                    "http_error_responses": http_errors,
                },
                "evidence": {
                    "downloaded_report": browser_download_path.name,
                    "screenshot": screenshot_path.name,
                },
            }
            expected_filename = f"workflow-run-{run_id}-handoff.md"
            assert failure is None, f"浏览器下载失败：{failure}"
            assert download.url == browser_url, f"浏览器下载 URL 不正确：{download.url}"
            assert download.suggested_filename == expected_filename, (
                f"浏览器下载文件名不正确：{download.suggested_filename}"
            )
            assert browser_response.url == browser_url, (
                f"浏览器交接请求 URL 不正确：{browser_response.url}"
            )
            assert browser_response.status == 200, (
                f"浏览器交接下载返回 HTTP {browser_response.status}"
            )
            assert response_headers.get("content-type") == "text/markdown; charset=utf-8", (
                f"浏览器下载 Content-Type 不正确：{response_headers.get('content-type')}"
            )
            assert response_headers.get("content-disposition") == (
                f"attachment; filename*=UTF-8''{expected_filename}"
            ), f"浏览器下载 Content-Disposition 不正确：{response_headers.get('content-disposition')}"
            assert response_headers.get("content-length") == str(len(browser_response_body)), (
                "浏览器下载 Content-Length 与响应大小不一致"
            )
            assert downloaded_bytes == expected_report, "浏览器下载内容与 CLI 报告字节不一致"
            assert browser_response_body == downloaded_bytes, "浏览器响应与保存的下载字节不一致"
            assert browser_download_path.is_file(), "浏览器未保存交接报告文件"
            assert screenshot_path.is_file(), "未保存浏览器下载截图"
            assert not page_errors, f"浏览器页面错误：{page_errors!r}"
            assert not console_errors, f"浏览器控制台错误：{console_errors!r}"
            assert not failed_requests, f"浏览器请求失败：{failed_requests!r}"
            assert not http_errors, f"浏览器请求收到错误 HTTP 状态：{http_errors!r}"
            assert result["download"]["matches_cli_report"] is True
            assert result["download"]["response_matches_download"] is True
            result["result"] = "passed"
            verification_path.write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return result
        finally:
            browser.close()


def _assert_no_sensitive_environment(report: str) -> None:
    folded_report = report.casefold()
    leaked_names = [name for name in SENSITIVE_ENVIRONMENT if name.casefold() in folded_report]
    leaked_values = [value for value in SENSITIVE_ENVIRONMENT.values() if value in report]
    assert not leaked_names, f"交接报告包含敏感环境变量名：{', '.join(leaked_names)}"
    assert not leaked_values, "交接报告包含合成敏感值"


def _verify_report(report: str, run_id: str) -> None:
    assert report.startswith("# 运行交接报告\n"), "交接报告标题不正确"
    assert run_id in report, "交接报告不属于本次运行"
    assert FAILURE_OBJECTIVE in report, "交接报告缺少任务目标"
    assert "- 状态：失败" in report, "交接报告缺少运行失败状态"

    output_section = report.split("## 已完成输出\n", 1)[1].split("\n## ", 1)[0]
    assert SUCCESS_STEP in output_section, "交接报告缺少成功步骤输出"
    assert SUCCESS_OUTPUT in output_section, "交接报告缺少成功步骤的公开输出"
    assert "[redacted]" in output_section, "交接报告未脱敏步骤输出中的凭据"

    timeline_section = report.split("## 实际执行时间线\n", 1)[1].split("\n## ", 1)[0]
    expected_events = [SUCCESS_STEP, ARTIFACT_STEP]
    event_positions = [timeline_section.index(f"步骤 {step}") for step in expected_events]
    assert event_positions == sorted(event_positions), "实际时间线步骤顺序不正确"
    for order, step in enumerate(expected_events, 1):
        assert f"顺序 {order}" in timeline_section, f"实际时间线缺少步骤顺序 {order}"
        assert f"步骤 {step}" in timeline_section, f"实际时间线缺少步骤 {step}"
    assert FAILED_STEP not in timeline_section, "实际时间线包含未启动的失败步骤"

    failure_section = report.split("## 失败步骤\n", 1)[1].split("\n## ", 1)[0]
    assert FAILED_STEP in failure_section, "交接报告缺少失败步骤"
    assert FAILURE_CAPABILITY in failure_section, "交接报告缺少失败原因"
    assert UNSTARTED_STEP not in timeline_section, "实际时间线包含未启动的后续步骤"
    assert UNSTARTED_STEP not in failure_section, "失败步骤列表包含未启动的后续步骤"

    artifact_section = report.split("## 文件产物\n", 1)[1]
    assert f"- {ARTIFACT_NAME}：`{ARTIFACT_NAME}`" in artifact_section, (
        "交接报告缺少文件产物名称和路径"
    )
    assert "- 缺失产物：无" in artifact_section, "交接报告未确认产物可读取"
    _assert_no_sensitive_environment(report)


def _verify_success_report(report: str, run_id: str) -> None:
    assert report.startswith("# 运行交接报告\n"), "交接报告标题不正确"
    assert run_id in report, "交接报告不属于本次运行"
    assert SUCCESS_OBJECTIVE in report, "交接报告缺少任务目标"
    assert "- 状态：成功" in report, "交接报告缺少运行成功状态"

    output_section = report.split("## 已完成输出\n", 1)[1].split("\n## ", 1)[0]
    assert SUCCESS_STEP in output_section, "交接报告缺少成功步骤输出"
    assert SUCCESS_OUTPUT in output_section, "交接报告缺少成功步骤的公开输出"
    assert "[redacted]" in output_section, "交接报告未脱敏步骤输出中的凭据"

    timeline_section = report.split("## 实际执行时间线\n", 1)[1].split("\n## ", 1)[0]
    expected_events = [SUCCESS_STEP, ARTIFACT_STEP]
    event_positions = [timeline_section.index(f"步骤 {step}") for step in expected_events]
    assert event_positions == sorted(event_positions), "实际时间线步骤顺序不正确"
    for order, step in enumerate(expected_events, 1):
        assert f"顺序 {order}" in timeline_section, f"实际时间线缺少步骤顺序 {order}"
        assert f"步骤 {step}" in timeline_section, f"实际时间线缺少步骤 {step}"

    failure_section = report.split("## 失败步骤\n", 1)[1].split("\n## ", 1)[0]
    assert failure_section.strip() == "没有失败或超时步骤。", "成功报告包含失败步骤"
    artifact_section = report.split("## 文件产物\n", 1)[1]
    assert f"- {ARTIFACT_NAME}：`{ARTIFACT_NAME}`" in artifact_section, (
        "交接报告缺少文件产物名称和路径"
    )
    assert "- 缺失产物：无" in artifact_section, "交接报告未确认产物可读取"
    _assert_no_sensitive_environment(report)


def _verify_report_without_saved_error(report: str, run_id: str) -> None:
    assert report.startswith("# 运行交接报告\n"), "交接报告标题不正确"
    assert run_id in report, "交接报告不属于本次运行"
    assert "- 状态：失败" in report, "交接报告缺少运行失败状态"
    assert FAILED_STEP in report, "交接报告缺少失败步骤"
    assert "历史运行记录未保存错误信息" in report, "交接报告缺少未保存错误提示"
    assert FAILURE_CAPABILITY not in report, "未保存错误报告包含当前失败原因"
    timeline_section = report.split("## 实际执行时间线\n", 1)[1].split("\n## ", 1)[0]
    failure_section = report.split("## 失败步骤\n", 1)[1].split("\n## ", 1)[0]
    assert UNSTARTED_STEP not in timeline_section, "实际时间线包含未启动的后续步骤"
    assert UNSTARTED_STEP not in failure_section, "失败步骤列表包含未启动的后续步骤"
    artifact_section = report.split("## 文件产物\n", 1)[1]
    assert f"- {ARTIFACT_NAME}：`{ARTIFACT_NAME}`" in artifact_section, (
        "交接报告缺少文件产物名称和相对路径"
    )
    assert "- 缺失产物：无" in artifact_section, "交接报告未确认产物可读取"
    _assert_no_sensitive_environment(report)


def _verify_report_with_missing_artifact(report: str, run_id: str) -> None:
    _verify_report(report, run_id)
    artifact_section = report.split("## 文件产物\n", 1)[1]
    assert "缺失文件产物：handoff-evidence.txt" in artifact_section, (
        "交接报告未明确提示未保存的文件产物"
    )
    assert "- 缺失产物：无" not in artifact_section, "缺失文件产物报告错误标记为无缺失"


def _create_run(
    workflow: dict[str, object],
    workflow_path: Path,
    runs: Path,
    artifacts: Path,
    environment: dict[str, str],
    working_directory: Path,
    expected_status: str,
) -> str:
    workflow_path.write_text(
        json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    created = _parse_json_object(
        _run_cli(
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
            working_directory,
        ),
        "run-replay create",
    )
    run_id = created.get("run_id")
    assert isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id), (
        f"create 未返回有效运行 ID：{run_id!r}"
    )
    assert created.get("status") == expected_status, (
        f"运行状态与预期不符：{created!r}"
    )
    return run_id


def _verify_artifact(temporary_dir: Path, run_id: str) -> None:
    artifact_path = temporary_dir / "workflow-output" / run_id / ARTIFACT_NAME
    assert artifact_path.is_file(), "工作流未生成实际文件产物"
    assert artifact_path.read_bytes() == ARTIFACT_CONTENT.encode("utf-8"), (
        "工作流文件产物内容不正确"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="验证成功和失败运行的交接报告导出")
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        default=ROOT / ".smoke" / "run-handoff-report",
        help="保留报告样例、浏览器下载和检查结果的目录",
    )
    arguments = parser.parse_args()
    evidence_dir = arguments.evidence_dir.expanduser().resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    environment = _environment()
    temporary_root = Path(
        os.environ.get("TMPDIR") or tempfile.gettempdir()
    ).expanduser().resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="run-handoff-report-", dir=temporary_root
    ) as temporary:
        temporary_dir = Path(temporary).resolve()
        data_dir = temporary_dir / "data"
        runs = data_dir / "run-replay"
        artifacts = data_dir / "run-replay-artifacts"
        shared_tasks = [
            {
                "id": SUCCESS_STEP,
                "payload": {
                    "operation": "copy",
                    "input": (
                        f"{SUCCESS_OUTPUT} "
                        f"OMNIAGENT_API_KEY={SENSITIVE_ENVIRONMENT['OMNIAGENT_API_KEY']}"
                    ),
                },
            },
            {
                "id": ARTIFACT_STEP,
                "depends_on": [SUCCESS_STEP],
                "payload": {
                    "operation": "write_file",
                    "filename": ARTIFACT_NAME,
                    "input": ARTIFACT_CONTENT,
                },
            },
        ]
        success_workflow = {
            "schema_version": 1,
            "id": "run-handoff-report-success-smoke",
            "objective": SUCCESS_OBJECTIVE,
            "max_concurrency": 1,
            "tasks": shared_tasks,
        }
        failure_workflow = {
            "schema_version": 1,
            "id": "run-handoff-report-failure-smoke",
            "objective": FAILURE_OBJECTIVE,
            "max_concurrency": 1,
            "tasks": [
                *shared_tasks,
                {
                    "id": FAILED_STEP,
                    "depends_on": [ARTIFACT_STEP],
                    "required_capabilities": [FAILURE_CAPABILITY],
                    "payload": {"operation": "copy", "input": "must not run"},
                },
                {
                    "id": UNSTARTED_STEP,
                    "depends_on": [FAILED_STEP],
                    "payload": {"operation": "copy", "input": "must not run"},
                },
            ],
        }
        success_run_id = _create_run(
            success_workflow,
            temporary_dir / "success-workflow.json",
            runs,
            artifacts,
            environment,
            temporary_dir,
            "succeeded",
        )
        _verify_artifact(temporary_dir, success_run_id)

        success_report_path = evidence_dir / "successful-handoff.md"
        before_cli_export = _snapshot_stores(runs, artifacts)
        export_result = _parse_json_object(
            _run_cli(
                [
                    "run-report",
                    success_run_id,
                    "--handoff",
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                    "--output",
                    str(success_report_path),
                ],
                environment,
                temporary_dir,
            ),
            "run-report --handoff",
        )
        assert export_result.get("运行编号") == success_run_id, (
            f"CLI 导出返回了错误的运行编号：{export_result!r}"
        )
        assert export_result.get("报告文件") == str(success_report_path), (
            f"CLI 导出返回了错误的报告路径：{export_result!r}"
        )
        assert success_report_path.is_file(), "CLI 未保存交接报告"
        success_report = success_report_path.read_text(encoding="utf-8")
        _verify_success_report(success_report, success_run_id)
        _print_report_sample("successful CLI handoff report", success_report)
        _assert_stores_unchanged(
            before_cli_export,
            _snapshot_stores(runs, artifacts),
            "CLI 导出",
        )

        failed_run_id = _create_run(
            failure_workflow,
            temporary_dir / "failure-workflow.json",
            runs,
            artifacts,
            environment,
            temporary_dir,
            "failed",
        )
        _verify_artifact(temporary_dir, failed_run_id)

        failed_cli_report_path = evidence_dir / "failed-handoff.md"
        before_failed_cli_export = _snapshot_stores(runs, artifacts)
        failed_export_result = _parse_json_object(
            _run_cli(
                [
                    "run-report",
                    failed_run_id,
                    "--handoff",
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                    "--output",
                    str(failed_cli_report_path),
                ],
                environment,
                temporary_dir,
            ),
            "failed run-report --handoff",
        )
        assert failed_export_result.get("运行编号") == failed_run_id, (
            f"失败运行 CLI 导出返回了错误的运行编号：{failed_export_result!r}"
        )
        assert failed_export_result.get("报告文件") == str(failed_cli_report_path), (
            f"失败运行 CLI 导出返回了错误的报告路径：{failed_export_result!r}"
        )
        assert failed_cli_report_path.is_file(), "CLI 未保存失败运行交接报告"
        failed_cli_report = failed_cli_report_path.read_text(encoding="utf-8")
        _verify_report(failed_cli_report, failed_run_id)
        _print_report_sample("failed CLI handoff report", failed_cli_report)
        _assert_stores_unchanged(
            before_failed_cli_export,
            _snapshot_stores(runs, artifacts),
            "失败运行 CLI 导出",
        )
        failed_cli_bytes = failed_cli_report.encode("utf-8")

        server, base_url = _start_server(data_dir, environment)
        try:
            before_http_export = _snapshot_stores(runs, artifacts)
            body, headers, status = _download_report(base_url, failed_run_id)
            assert status == 200, f"handoff 下载返回 HTTP {status}"
            assert headers.get("Content-Type") == "text/markdown; charset=utf-8", (
                f"Content-Type 不正确：{headers.get('Content-Type')}"
            )
            expected_filename = f"workflow-run-{failed_run_id}-handoff.md"
            expected_disposition = (
                f"attachment; filename*=UTF-8''{expected_filename}"
            )
            assert headers.get("Content-Disposition") == expected_disposition, (
                f"Content-Disposition 不正确：{headers.get('Content-Disposition')}"
            )
            assert headers.get("Content-Length") == str(len(body)), (
                "Content-Length 与实际下载大小不一致"
            )

            download_path = temporary_dir / expected_filename
            download_path.write_bytes(body)
            assert download_path.is_file(), "HTTP 下载文件未保存"
            report = download_path.read_text(encoding="utf-8")
            assert report.encode("utf-8") == body, "保存的报告与 HTTP 响应字节不一致"
            _verify_report(report, failed_run_id)
            assert body == failed_cli_bytes, "HTTP 下载内容与失败运行 CLI 报告字节不一致"
            _print_report_sample("failed HTTP handoff report", report)

            _assert_stores_unchanged(
                before_http_export,
                _snapshot_stores(runs, artifacts),
                "HTTP 下载",
            )

            browser_result = _browser_download_report(
                base_url,
                failed_run_id,
                evidence_dir,
                failed_cli_bytes,
            )
            browser_download_path = evidence_dir / "failed-browser-download.md"
            browser_report = browser_download_path.read_text(encoding="utf-8")
            _verify_report(browser_report, failed_run_id)
            _assert_no_sensitive_environment(browser_report)
            assert browser_result["download"]["matches_cli_report"] is True
            _print_report_sample("failed browser handoff report", browser_report)
        finally:
            _stop_server(server)

        missing_artifact_path = (
            temporary_dir / "workflow-output" / failed_run_id / ARTIFACT_NAME
        )
        assert missing_artifact_path.is_file(), "删除前未找到失败运行的文件产物"
        missing_artifact_path.unlink()
        assert not missing_artifact_path.exists(), "未能删除失败运行的文件产物"
        missing_artifact_report_path = evidence_dir / "failed-handoff-missing-artifact.md"
        before_missing_artifact_export = _snapshot_stores(runs, artifacts)
        missing_artifact_export = _parse_json_object(
            _run_cli(
                [
                    "run-report",
                    failed_run_id,
                    "--handoff",
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                    "--output",
                    str(missing_artifact_report_path),
                ],
                environment,
                temporary_dir,
            ),
            "failed run-report --handoff with missing artifact",
        )
        assert missing_artifact_export.get("运行编号") == failed_run_id, (
            f"缺失产物导出返回了错误的运行编号：{missing_artifact_export!r}"
        )
        assert missing_artifact_report_path.is_file(), "CLI 未保存缺失产物交接报告"
        missing_artifact_report = missing_artifact_report_path.read_text(encoding="utf-8")
        _verify_report_with_missing_artifact(missing_artifact_report, failed_run_id)
        _print_report_sample("failed CLI handoff report with missing artifact", missing_artifact_report)
        _assert_stores_unchanged(
            before_missing_artifact_export,
            _snapshot_stores(runs, artifacts),
            "缺失产物 CLI 导出",
        )

        record_path = runs / f"{failed_run_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        failure_outcome = next(
            outcome
            for outcome in record["outcomes"]["outcomes"]
            if outcome.get("task_id") == FAILED_STEP
        )
        failure_outcome.pop("error")
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        missing_error_report_path = evidence_dir / "failed-handoff-unsaved-error.md"
        missing_error_export = _parse_json_object(
            _run_cli(
                [
                    "run-report",
                    failed_run_id,
                    "--handoff",
                    "--runs",
                    str(runs),
                    "--artifacts",
                    str(artifacts),
                    "--output",
                    str(missing_error_report_path),
                ],
                environment,
                temporary_dir,
            ),
            "failed run-report --handoff without saved error",
        )
        assert missing_error_export.get("运行编号") == failed_run_id, (
            f"未保存错误导出返回了错误的运行编号：{missing_error_export!r}"
        )
        assert missing_error_report_path.is_file(), "CLI 未保存未记录错误的交接报告"
        missing_error_report = missing_error_report_path.read_text(encoding="utf-8")
        _verify_report_without_saved_error(missing_error_report, failed_run_id)
        _print_report_sample("failed CLI handoff report without saved error", missing_error_report)

    verification = {
        "result": "passed",
        "success_run_id": success_run_id,
        "failure_run_id": failed_run_id,
        "cli_success_report": "successful-handoff.md",
        "cli_failure_report": "failed-handoff.md",
        "cli_failure_report_without_saved_error": "failed-handoff-unsaved-error.md",
        "cli_failure_report_with_missing_artifact": "failed-handoff-missing-artifact.md",
        "browser_failure_report": "failed-browser-download.md",
        "browser_screenshot": "handoff-download.png",
        "browser_verification": "browser-verification.json",
        "reports_match": {
            "failed_cli_http": True,
            "failed_cli_browser": True,
        },
    }
    summary_path = evidence_dir / "smoke-summary.json"
    summary_text = json.dumps(verification, ensure_ascii=False, indent=2) + "\n"
    _assert_no_sensitive_environment(summary_text)
    summary_path.write_text(summary_text, encoding="utf-8")
    print(f"evidence directory: {evidence_dir}")
    print("run-report CLI and HTTP handoff report smoke test passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"run-report handoff report smoke failed: {error}") from error
