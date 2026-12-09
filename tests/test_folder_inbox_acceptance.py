from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

import omniagent.folder_inbox as folder_inbox_module
from omniagent.batch_jobs import BatchJobService
from omniagent.folder_inbox import FolderInboxService
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.table_runs import TableRunService
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore


def _request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request) as response:
        return response.status, response.read()


def _wait_for_status(inbox: FolderInboxService, record_id: str, status: str):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        record = next(item for item in inbox.list() if item["id"] == record_id)
        if record["status"] == status:
            return record
        time.sleep(0.02)
    raise AssertionError(f"收件箱记录未进入 {status} 状态：{inbox.list()}")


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


def _api(base_url: str, path: str, body: dict | None = None) -> dict:
    status, response = _request(base_url, path, body)
    assert status == 200
    return json.loads(response)


def _wait_for_records(base_url: str, count: int, timeout: float = 20) -> list[dict]:
    deadline = time.monotonic() + timeout
    latest: list[dict] = []
    while time.monotonic() < deadline:
        latest = _api(base_url, "/api/folder-inbox")["records"]
        if len(latest) >= count and all(
            record["status"] == "completed" for record in latest[:count]
        ):
            return latest
        time.sleep(0.05)
    raise AssertionError(f"收件箱未在时限内完成 {count} 个文件：{latest}")


