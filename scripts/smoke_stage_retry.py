#!/usr/bin/env python3
"""通过真实工作区 API 验证失败阶段重试与历史持久化。"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_ID = "smoke-stage-retry"
PREPARED_OUTPUT = "此输出应在阶段重试后保留。"


def request(
    base: str, path: str, payload: object | None = None
) -> tuple[int, bytes, object]:
    body = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else None
    )
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json, text/markdown", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.status, response.read(), response.headers
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict:
    _, body, headers = request(base, path, payload)
    content_type = headers.get("Content-Type", "")
    if "json" not in content_type:
        raise RuntimeError(f"{path} 未返回 JSON：{content_type}")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise RuntimeError(f"{path} 未返回 JSON 对象")
    return result


def start_server(
    data_dir: Path, environment: dict[str, str]
) -> tuple[subprocess.Popen, str]:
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
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and process.poll() is None:
        try:
            line = output_lines.get(timeout=min(0.1, deadline - time.monotonic()))
        except queue.Empty:
            continue
        if line is None:
            break
        captured.append(line)
        match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
        if match:
            return process, f"http://127.0.0.1:{match.group(1)}"

    detail = "".join(captured).strip()
    if process.poll() is None and not detail:
        detail = "10 秒内没有收到启动输出"
    elif not detail:
        detail = f"进程以退出码 {process.returncode} 结束"
    stop_server(process)
    raise RuntimeError(f"工作区应用未能启动：{detail[-1000:]}")


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for_run(base: str, progress_url: str, expected_status: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run = json_request(base, progress_url)["run"]
        if run.get("status") != "running":
            if run.get("status") != expected_status:
                raise RuntimeError(
                    f"工作流运行状态为 {run.get('status')!r}，预期 {expected_status!r}"
                )
            return run
        time.sleep(0.05)
    raise TimeoutError(f"工作流未在 30 秒内进入 {expected_status} 状态")


def steps_by_id(run: dict) -> dict[str, dict]:
    steps = run.get("steps")
    if not isinstance(steps, list):
        raise RuntimeError("工作流运行详情没有阶段列表")
    result = {
        step.get("step_id"): step
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("step_id"), str)
    }
    if set(result) != {"prepare", "publish"}:
        raise RuntimeError(f"工作流阶段不符：{sorted(result)}")
    return result


def verify_failed_attempt(run: dict) -> dict:
    steps = steps_by_id(run)
    prepare = steps["prepare"]
    publish = steps["publish"]
    if run.get("status") != "failed":
        raise RuntimeError("人为制造的文件系统冲突没有令工作流失败")
    if prepare.get("status") != "succeeded" or prepare.get("output") != PREPARED_OUTPUT:
        raise RuntimeError("失败前的 prepare 阶段没有成功保存预期输出")
    prepare_artifact = prepare.get("output_artifact")
    if not isinstance(prepare_artifact, dict):
        raise RuntimeError("成功的 prepare 阶段没有保存输出产物引用")
    if publish.get("status") != "failed":
        raise RuntimeError("文件写入阶段没有记录失败状态")
    attempts = publish.get("attempts")
    if not isinstance(attempts, list) or len(attempts) != 1:
        raise RuntimeError("失败阶段没有保存首次尝试记录")
    first = attempts[0]
    if first.get("kind") != "original" or first.get("status") != "failed":
        raise RuntimeError("首次尝试的类型或状态不符")
    return prepare_artifact


def verify_retry_history(
    run: dict, output_path: Path, prepare_artifact: dict
) -> None:
    steps = steps_by_id(run)
    prepare = steps["prepare"]
    publish = steps["publish"]
    if run.get("status") != "succeeded":
        raise RuntimeError(f"阶段重试后工作流未成功：{run.get('status')}")
    if prepare.get("status") != "succeeded" or prepare.get("output") != PREPARED_OUTPUT:
        raise RuntimeError("重试没有保留前置阶段的成功输出")
    if prepare.get("output_artifact") != prepare_artifact:
        raise RuntimeError("重试没有复用已成功 prepare 阶段的输出产物")
    publish_attempts = publish.get("attempts")
    if not isinstance(publish_attempts, list) or len(publish_attempts) != 2:
        raise RuntimeError("publish 阶段没有保留失败和重试两次尝试")
    expected_attempts = (
        (1, "original", "failed"),
        (2, "retry", "succeeded"),
    )
    for attempt, (number, kind, status) in zip(
        publish_attempts, expected_attempts, strict=True
    ):
        if (
            attempt.get("attempt") != number
            or attempt.get("kind") != kind
            or attempt.get("status") != status
        ):
            raise RuntimeError(f"publish 阶段尝试历史不符：{publish_attempts!r}")
    retries = run.get("retries")
    if not isinstance(retries, list):
        raise RuntimeError("运行详情没有保存重试历史")
    publish_history = [
        attempt
        for attempt in retries
        if isinstance(attempt, dict) and attempt.get("step_id") == "publish"
    ]
    if [attempt.get("status") for attempt in publish_history] != [
        "failed",
        "succeeded",
    ]:
        raise RuntimeError(f"运行级重试历史不符：{publish_history!r}")
    if not output_path.is_file() or output_path.read_text(encoding="utf-8") != PREPARED_OUTPUT:
        raise RuntimeError("publish 阶段没有写出预期文件内容")


def verify_report(base: str, run_id: str) -> None:
    path = f"/api/run-replay/{run_id}/report.md"
    _, body, headers = request(base, path)
    if headers.get("Content-Type") != "text/markdown; charset=utf-8":
        raise RuntimeError(f"{path} 返回了非预期内容类型：{headers.get('Content-Type')}")
    report = body.decode("utf-8")
    for expected in (
        "### 第 1 步：prepare",
        "### 第 2 步：publish",
        "第 1 次尝试（原始执行）：失败",
        "第 2 次尝试（重试）：成功",
        PREPARED_OUTPUT,
    ):
        if expected not in report:
            raise RuntimeError(f"Markdown 运行报告缺少预期内容：{expected}")


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)

    with tempfile.TemporaryDirectory(prefix="stage-retry-") as temporary:
        data_dir = Path(temporary) / "workspace"
        data_dir.mkdir(parents=True)
        output_root = data_dir / "workflow-output"
        output_root.write_text("冲突占位文件", encoding="utf-8")
        process, base = start_server(data_dir, environment)
        try:
            workflow = {
                "schema_version": 1,
                "id": WORKFLOW_ID,
                "name": "阶段重试冒烟工作流",
                "description": "验证失败阶段重试后会保留已有阶段结果和尝试历史。",
                "source_run_id": "stage-retry-smoke-source",
                "max_concurrency": 1,
                "tasks": [
                    {
                        "id": "prepare",
                        "payload": {"operation": "copy", "input": PREPARED_OUTPUT},
                    },
                    {
                        "id": "publish",
                        "depends_on": ["prepare"],
                        "payload": {
                            "operation": "write_file",
                            "filename": "published.txt",
                        },
                    },
                ],
                "input_fields": [],
            }
            created = json_request(
                base, "/api/run-workflows", {"workflow": workflow}
            )
            saved_workflow = created.get("workflow")
            if not isinstance(saved_workflow, dict) or saved_workflow.get("id") != WORKFLOW_ID:
                raise RuntimeError("工作流 API 没有保存冒烟工作流")

            started = json_request(
                base, f"/api/run-workflows/{WORKFLOW_ID}/runs", {"values": {}}
            )
            run_id = started.get("run_id")
            if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
                raise RuntimeError(f"工作流启动 API 返回了无效的运行编号：{run_id!r}")
            failed_run = wait_for_run(base, started["progress_url"], "failed")
            prepare_artifact = verify_failed_attempt(failed_run)

            output_root.unlink()
            output_root.mkdir()
            output_path = output_root / run_id / "published.txt"
            retried = json_request(
                base,
                f"/api/run-replay/{run_id}/retry",
                {"step_id": "publish"},
            )["run"]
            verify_retry_history(retried, output_path, prepare_artifact)
        finally:
            stop_server(process)

        process, base = start_server(data_dir, environment)
        try:
            detail = json_request(base, f"/api/run-replay/{run_id}")
            verify_retry_history(detail, output_path, prepare_artifact)
            verify_report(base, run_id)
        finally:
            stop_server(process)

    print("阶段重试 API、成功阶段保留、重试历史及重启后的运行报告均通过验证。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"阶段重试冒烟验证失败：{error}") from error
