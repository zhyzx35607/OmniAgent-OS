#!/usr/bin/env python3
"""验证模板库导入、创建工作流副本并运行的完整流程。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = ROOT / "examples" / "batch_workflow_runs" / "local-text-template.json"


def request(
    base: str, path: str, payload: object | None = None
) -> tuple[bytes, str]:
    body = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else None
    )
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.read(), response.headers.get("content-type", "")
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict:
    body, content_type = request(base, path, payload)
    if "json" not in content_type:
        raise RuntimeError(f"{path} 未返回 JSON：{content_type}")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise RuntimeError(f"{path} 未返回 JSON 对象")
    return result


def start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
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
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        output, _ = process.communicate(timeout=10)
        raise RuntimeError(f"本地工作区未能启动：{line}{output}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def wait_for_run(base: str, progress_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run = json_request(base, progress_url)["run"]
        if run.get("status") != "running":
            return run
        time.sleep(0.05)
    raise TimeoutError("模板工作流未在 30 秒内完成")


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

    with tempfile.TemporaryDirectory(prefix="workflow-templates-") as temporary:
        data_dir = Path(temporary) / "workspace"
        process, base = start_server(data_dir, environment)
        try:
            page, content_type = request(base, "/workflow-templates")
            if "text/html" not in content_type or "模板库" not in page.decode("utf-8"):
                raise RuntimeError("工作流模板库页面没有正确加载")

            source = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
            existing = json_request(base, "/api/workflow-templates")["templates"]
            if not any(template["id"] == source["id"] for template in existing):
                raise RuntimeError("内置本地文本模板没有出现在模板库中")

            imported = json_request(
                base, "/api/workflow-templates/import", {"template": source}
            )["template"]
            if imported["id"] == source["id"]:
                raise RuntimeError("导入已有模板时没有创建独立模板编号")
            listed = json_request(base, "/api/workflow-templates")["templates"]
            if not any(template["id"] == imported["id"] for template in listed):
                raise RuntimeError("导入的模板没有出现在模板库中")

            copied = json_request(
                base,
                f"/api/workflow-templates/{imported['id']}/workflows",
                {},
            )["workflow"]
            if copied["id"] == imported["workflow"]["id"]:
                raise RuntimeError("从模板创建的工作流没有使用独立编号")

            document = "模板库 smoke 输入：第一步保留正文，第二步添加整理标记。"
            started = json_request(
                base,
                f"/api/run-workflows/{copied['id']}/runs",
                {"values": {"prepare": document}},
            )
            run = wait_for_run(base, started["progress_url"])
            if run.get("status") != "succeeded":
                raise RuntimeError(f"模板工作流没有成功完成：{run.get('status')}")
            final_step = next(
                step for step in run["steps"] if step["step_id"] == "result"
            )
            expected = f"整理结果：{document}"
            if final_step.get("output") != expected:
                raise RuntimeError(
                    f"模板工作流输出不符：{final_step.get('output')!r}，预期 {expected!r}"
                )

            detail = json_request(base, started["result_url"])
            saved_step = next(
                step for step in detail["steps"] if step["step_id"] == "result"
            )
            if detail.get("status") != "succeeded" or saved_step.get("output") != expected:
                raise RuntimeError("已完成工作流的运行详情没有保存预期结果")
            detail_page, content_type = request(
                base, f"/run-replay/{started['run_id']}"
            )
            if "text/html" not in content_type or 'id="run-steps"' not in detail_page.decode(
                "utf-8"
            ):
                raise RuntimeError("工作流运行详情页面没有正确加载")

            print(
                "模板已导入并创建独立副本；工作流运行成功，"
                "进度 API、运行详情 API 与详情页均可查看预期输出。"
            )
            return 0
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"工作流模板冒烟验证失败：{error}") from error
