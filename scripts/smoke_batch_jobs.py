#!/usr/bin/env python3
"""验证 CSV 批次从网页预览、映射到真实任务、失败隔离和导出的完整流程。"""

from __future__ import annotations

import csv
import io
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
SAMPLE_RECIPE = ROOT / "examples/batch_jobs/local-text.json"
SAMPLE_CSV = ROOT / "examples/batch_jobs/rows.csv"


def request(base: str, path: str, payload: object | None = None) -> tuple[bytes, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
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
        detail = error.read().decode(errors="replace")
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
        raise RuntimeError(f"文件任务应用未能启动：{line.strip()}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def wait_batch(base: str, batch_id: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        batch = json_request(base, f"/api/batch-jobs/{batch_id}")
        if batch.get("status") in {"completed", "completed_with_errors", "stopped"}:
            return batch
        time.sleep(0.05)
    raise TimeoutError(f"批次 {batch_id} 未在时限内结束")


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OMNIAGENT_PROVIDER",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)
    scratch = ROOT / ".test-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="batch-jobs-smoke-", dir=scratch) as temporary:
        work = Path(temporary)
        data_dir = work / "workspace"
        import_result = subprocess.run(
            [
                sys.executable,
                "-m",
                "omniagent.cli",
                "recipe",
                "import",
                str(SAMPLE_RECIPE),
                "--store",
                str(data_dir / "task-recipes"),
            ],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if import_result.returncode:
            raise RuntimeError(f"导入示例工作流失败：{import_result.stderr.strip()}")

        process, base = start_server(data_dir, environment)
        try:
            page, content_type = request(base, "/batch-jobs")
            if "text/html" not in content_type or "确认映射并启动批次" not in page.decode("utf-8"):
                raise RuntimeError("CSV 批次入口页面没有正确加载")
            workflows = json_request(base, "/api/batch-jobs/workflows")["workflows"]
            if not any(item["id"] == "local-text" for item in workflows):
                raise RuntimeError("示例工作流没有出现在已有工作流列表中")

            csv_text = SAMPLE_CSV.read_text(encoding="utf-8")
            preview = json_request(
                base,
                "/api/batch-jobs/preview",
                {
                    "workflow_id": "local-text",
                    "csv_text": csv_text,
                    "mapping": {"document": "text"},
                    "id_column": "id",
                },
            )
            if preview["row_count"] != 3 or preview["mapping"] != {"document": "text"}:
                raise RuntimeError(f"CSV 预览或字段映射错误：{preview}")

            batch = json_request(
                base,
                "/api/batch-jobs",
                {
                    "workflow_id": "local-text",
                    "csv_text": csv_text,
                    "source_name": SAMPLE_CSV.name,
                    "mapping": {"document": "text"},
                    "id_column": "id",
                },
            )
            batch_id = batch["id"]
            json_request(base, f"/api/batch-jobs/{batch_id}/start", {"provider": "local-text"})
            batch = wait_batch(base, batch_id)
            rows = batch["rows"]
            if [row["status"] for row in rows] != ["completed", "completed", "failed"]:
                states = [(row["row_id"], row["status"]) for row in rows]
                raise RuntimeError(f"单行失败隔离不符合预期：{states}")

            for row in rows:
                detail = json_request(base, row["task_url"])
                if detail.get("run_id") != row["task_id"] or detail.get("status") != row["status"]:
                    raise RuntimeError(f"真实任务详情与批次状态不一致：{row} / {detail}")
                if row["status"] == "completed":
                    result, _ = request(base, row["result_url"])
                    if not result or "整理结果".encode() not in result:
                        raise RuntimeError(f"已完成任务缺少整理结果：{row['row_id']}")

            exported, _ = request(base, f"/api/batch-jobs/{batch_id}/export.csv")
            export_rows = list(csv.DictReader(io.StringIO(exported.decode("utf-8-sig"))))
            if [row["原始行标识"] for row in export_rows] != [row["row_id"] for row in rows]:
                raise RuntimeError(f"导出丢失原始行标识：{export_rows}")
            if [row["状态"] for row in export_rows] != [row["status"] for row in rows]:
                raise RuntimeError(f"导出状态与任务详情不一致：{export_rows}")
            if any(not row["任务链接"] for row in export_rows):
                raise RuntimeError("导出缺少真实任务详情链接")

            stop_csv = "id,text\n停止测试-001,[[业务失败]] 触发本地文本工作流拒绝处理\n" + "".join(
                f"停止测试-{index:03d},这是一条等待派发的文本任务。\n" for index in range(2, 12)
            )
            queued = json_request(
                base,
                "/api/batch-jobs",
                {
                    "workflow_id": "local-text",
                    "csv_text": stop_csv,
                    "mapping": {"document": "text"},
                    "id_column": "id",
                },
            )
            json_request(base, f"/api/batch-jobs/{queued['id']}/start", {"provider": "local-text"})
            json_request(base, f"/api/batch-jobs/{queued['id']}/stop", {})
            stopped = wait_batch(base, queued["id"])
            if stopped["status"] != "stopped" or not any(
                row["status"] == "stopped" for row in stopped["rows"]
            ):
                raise RuntimeError(f"未能停止尚未派发的任务行：{stopped}")

            print(
                f"批次 {batch_id} 通过网页导入并启动 3 行：2 行完成，1 行按工作流规则失败；"
                "三条真实任务详情及结果已打开，状态 CSV 一致，未派发行可停止。"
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
        raise SystemExit(f"批次冒烟验证失败：{error}") from error
