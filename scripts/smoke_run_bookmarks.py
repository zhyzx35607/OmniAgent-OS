#!/usr/bin/env python3
"""通过正式服务入口验证运行收藏、筛选和重启后的持久化。"""

from __future__ import annotations

import json
import os
import re
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def json_request(
    base: str,
    path: str,
    *,
    method: str = "GET",
    payload: object | None = None,
) -> dict[str, Any]:
    """调用真实 HTTP API，并将错误响应转换成可读异常。"""

    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(base + path, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            content_type = response.headers.get("content-type", "")
            raw = response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {method} {path}：{error.reason}") from error
    if "json" not in content_type:
        raise RuntimeError(f"{method} {path} 未返回 JSON：{content_type}")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{method} {path} 返回了无效 JSON") from error
    if not isinstance(result, dict):
        raise RuntimeError(f"{method} {path} 未返回 JSON 对象")
    return result


def start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen[str], str]:
    """通过正式 omniagent CLI 启动服务，并读取它公布的随机端口。"""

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
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    output: list[str] = []
    deadline = time.monotonic() + 20
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            events = selector.select(timeout=min(0.5, deadline - time.monotonic()))
            if not events:
                continue
            line = process.stdout.readline()
            if not line:
                break
            output.append(line)
            match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
            if match:
                return process, f"http://127.0.0.1:{match.group(1)}"
    finally:
        selector.close()
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    raise RuntimeError("正式服务未能启动：" + "".join(output))


