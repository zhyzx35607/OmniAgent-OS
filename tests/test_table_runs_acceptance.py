from __future__ import annotations

import csv
import io
import json
import os
import queue
import re
import subprocess
import sys
import time
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

from omniagent.run_to_workflow import RunWorkflowDefinition, RunWorkflowStore
from omniagent.workflow_template_library import WorkflowTemplateStore


def _start_application(data_dir: Path) -> tuple[subprocess.Popen[str], str]:
    command = [
        sys.executable,
        "-u",
        "-m",
        "omniagent.folder_tasks",
        "web",
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--data-dir",
        str(data_dir),
    ]
    env = os.environ.copy()
    source_root = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_root, env.get("PYTHONPATH", "")) if part
    )
    env["OMNIAGENT_PROVIDER"] = "local-text"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
    ):
        env.pop(key, None)
    process = subprocess.Popen(
        command,
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert process.stdout is not None
    output: queue.Queue[str] = queue.Queue()

    def collect_output() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            output.put(line.rstrip())

    reader = Thread(target=collect_output, daemon=True)
    reader.start()
    lines: list[str] = []
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                reader.join(timeout=1)
                while not output.empty():
                    lines.append(output.get_nowait())
                raise AssertionError(f"应用启动失败：{' '.join(lines)}")
            try:
                line = output.get(timeout=min(0.1, deadline - time.monotonic()))
            except queue.Empty:
                continue
            lines.append(line)
            match = re.search(r"已启动：http://127\.0\.0\.1:(\d+)/", line)
            if match:
                return process, f"http://127.0.0.1:{match.group(1)}"
        raise AssertionError(f"应用未在 15 秒内启动并打印本地地址：{' '.join(lines)}")
    except BaseException:
        process.terminate()
        process.wait(timeout=5)
        raise


def _stop_application(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _request(base_url: str, path: str, body: dict | None = None) -> tuple[int, bytes]:
    request = Request(
        base_url + path,
        data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request) as response:
        return response.status, response.read()


def _api(base_url: str, path: str, body: dict | None = None) -> dict:
    status, response = _request(base_url, path, body)
    assert status in {200, 201, 202}
    return json.loads(response)


def _wait_for_batch(base_url: str, batch_id: str) -> dict:
    deadline = time.monotonic() + 30
    latest = None
    while time.monotonic() < deadline:
        latest = _api(base_url, f"/api/table-runs/batches/{batch_id}")
        if latest["status"] not in {"waiting", "running"}:
            return latest
        time.sleep(0.05)
    raise AssertionError(f"表格批次未能完成：{latest}")


def _start_batch(base_url: str, workflow_id: str, csv_text: str) -> dict:
    mapping = {"document": "正文"}
    preview = _api(
        base_url,
        "/api/table-runs/preview",
        {"workflow_id": workflow_id, "csv_text": csv_text, "mapping": mapping},
    )
    assert preview["mapping"] == mapping
    batch = _api(
        base_url,
        "/api/table-runs/batches",
        {
            "workflow_id": workflow_id,
            "csv_text": csv_text,
            "mapping": mapping,
            "id_column": "编号",
            "source_name": "验收数据.csv",
        },
    )
    _api(base_url, f"/api/table-runs/batches/{batch['id']}/start", {"provider": "local-text"})
    return _wait_for_batch(base_url, batch["id"])


def _import_example_workflow(data_dir: Path) -> RunWorkflowDefinition:
    repository_root = Path(__file__).resolve().parents[1]
    template_path = repository_root / "examples/batch_workflow_runs/local-text-template.json"
    templates = WorkflowTemplateStore(data_dir / "workflow-templates")
    template = templates.import_file(template_path)
    workflows = RunWorkflowStore(data_dir / "run-workflows")
    workflow = templates.create_workflow(
        template.id,
        workflows,
        name="本地文本整理验收工作流",
    )
    return workflow


def test_real_application_runs_csv_rows_and_exports_failed_batches(tmp_path):
    data_dir = tmp_path / "workspace"
    workflow = _import_example_workflow(data_dir)
    workflow_id = workflow.id
    process, base_url = _start_application(data_dir)
    try:
        status, page = _request(base_url, "/table-runs")
        html = page.decode("utf-8")
        assert status == 200
        assert 'id="csv-file"' in html
        assert 'id="mapping-list"' in html
        assert 'id="preview-button"' in html
        workflows = _api(base_url, "/api/table-runs/workflows")["workflows"]
        assert any(item["id"] == workflow_id for item in workflows)

        csv_text = (
            "编号,正文\n"
            "记录-01,图书馆将在六月开放周末阅读区。\n"
            "记录-02,社区将在秋季举办科学讲座。\n"
            "记录-03,社区将在秋季举办科学讲座。\n"
        )
        preview = _api(
            base_url,
            "/api/table-runs/preview",
            {
                "workflow_id": workflow_id,
                "csv_text": csv_text,
                "mapping": {"document": "正文"},
                "id_column": "编号",
            },
        )
        assert preview["row_count"] == 3
        assert [row["row_id"] for row in preview["rows"]] == [
            "记录-01",
            "记录-02",
            "记录-03",
        ]
        assert preview["mapping"] == {"document": "正文"}

        batch = _start_batch(base_url, workflow_id, csv_text)
        rows = batch["rows"]
        assert batch["status"] == "completed"
        assert [row["status"] for row in rows] == ["completed", "completed", "completed"]
        assert all(row["run_id"] and row["task_url"] for row in rows)
        for row in rows:
            detail_status, detail_body = _request(
                base_url, f"/api/run-replay/{row['run_id']}"
            )
            assert detail_status == 200
            detail = json.loads(detail_body)
            assert detail["run_id"] == row["run_id"]
            assert detail["status"] == "succeeded"
            page_status, _ = _request(base_url, row["task_url"])
            assert page_status == 200
        first_detail = json.loads(
            _request(base_url, f"/api/run-replay/{rows[0]['run_id']}")[1]
        )
        assert "六月开放周末阅读区" in first_detail["steps"][-1]["output"]
        assert "秋季举办科学讲座" in json.loads(
            _request(base_url, f"/api/run-replay/{rows[2]['run_id']}")[1]
        )["steps"][-1]["output"]

        export_status, export_body = _request(
            base_url, f"/api/table-runs/batches/{batch['id']}/export.csv"
        )
        exported = list(csv.DictReader(io.StringIO(export_body.decode("utf-8-sig"))))
        assert export_status == 200
        assert [item["编号"] for item in exported] == [
            "记录-01",
            "记录-02",
            "记录-03",
        ]
        assert [item["运行编号"] for item in exported] == [row["run_id"] for row in rows]
        assert [item["运行状态"] for item in exported] == [
            "completed",
            "completed",
            "completed",
        ]
        assert all(
            item["运行链接"].endswith(item["运行编号"])
            for item in exported
        )
        assert "六月开放周末阅读区" in exported[0]["输出"]
        assert "秋季举办科学讲座" in exported[1]["输出"]
        assert "秋季举办科学讲座" in exported[2]["输出"]

        mixed_batch = _start_batch(
            base_url,
            workflow_id,
            (
                "编号,正文\n"
                "记录-04,这一行可以完成。\n"
                "记录-05,\n"
                "记录-06,最后一行仍会完成。\n"
            ),
        )
        mixed_rows = mixed_batch["rows"]
        assert mixed_batch["status"] == "completed_with_errors"
        assert [row["status"] for row in mixed_rows] == [
            "completed",
            "failed",
            "completed",
        ]
        assert "required" in mixed_rows[1]["error"]["message"]
        assert mixed_rows[1]["run_id"] is None
        for row in (mixed_rows[0], mixed_rows[2]):
            detail = _api(base_url, f"/api/run-replay/{row['run_id']}")
            assert detail["run_id"] == row["run_id"]
            assert detail["status"] == "succeeded"

        failed_export_status, failed_export_body = _request(
            base_url, f"/api/table-runs/batches/{mixed_batch['id']}/export.csv"
        )
        failed_export = list(
            csv.DictReader(io.StringIO(failed_export_body.decode("utf-8-sig")))
        )
        assert failed_export_status == 200
        assert [item["编号"] for item in failed_export] == [
            "记录-04",
            "记录-05",
            "记录-06",
        ]
        assert [item["运行状态"] for item in failed_export] == [
            "completed",
            "failed",
            "completed",
        ]
        assert [item["运行编号"] for item in failed_export] == [
            mixed_rows[0]["run_id"],
            "",
            mixed_rows[2]["run_id"],
        ]
        assert [item["运行链接"] for item in failed_export] == [
            mixed_rows[0]["task_url"],
            "",
            mixed_rows[2]["task_url"],
        ]
        assert failed_export[1]["失败说明"] == mixed_rows[1]["error"]["message"]
        assert "required" in failed_export[1]["失败说明"]
        assert "可以完成" in failed_export[0]["输出"]
        assert not failed_export[1]["输出"]
        assert "最后一行仍会完成" in failed_export[2]["输出"]
    finally:
        _stop_application(process)