def test_http_folder_inbox_waits_for_complete_file_and_retries_with_reachable_results(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    data_dir = tmp_path / "workspace"
    folder = tmp_path / "incoming"
    folder.mkdir()
    manager = FolderTaskManager(data_dir)
    recipe = TaskRecipe.create(
        name="整理收件文件",
        instruction_template="整理文件并保留关键事实：\n{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)
    inbox = FolderInboxService(data_dir, interval=0.01, settle_seconds=0.15)

    real_submit = folder_inbox_module.submit_recipe
    submitted_contents: list[str] = []

    def fail_once_then_run(*args, **kwargs):
        submitted_contents.append(args[1]["document"])
        if len(submitted_contents) == 1:
            raise RuntimeError("模拟一次提交失败")
        return real_submit(*args, **kwargs)

    monkeypatch.setattr(folder_inbox_module, "submit_recipe", fail_once_then_run)
    handler = type(
        "FolderInboxAcceptanceHandler",
        (FolderTaskHandler,),
        {
            "manager": manager,
            "batch_jobs": BatchJobService(data_dir),
            "table_runs": TableRunService(data_dir),
            "folder_inbox": inbox,
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        status, page = _request(base_url, "/folder-inbox")
        assert status == 200
        assert "设置自动处理" in page.decode("utf-8")
        assert "/folder-inbox" in _request(base_url, "/")[1].decode("utf-8")
        _, workflows = _request(base_url, "/api/folder-inbox/workflows")
        assert any(item["id"] == recipe.id for item in json.loads(workflows)["workflows"])

        _, configured = _request(
            base_url,
            "/api/folder-inbox/config",
            {
                "workflow_id": recipe.id,
                "directory": str(folder),
                "extensions": ["txt"],
                "input_mapping": {"document": "content"},
            },
        )
        assert json.loads(configured)["config"]["directory"] == str(folder)
        _request(base_url, "/api/folder-inbox/start", {"process_existing": False})

        source = folder / "meeting.txt"
        source.write_text("尚未写完的前半段", encoding="utf-8")
        time.sleep(0.04)
        with source.open("a", encoding="utf-8") as stream:
            stream.write("；写完后的关键决定。")

        failed = None
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            records = json.loads(_request(base_url, "/api/folder-inbox")[1])["records"]
            failed = next((item for item in records if item["file_name"] == source.name), None)
            if failed and failed["status"] == "failed":
                break
            time.sleep(0.02)
        assert failed and failed["status"] == "failed"
        complete_content = source.read_text(encoding="utf-8")
        assert submitted_contents == [complete_content]

        _, retried = _request(base_url, f"/api/folder-inbox/records/{failed['id']}/retry", {})
        completed = _wait_for_status(inbox, failed["id"], "completed")
        assert json.loads(retried)["record"]["status"] == "waiting"
        assert submitted_contents == [complete_content, complete_content]

        run_id = completed["run_id"]
        assert run_id and completed["run_url"] and completed["result_url"]
        assert _request(base_url, completed["run_url"])[0] == 200
        detail_status, detail_body = _request(base_url, f"/api/runs/{run_id}")
        assert detail_status == 200
        assert json.loads(detail_body)["status"] == "completed"
        artifact_status, artifact_body = _request(base_url, completed["result_url"])
        assert artifact_status == 200
        assert artifact_body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        inbox.close()


def test_real_application_processes_restarts_reprocesses_and_stops_folder_inbox(tmp_path):
    data_dir = tmp_path / "workspace"
    folder = tmp_path / "incoming"
    folder.mkdir()
    recipe = TaskRecipe.create(
        name="整理收件文本",
        instruction_template="请提取文本的主要内容并简洁整理：\n{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)

    command = (
        f"{sys.executable} -u -m omniagent.folder_tasks web --host 127.0.0.1 "
        f"--port 0 --data-dir {data_dir}"
    )
    process, base_url = _start_application(data_dir)
    try:
        assert _api(base_url, "/api/folder-inbox/workflows")["workflows"]
        _api(
            base_url,
            "/api/folder-inbox/config",
            {
                "workflow_id": recipe.id,
                "directory": str(folder),
                "extensions": ["txt"],
                "input_mapping": {"document": "content"},
            },
        )
        preexisting = {
            "开启前已有.txt": "预存记录：归档前请确认发布说明中的版本号。"
        }
        for filename, content in preexisting.items():
            (folder / filename).write_text(content, encoding="utf-8")
        _api(base_url, "/api/folder-inbox/start", {"process_existing": False})
        _api(base_url, "/api/folder-inbox/process-existing", {})

        existing_records = _wait_for_records(base_url, 1)
        assert existing_records[0]["file_name"] == "开启前已有.txt"
        existing_record = existing_records[0]
        assert existing_record["run_id"]

        originals = {
            "项目决定.txt": "原创记录一：团队决定下周发布搜索功能。",
            "访谈摘录.txt": "原创记录二：用户希望导出时保留来源链接。",
        }
        for filename, content in originals.items():
            (folder / filename).write_text(content, encoding="utf-8")

        records = _wait_for_records(base_url, 3)
        by_name = {record["file_name"]: record for record in records}
        assert set(by_name) == set(preexisting) | set(originals)
        run_ids = []
        for filename, original in {**preexisting, **originals}.items():
            record = by_name[filename]
            run_ids.append(record["run_id"])
            assert record["status"] == "completed"
            assert record["discovered_at"]
            assert _request(base_url, record["run_url"])[0] == 200
            run = _api(base_url, f"/api/runs/{record['run_id']}")
            assert run["status"] == "completed"
            status, artifact = _request(base_url, record["result_url"])
            assert status == 200 and artifact
            assert (folder / filename).read_text(encoding="utf-8") == original

        _stop_application(process)
        process, base_url = _start_application(data_dir)
        time.sleep(1.7)
        after_restart = _api(base_url, "/api/folder-inbox")
        assert after_restart["enabled"] is True
        assert len(after_restart["records"]) == 3
        assert {record["run_id"] for record in after_restart["records"]} == set(run_ids)

        first = next(
            record for record in after_restart["records"] if record["file_name"] == "项目决定.txt"
        )
        _api(base_url, f"/api/folder-inbox/records/{first['id']}/reprocess", {})
        repeated = _wait_for_records(base_url, 4)
        assert len(repeated) == 4
        repeated_record = next(
            record for record in repeated if record.get("source_record_id") == first["id"]
        )
        assert repeated_record["status"] == "completed"
        assert repeated_record["run_id"] not in set(run_ids)
        assert _request(base_url, repeated_record["result_url"])[0] == 200

        _api(base_url, "/api/folder-inbox/stop", {})
        (folder / "停止后新增.txt").write_text("停止之后放入，不应启动运行。", encoding="utf-8")
        time.sleep(1.7)
        stopped = _api(base_url, "/api/folder-inbox")
        assert stopped["enabled"] is False
        assert len(stopped["records"]) == 4
        print(f"实际应用启动命令：{command}")
        print(f"收件箱验收运行编号：{', '.join([*run_ids, repeated_record['run_id']])}")
    finally:
        _stop_application(process)
