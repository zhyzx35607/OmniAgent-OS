from __future__ import annotations

import json
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from urllib.request import Request, urlopen

import pytest

from omniagent.execution_engine import ExecutionEngine
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_to_workflow import RunWorkflowDefinition, RunWorkflowStore


def _request(base_url: str, path: str, body: dict | None = None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method="POST" if body is not None else "GET",
    )
    with urlopen(request, timeout=5) as response:
        return response.status, json.loads(response.read())


@pytest.mark.parametrize("fail_draft", [False, True], ids=["completed", "failed"])
def test_live_workflow_progress_and_saved_results(tmp_path, monkeypatch, fail_draft):
    workflow = json.loads(Path("examples/run-replay/workflow.json").read_text(encoding="utf-8"))
    if fail_draft:
        workflow["tasks"][1]["required_capabilities"] = ["unavailable-publisher"]
    definition = RunWorkflowDefinition.from_dict(
        {**workflow, "name": "发布进度验证", "source_run_id": "source-run"}
    )
    manager = FolderTaskManager(tmp_path / "workspace")
    RunWorkflowStore(manager.root / "run-workflows").save(definition)
    step_ids = [task["id"] for task in workflow["tasks"]]
    entered = {step_id: Event() for step_id in step_ids}
    released = {step_id: Event() for step_id in step_ids}
    execute = ExecutionEngine._execute

    async def paced_execute(engine, task, deadline):
        # 暂停真实步骤，允许 HTTP 客户端读取已经写盘的运行状态。
        entered[task.task_id].set()
        assert released[task.task_id].wait(5), "步骤未获得继续执行信号"
        return await execute(engine, task, deadline)

    monkeypatch.setattr(ExecutionEngine, "_execute", paced_execute)
    handler = type("LiveProgressHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    expected_outputs = [
        "The launch is scheduled for 18 June.",
        "Launch update: The launch is scheduled for 18 June.",
        "Launch update: The launch is scheduled for 18 June. [ready]",
    ]
    try:
        status, started = _request(
            base_url, f"/api/run-workflows/{definition.id}/runs", {"values": {}}
        )
        assert status == 202
        progress_url = started["progress_url"]
        executing = step_ids[:1] if fail_draft else step_ids
        for index, step_id in enumerate(executing):
            assert entered[step_id].wait(5), f"步骤 {step_id} 未开始执行"
            _, snapshot = _request(base_url, progress_url)
            run = snapshot["run"]
            assert run["status"] == "running"
            assert [step["step_id"] for step in run["steps"]] == step_ids
            assert [step["status"] for step in run["steps"]] == (
                ["succeeded"] * index + ["running"] + ["pending"] * (2 - index)
            )
            assert [step["output"] for step in run["steps"][:index]] == expected_outputs[:index]
            released[step_id].set()

        deadline = time.monotonic() + 5
        while True:
            _, snapshot = _request(base_url, progress_url)
            if snapshot["run"]["status"] in {"succeeded", "failed"}:
                break
            assert time.monotonic() < deadline, "运行未在限定时间内完成"
            time.sleep(0.01)

        expected_status = "failed" if fail_draft else "succeeded"
        expected_steps = ["succeeded", "failed", "skipped"] if fail_draft else ["succeeded"] * 3
        assert snapshot["run"]["status"] == expected_status
        assert [step["status"] for step in snapshot["run"]["steps"]] == expected_steps
        _, detail = _request(base_url, f"/api/run-replay/{started['run_id']}")
        assert detail["status"] == expected_status
        assert detail["steps"][0]["output"] == expected_outputs[0]
        if fail_draft:
            assert "unavailable-publisher" in snapshot["run"]["steps"][1]["error"]
        else:
            assert [step["output"] for step in detail["steps"]] == expected_outputs
        with urlopen(base_url + started["result_url"], timeout=5) as response:
            assert response.status == 200
        _, saved_progress = _request(base_url, progress_url)
        assert saved_progress["run"]["status"] == expected_status
    finally:
        for gate in released.values():
            gate.set()
        server.shutdown()
        server.server_close()
        thread.join()
