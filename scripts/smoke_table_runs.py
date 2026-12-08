#!/usr/bin/env python3
"""通过本地 HTTP 应用验证 CSV 表格的真实工作流运行与结果导出。"""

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
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_WORKFLOW = ROOT / "examples/batch_jobs/local-text.json"
SAMPLE_CSV = ROOT / "examples/table_runs/records.csv"
EXPECTED_OUTPUTS = {
    "样例-001": "海滨图书馆周六开放阅读区",
    "样例-002": "社区菜园新增八个高架种植箱",
    "样例-003": "科学中心九月十日重新开放东翼",
    "样例-004": "街道服务站将于周三举办旧衣修补活动",
    "样例-005": "青少年科学社团每月组织一次公开讲座",
}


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
            "table-runs",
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
    match = re.search(r"http://127\.0\.0\.1:(\d+)/table-runs", line)
    if not match:
        process.terminate()
        raise RuntimeError(f"表格运行应用未能启动：{line.strip()}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def wait_for_batch(base: str, batch_id: str, *, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        batch = json_request(base, f"/api/table-runs/batches/{batch_id}")
        if batch.get("status") in {"completed", "completed_with_errors", "stopped"}:
            return batch
        time.sleep(0.05)
    raise TimeoutError(f"表格任务 {batch_id} 未在时限内结束")


def open_run(base: str, run_id: str, expected_status: str) -> dict:
    detail = json_request(base, f"/api/runs/{run_id}")
    if detail.get("run_id") != run_id or detail.get("status") != expected_status:
        raise RuntimeError(f"真实运行详情与批次不一致：{run_id} / {detail}")
    return detail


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

    with tempfile.TemporaryDirectory(prefix="table-runs-smoke-", dir=ROOT) as temporary:
        workspace = Path(temporary)
        data_dir = workspace / "workspace"
        imported = subprocess.run(
            [
                sys.executable,
                "-m",
                "omniagent.cli",
                "recipe",
                "import",
                str(SAMPLE_WORKFLOW),
                "--store",
                str(data_dir / "task-recipes"),
            ],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if imported.returncode:
            raise RuntimeError(f"导入本地工作流失败：{imported.stderr.strip()}")

        process, base = start_server(data_dir, environment)
        try:
            page, content_type = request(base, "/table-runs")
            if "text/html" not in content_type or "提交整批任务" not in page.decode("utf-8"):
                raise RuntimeError("表格运行页面没有正确加载")
            script, _ = request(base, "/table-runs/assets/table-runs.js")
            script_text = script.decode("utf-8")
            reset_start = script_text.find("function resetImport()")
            reset_end = script_text.find("\n}", reset_start)
            reset_code = script_text[reset_start:reset_end]
            if reset_start < 0 or any(
                state not in reset_code
                for state in (
                    "currentPreview = null",
                    "mappingList.replaceChildren()",
                    "idColumnSelect.replaceChildren",
                    "currentBatchId = null",
                )
            ):
                raise RuntimeError("更换 CSV 后没有清除旧的映射、行标识和运行状态")
            workflows = json_request(base, "/api/table-runs/workflows")["workflows"]
            if not any(item["id"] == "local-text" for item in workflows):
                raise RuntimeError("本地示例工作流没有出现在已有工作流列表中")

            csv_text = SAMPLE_CSV.read_text(encoding="utf-8-sig")
            mapping = {"document": "text"}
            preview = json_request(
                base,
                "/api/table-runs/preview",
                {
                    "workflow_id": "local-text",
                    "csv_text": csv_text,
                    "mapping": mapping,
                    "id_column": "id",
                },
            )
            if preview["row_count"] != 5 or preview["mapping"] != mapping:
                raise RuntimeError(f"CSV 预览或输入列映射错误：{preview}")
            changed_headers = "编号,正文\n替换-01,新的表格列内容。\n"
            changed_preview = json_request(
                base,
                "/api/table-runs/preview",
                {
                    "workflow_id": "local-text",
                    "csv_text": changed_headers,
                    "mapping": {},
                    "id_column": None,
                },
            )
            if changed_preview["mapping"] or changed_preview["id_column"] is not None:
                raise RuntimeError(f"切换为新表头后仍引用旧映射：{changed_preview}")

            trial = json_request(
                base,
                "/api/table-runs/trial",
                {
                    "workflow_id": "local-text",
                    "csv_text": csv_text,
                    "mapping": mapping,
                    "id_column": "id",
                    "row_numbers": [2],
                },
            )
            if len(trial["rows"]) != 1 or trial["rows"][0]["status"] != "completed":
                raise RuntimeError(f"单行真实试跑失败：{trial}")
            trial_row = trial["rows"][0]
            open_run(base, trial_row["run_id"], "completed")
            if EXPECTED_OUTPUTS[trial_row["row_id"]] not in trial_row["output"]:
                raise RuntimeError("试跑输出与输入行内容不对应")

            batch = json_request(
                base,
                "/api/table-runs/batches",
                {
                    "workflow_id": "local-text",
                    "csv_text": csv_text,
                    "source_name": SAMPLE_CSV.name,
                    "mapping": mapping,
                    "id_column": "id",
                },
            )
            batch_id = batch["id"]
            json_request(base, f"/api/table-runs/batches/{batch_id}/start", {})
            batch = wait_for_batch(base, batch_id)
            if [row["status"] for row in batch["rows"]] != [
                "completed",
                "completed",
                "failed",
                "completed",
                "completed",
            ]:
                raise RuntimeError(f"五行真实运行状态不符合预期：{batch['rows']}")
            if batch["rows"][0]["run_id"] == trial_row["run_id"]:
                raise RuntimeError("试跑与整批运行意外复用了同一个运行编号")

            failed = batch["rows"][2]
            old_run_id = failed["run_id"]
            open_run(base, old_run_id, "failed")
            corrected_text = failed["original"]["text"].replace("[[业务失败]] ", "", 1)
            json_request(
                base,
                f"/api/table-runs/batches/{batch_id}/retry",
                {
                    "row_numbers": [failed["row_number"]],
                    "row_updates": {
                        str(failed["row_number"]): {"text": corrected_text},
                    },
                },
            )
            batch = wait_for_batch(base, batch_id)
            corrected = batch["rows"][2]
            if corrected["status"] != "completed" or len(corrected["attempts"]) != 2:
                raise RuntimeError(f"失败行修正重试未保留两次尝试：{corrected}")
            if (
                corrected["attempts"][0]["run_id"] != old_run_id
                or corrected["run_id"] == old_run_id
            ):
                raise RuntimeError("重试覆盖了历史运行编号")
            open_run(base, old_run_id, "failed")

            for row in batch["rows"]:
                detail = open_run(base, row["run_id"], "completed")
                snippet = EXPECTED_OUTPUTS[row["row_id"]]
                if snippet not in detail.get("output", ""):
                    raise RuntimeError(f"输入与输出不对应：{row['row_id']} / {detail}")

            query = urlencode([("fields", "输出")])
            downloaded, export_type = request(
                base,
                f"/api/table-runs/batches/{batch_id}/export.csv?{query}",
            )
            if "text/csv" not in export_type:
                raise RuntimeError(f"结果下载不是 CSV：{export_type}")
            exported = list(csv.DictReader(io.StringIO(downloaded.decode("utf-8-sig"))))
            if len(exported) != 5:
                raise RuntimeError(f"结果 CSV 应有五行，实际为 {len(exported)}")
            for row, output in zip(batch["rows"], exported, strict=True):
                if output["原始行标识"] != row["row_id"]:
                    raise RuntimeError(f"导出行标识错位：{row} / {output}")
                if output["运行编号"] != row["run_id"]:
                    raise RuntimeError(f"导出运行编号与结果不符：{row} / {output}")
                if not output["运行链接"].endswith(row["run_id"]):
                    raise RuntimeError(f"导出链接不是该行真实运行详情：{output}")
                if EXPECTED_OUTPUTS[row["row_id"]] not in output["输出"]:
                    raise RuntimeError(f"导出输出与输入不对应：{row['row_id']} / {output}")
            print(
                "表格运行实跑通过：五行映射、真实试跑与批次、运行详情、"
                "失败修正历史和 CSV 导出均已核对。"
            )
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