def stop_server(process: subprocess.Popen[str]) -> None:
    """结束服务子进程，避免冒烟失败时留下后台进程。"""

    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for_run(base: str, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 45
    terminal = {"completed", "succeeded", "failed", "cancelled"}
    while time.monotonic() < deadline:
        run = json_request(base, f"/api/runs/{run_id}")
        if run.get("status") in terminal:
            return run
        time.sleep(0.1)
    raise TimeoutError(f"运行 {run_id} 未在 45 秒内完成")


def wait_for_workflow_run(base: str, run_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 45
    terminal = {"succeeded", "failed", "cancelled"}
    progress_path = f"/api/run-workflows/runs/{run_id}/progress"
    while time.monotonic() < deadline:
        response = json_request(base, progress_path)
        run = response.get("run", response)
        if not isinstance(run, dict):
            raise RuntimeError(f"{progress_path} 未返回运行对象：{response!r}")
        if run.get("status") in terminal:
            return run
        time.sleep(0.1)
    raise TimeoutError(f"工作流运行 {run_id} 未在 45 秒内完成")


def list_runs(base: str, *, favorite: bool | None = None) -> list[dict[str, Any]]:
    path = "/api/runs"
    if favorite is not None:
        path += "?" + urlencode({"favorite": str(favorite).lower()})
    result = json_request(base, path)
    runs = result.get("runs")
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        raise RuntimeError(f"{path} 返回的 runs 不是对象列表：{result!r}")
    return runs


def list_workflow_runs(
    base: str, *, favorite: bool | None = None
) -> list[dict[str, Any]]:
    path = "/api/run-workflows/runs"
    if favorite is not None:
        path += "?" + urlencode({"favorite": str(favorite).lower()})
    result = json_request(base, path)
    runs = result.get("runs")
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        raise RuntimeError(f"{path} 返回的 runs 不是对象列表：{result!r}")
    return runs


def assert_favorite(run: dict[str, Any], expected: bool, context: str) -> None:
    actual = run.get("favorite", False)
    if actual is not expected:
        raise RuntimeError(f"{context}的 favorite 状态为 {actual!r}，预期 {expected!r}")


def set_favorite(base: str, run_id: str, favorite: bool) -> None:
    json_request(
        base,
        f"/api/runs/{run_id}/favorite",
        method="PATCH",
        payload={"favorite": favorite},
    )


def set_workflow_run_favorite(base: str, run_id: str, favorite: bool) -> None:
    json_request(
        base,
        f"/api/run-replay/{run_id}/favorite",
        method="PATCH",
        payload={"favorite": favorite},
    )


def build_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    # 本地文本提供方让冒烟运行无需外部模型服务或凭据。
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)
    return environment


def verify_folder_task_favorites(base: str) -> str:
    """保留 folder-task 运行的收藏持久化覆盖。"""

    created = json_request(
        base,
        "/api/runs",
        method="POST",
        payload={
            "instruction": "请保留文档内容并返回简短摘要。",
            "documents": [
                {
                    "path": "bookmark-smoke.txt",
                    "content": "收藏运行 smoke 输入。",
                }
            ],
        },
    )
    run_id = created.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise RuntimeError(f"创建 folder-task 运行没有返回 run_id：{created!r}")
    run = wait_for_run(base, run_id)
    if run.get("status") not in {"completed", "succeeded"}:
        raise RuntimeError(f"创建的 folder-task 运行未成功完成：{run.get('status')}")
    assert_favorite(run, False, "新 folder-task 运行")

    listed = list_runs(base)
    if run_id not in {item.get("run_id") for item in listed}:
        raise RuntimeError("GET /api/runs 没有列出刚创建的 folder-task 运行")

    set_favorite(base, run_id, True)
    favorite_runs = list_runs(base, favorite=True)
    if run_id not in {item.get("run_id") for item in favorite_runs}:
        raise RuntimeError("folder-task 收藏后 favorite=true 筛选没有返回目标运行")
    assert_favorite(
        json_request(base, f"/api/runs/{run_id}"), True, "收藏后的 folder-task 详情"
    )
    return run_id


def create_and_verify_workflow_favorites(base: str) -> str:
    """通过服务 API 创建、启动并验证一个可离线执行的 DAG。"""

    fixture_path = ROOT / "examples" / "run-replay" / "workflow.json"
    workflow = json.loads(fixture_path.read_text(encoding="utf-8"))
    workflow["name"] = "运行收藏冒烟工作流"
    workflow["description"] = workflow.pop("objective", "")
    workflow["source_run_id"] = "bookmark-smoke-source"
    created = json_request(
        base,
        "/api/run-workflows",
        method="POST",
        payload={"workflow": workflow},
    )
    saved_workflow = created.get("workflow")
    if not isinstance(saved_workflow, dict):
        raise RuntimeError(f"创建 run-workflow 没有返回工作流：{created!r}")
    workflow_id = saved_workflow.get("id")
    if workflow_id != workflow["id"]:
        raise RuntimeError(f"保存的工作流 ID 不匹配：{saved_workflow!r}")

    started = json_request(
        base,
        f"/api/run-workflows/{workflow_id}/runs",
        method="POST",
        payload={"values": {}},
    )
    run_id = started.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise RuntimeError(f"启动 run-workflow 没有返回 run_id：{started!r}")
    completed = wait_for_workflow_run(base, run_id)
    if completed.get("status") != "succeeded":
        raise RuntimeError(f"创建的 DAG 运行未成功完成：{completed.get('status')}")

    detail_path = f"/api/run-replay/{run_id}"
    detail = json_request(base, detail_path)
    if detail.get("status") != "succeeded":
        raise RuntimeError(f"run-replay 详情未显示成功：{detail.get('status')}")
    assert_favorite(detail, False, "新 DAG 运行详情")
    listed = list_workflow_runs(base)
    if run_id not in {item.get("run_id") for item in listed}:
        raise RuntimeError("GET /api/run-workflows/runs 没有列出刚创建的 DAG 运行")

    set_workflow_run_favorite(base, run_id, True)
    favorite_runs = list_workflow_runs(base, favorite=True)
    if run_id not in {item.get("run_id") for item in favorite_runs}:
        raise RuntimeError("DAG 收藏后 favorite=true 筛选没有返回目标运行")
    assert_favorite(
        json_request(base, detail_path), True, "收藏后的 DAG 运行详情"
    )
    return run_id


def verify_workflow_favorite_persistence(base: str, run_id: str) -> None:
    detail_path = f"/api/run-replay/{run_id}"
    persisted = json_request(base, detail_path)
    assert_favorite(persisted, True, "重启后的 DAG 运行详情")
    persisted_favorites = list_workflow_runs(base, favorite=True)
    if run_id not in {item.get("run_id") for item in persisted_favorites}:
        raise RuntimeError("重启后 workflow-run favorite=true 筛选没有保留目标运行")

    set_workflow_run_favorite(base, run_id, False)
    unfavorited = json_request(base, detail_path)
    assert_favorite(unfavorited, False, "取消收藏后的 DAG 运行详情")
    remaining = list_workflow_runs(base, favorite=True)
    if run_id in {item.get("run_id") for item in remaining}:
        raise RuntimeError("取消 DAG 收藏后 favorite=true 筛选仍返回目标运行")


def verify_folder_task_favorite_persistence(base: str, run_id: str) -> None:
    detail_path = f"/api/runs/{run_id}"
    persisted = json_request(base, detail_path)
    assert_favorite(persisted, True, "重启后的 folder-task 详情")
    persisted_favorites = list_runs(base, favorite=True)
    if run_id not in {item.get("run_id") for item in persisted_favorites}:
        raise RuntimeError("重启后 folder-task favorite=true 筛选没有保留目标运行")

    set_favorite(base, run_id, False)
    unfavorited = json_request(base, detail_path)
    assert_favorite(unfavorited, False, "取消收藏后的 folder-task 详情")
    remaining = list_runs(base, favorite=True)
    if run_id in {item.get("run_id") for item in remaining}:
        raise RuntimeError("取消 folder-task 收藏后 favorite=true 筛选仍返回目标运行")


def main() -> int:
    environment = build_environment()
    process: subprocess.Popen[str] | None = None
    with tempfile.TemporaryDirectory(prefix="run-bookmarks-") as temporary:
        data_dir = Path(temporary) / "workspace"
        try:
            process, base = start_server(data_dir, environment)
            folder_run_id = verify_folder_task_favorites(base)
            workflow_run_id = create_and_verify_workflow_favorites(base)

            stop_server(process)
            process = None
            process, restarted_base = start_server(data_dir, environment)
            verify_folder_task_favorite_persistence(restarted_base, folder_run_id)
            verify_workflow_favorite_persistence(restarted_base, workflow_run_id)
            print(
                "folder-task 与 DAG 运行收藏、筛选、详情、重启持久化及取消收藏均验证通过。"
            )
            return 0
        finally:
            if process is not None:
                stop_server(process)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"运行收藏冒烟验证失败：{error}") from error
