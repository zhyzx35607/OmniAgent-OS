#!/usr/bin/env python3
"""通过真实本地服务验证定时工作流执行、记录和暂停。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples/workflow_forms/file-summary.json"
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    temporary_root = ROOT / ".tmp"
    temporary_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="workflow-schedules-", dir=temporary_root) as temp:
        data_dir = Path(temp) / "workspace"
        environment = os.environ.copy()
        environment["TMPDIR"] = str(temporary_root.resolve())
        environment["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
        )
        environment["OMNIAGENT_PROVIDER"] = "local-text"
        for key in (
            "OMNIAGENT_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GEMINI_API_KEY",
        ):
            environment.pop(key, None)

        subprocess.run(
            [
                sys.executable,
                "-m",
                "omniagent.cli",
                "recipe",
                "import",
                str(WORKFLOW),
                "--store",
                str(data_dir / "task-recipes"),
            ],
            cwd=ROOT,
            env=environment,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        server, base_url = start_server(data_dir, environment)
        try:
            marker = "定时冒烟输入：本地工作流自动整理后应在运行记录中可见。"
            _, created = request_json(
                base_url,
                "/api/workflow-schedules",
                method="POST",
                body={
                    "workflow_id": "file-summary",
                    "values": {
                        "document": marker,
                        "style": "简洁摘要",
                        "count": "3",
                        "title": "定时冒烟结果",
                    },
                    "frequency": "daily",
                    "timezone": "UTC",
                    "start_at": future_local_time(3),
                    "provider": "local-text",
                },
            )
            schedule_id = created["id"]
            execution = wait_for_execution(base_url, schedule_id)
            assert execution["status"] == "completed", execution
            assert execution["trigger"] == "scheduled", execution

            _, runs = request_json(base_url, "/api/runs")
            listed_run = next(
                run for run in runs["runs"] if run["run_id"] == execution["run_id"]
            )
            assert listed_run["schedule_id"] == schedule_id
            assert listed_run["schedule_name"] == "本地文件摘要"
            assert listed_run["source"] == "定时计划"
            assert listed_run["trigger"] == "scheduled"
            assert listed_run["planned_at"] == execution["planned_at"]
            assert listed_run["finished_at"]

            _, detail = request_json(base_url, f"/api/runs/{execution['run_id']}")
            assert detail["status"] == "completed", detail
            assert detail["schedule_id"] == schedule_id
            assert detail["schedule_name"] == "本地文件摘要"
            assert detail["source"] == "定时计划"
            assert detail["trigger"] == "scheduled"
            assert detail["planned_at"] == execution["planned_at"]
            assert detail["finished_at"]
            assert marker in detail["output"]
            with urlopen(base_url + detail["result_url"], timeout=10) as response:
                assert marker in response.read().decode("utf-8")

            _, paused = request_json(
                base_url,
                f"/api/workflow-schedules/{schedule_id}/pause",
                method="POST",
                body={},
            )
            assert paused["enabled"] is False
            _, moved = request_json(
                base_url,
                f"/api/workflow-schedules/{schedule_id}",
                method="PATCH",
                body={"start_at": future_local_time(4)},
            )
            assert moved["enabled"] is False
            wait_until_due(base_url, schedule_id, moved["next_run_at"])

            _, after_pause = request_json(
                base_url, f"/api/workflow-schedules/{schedule_id}"
            )
            assert after_pause["enabled"] is False
            assert len(after_pause["history"]) == 1, after_pause["history"]
            assert after_pause["history"][0]["run_id"] == execution["run_id"]

            print(
                "定时工作流冒烟通过：本地服务自动执行并展示运行结果，暂停后未再次触发。\n"
                + json.dumps(
                    {
                        "schedule_id": schedule_id,
                        "run_id": execution["run_id"],
                        "status": execution["status"],
                        "planned_at": execution["planned_at"],
                        "paused_history_count": len(after_pause["history"]),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    return 0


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
        raise RuntimeError(f"本地工作流服务未能启动：{line}{output}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def request_json(
    base_url: str, path: str, *, method: str = "GET", body: dict | None = None
) -> tuple[int, dict]:
    request = Request(
        base_url + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method=method,
    )
    with urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read())


def future_local_time(seconds: int) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds + 1)).replace(
        microsecond=0
    ).strftime("%Y-%m-%dT%H:%M:%S")


def wait_for_execution(base_url: str, schedule_id: str) -> dict:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        _, schedule = request_json(
            base_url, f"/api/workflow-schedules/{schedule_id}"
        )
        history = schedule["history"]
        if history and history[0]["status"] != "running":
            return history[0]
        time.sleep(0.1)
    raise AssertionError("定时工作流未在 15 秒内完成")


def wait_until_due(base_url: str, schedule_id: str, next_run_at: str) -> None:
    due_at = datetime.fromisoformat(next_run_at.replace("Z", "+00:00"))
    deadline = time.monotonic() + max(
        0, (due_at - datetime.now(UTC)).total_seconds()
    ) + 1.5
    while time.monotonic() < deadline:
        _, schedule = request_json(
            base_url, f"/api/workflow-schedules/{schedule_id}"
        )
        assert schedule["enabled"] is False
        time.sleep(0.1)


if __name__ == "__main__":
    raise SystemExit(main())
