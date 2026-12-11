from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.trace import EventLedger
from omniagent.workflow_schedules import WorkflowScheduleRunner, WorkflowScheduleStore


def _local_start(minutes: int = 1, *, timezone: str = "UTC", seconds: int = 0) -> str:
    local = datetime.now(ZoneInfo(timezone)) + timedelta(minutes=minutes, seconds=seconds)
    return local.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def _schedule_request(base_url: str, path: str, *, method: str = "GET", body=None):
    request = Request(
        base_url + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method=method,
    )
    with urlopen(request) as response:
        return response.status, json.loads(response.read())


def test_store_migrates_existing_run_history_with_scheduled_source(tmp_path):
    path = tmp_path / "workflow-schedules.sqlite"
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TABLE workflow_schedule_runs (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   schedule_id TEXT NOT NULL,
                   run_id TEXT NOT NULL UNIQUE,
                   status TEXT NOT NULL,
                   planned_at TEXT NOT NULL,
                   finished_at TEXT,
                   output_url TEXT,
                   error TEXT
               )"""
        )
        db.execute(
            """INSERT INTO workflow_schedule_runs
               (schedule_id, run_id, status, planned_at)
               VALUES ('legacy-schedule', 'legacy-run', 'completed', '2026-01-01T00:00:00Z')"""
        )

    store = WorkflowScheduleStore(path)
    schedule = store.create("daily-summary", {}, "once", "UTC", _local_start())
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE workflow_schedule_runs SET schedule_id=? WHERE run_id='legacy-run'",
            (schedule["id"],),
        )

    history = store.get(schedule["id"])["history"]
    assert history[0]["run_id"] == "legacy-run"
    assert history[0]["trigger"] == "scheduled"


def test_schedule_store_shows_timezone_next_runs_and_missed_occurrences(tmp_path):
    store = WorkflowScheduleStore(tmp_path / "workflow-schedules.sqlite")
    schedule = store.create(
        "daily-summary",
        {"document": "例行汇总资料"},
        "daily",
        "Asia/Shanghai",
        _local_start(timezone="Asia/Shanghai"),
        provider="local-text",
        workflow_name="每日资料汇总",
    )

    assert schedule["timezone"] == "Asia/Shanghai"
    assert len(schedule["next_runs"]) == 3
    moved = store.update(
        schedule["id"], start_at=_local_start(2, timezone="Asia/Shanghai")
    )
    assert moved["next_run_at"] == moved["next_runs"][0]
    assert store.pause(schedule["id"])["enabled"] is False
    moved_while_paused = store.update(
        schedule["id"], start_at=_local_start(3, timezone="Asia/Shanghai")
    )
    assert moved_while_paused["enabled"] is False
    assert store.resume(schedule["id"])["enabled"] is True

    due = datetime.fromisoformat(moved_while_paused["next_run_at"].replace("Z", "+00:00"))
    assert store.recover_missed(due + timedelta(days=2, minutes=1), schedule["id"]) == 3
    missed = store.get(schedule["id"])
    assert missed["missed_count"] == 3
    assert missed["last_missed_at"] is not None
    assert datetime.fromisoformat(missed["next_run_at"].replace("Z", "+00:00")) > (
        due + timedelta(days=2, minutes=1)
    )


def test_fired_schedule_can_be_edited_without_replacing_its_next_run(tmp_path):
    store = WorkflowScheduleStore(tmp_path / "workflow-schedules.sqlite")
    schedule = store.create(
        "daily-summary",
        {"document": "初始资料"},
        "daily",
        "UTC",
        _local_start(minutes=0, seconds=2),
    )

    deadline = time.monotonic() + 5
    claimed = []
    while time.monotonic() < deadline and not claimed:
        claimed = store.claim_due()
        if not claimed:
            time.sleep(0.02)
    assert claimed and claimed[0]["id"] == schedule["id"]

    next_run_at = store.get(schedule["id"])["next_run_at"]
    updated_inputs = store.update(
        schedule["id"], values={"document": "更新资料"}, provider="local-text"
    )
    assert updated_inputs["next_run_at"] == next_run_at
    assert datetime.fromisoformat(updated_inputs["start_at"]) < datetime.now()

    changed_frequency = store.update(schedule["id"], frequency="weekly")
    assert changed_frequency["next_run_at"] == next_run_at
    assert changed_frequency["frequency"] == "weekly"
    assert changed_frequency["next_runs"][0] == next_run_at


def test_restart_recovery_preserves_paused_one_time_schedule(tmp_path):
    store = WorkflowScheduleStore(tmp_path / "workflow-schedules.sqlite")
    schedule = store.create("daily-summary", {}, "once", "UTC", _local_start())
    paused = store.pause(schedule["id"])
    due_at = datetime.fromisoformat(paused["next_run_at"].replace("Z", "+00:00"))

    assert store.recover_missed(due_at + timedelta(seconds=1)) == 0

    recovered = store.get(schedule["id"])
    assert recovered["enabled"] is False
    assert recovered["next_run_at"] == paused["next_run_at"]
    assert recovered["missed_count"] == 0


def test_older_run_completion_does_not_replace_newer_last_run(tmp_path):
    store = WorkflowScheduleStore(tmp_path / "workflow-schedules.sqlite")
    schedule = store.create(
        "daily-summary", {}, "daily", "UTC", _local_start(minutes=1)
    )
    planned_at = schedule["next_run_at"]
    planned_time = datetime.fromisoformat(planned_at.replace("Z", "+00:00"))
    scheduled_run = store.claim_due(planned_time)[0]
    immediate_run = store.begin_run(schedule["id"])
    history = {item["run_id"]: item for item in store.get(schedule["id"])["history"]}
    assert history[scheduled_run["run_id"]]["trigger"] == "scheduled"
    assert history[immediate_run["run_id"]]["trigger"] == "manual"

    store.record_execution(
        schedule["id"],
        scheduled_run["run_id"],
        "completed",
        planned_at=scheduled_run["planned_at"],
    )

    current = store.get(schedule["id"])
    assert current["last_run_id"] == immediate_run["run_id"]
    assert current["last_run_status"] == "running"
    store.record_execution(schedule["id"], immediate_run["run_id"], "completed")
    assert store.get(schedule["id"])["last_run_status"] == "completed"


def test_recovery_of_older_running_run_preserves_newer_last_run(tmp_path):
    store = WorkflowScheduleStore(tmp_path / "workflow-schedules.sqlite")
    schedule = store.create("daily-summary", {}, "once", "UTC", _local_start())
    scheduled_run = store.claim_due(
        datetime.fromisoformat(schedule["next_run_at"].replace("Z", "+00:00"))
    )[0]
    newer_run = store.begin_run(schedule["id"])
    store.record_execution(schedule["id"], newer_run["run_id"], "completed")

    store.recover_missed()

    current = store.get(schedule["id"])
    assert current["last_run_id"] == newer_run["run_id"]
    assert current["last_run_status"] == "completed"
    history = {item["run_id"]: item for item in current["history"]}
    assert history[scheduled_run["run_id"]]["status"] == "missed"


def test_runner_executes_saved_recipe_and_publishes_downloadable_run(tmp_path):
    data_dir = tmp_path / "workspace"
    recipes = TaskRecipeStore(data_dir / "task-recipes")
    recipe = recipes.save(
        TaskRecipe.create(
            name="每日资料汇总",
            instruction_template="请整理资料。待整理文本：\n{{document}}",
            fields=[RecipeField("document", "待整理文本")],
        )
    )
    schedules = WorkflowScheduleStore(data_dir / "workflow-schedules.sqlite")
    schedule = schedules.create(
        recipe.id,
        {"document": "今天完成了资料整理。明天继续跟进。"},
        "once",
        "UTC",
        _local_start(minutes=0, seconds=5),
        provider="local-text",
        workflow_name=recipe.name,
    )
    runner = WorkflowScheduleRunner(data_dir, interval=0.05)
    runner.start()
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            schedule = schedules.get(schedule["id"])
            if schedule["history"] and schedule["history"][0]["status"] != "running":
                break
            time.sleep(0.05)
    finally:
        runner.stop()

    history = schedules.get(schedule["id"])["history"]
    assert history[0]["status"] == "completed"
    assert history[0]["trigger"] == "scheduled"
    assert history[0]["output_url"].endswith(f"/runs/{history[0]['run_id']}/artifact")
    assert recipes.run_history(recipe.id)[0]["run_id"] == history[0]["run_id"]

    events = EventLedger(data_dir / "task-recipe-traces.sqlite").events(history[0]["run_id"])
    submitted = next(event for event in events if event.kind == "run.submitted")
    assert submitted.payload["workflow_schedule_id"] == schedule["id"]
    assert submitted.payload["schedule_values"] == {
        "document": "今天完成了资料整理。明天继续跟进。"
    }
    completed = next(event for event in events if event.kind == "run.completed")
    artifact = ArtifactRef.from_dict(completed.payload["artifacts"][0])
    content = b"".join(
        FileArtifactStore(data_dir / "task-recipe-artifacts").open(
            artifact, authorized_runs=[history[0]["run_id"]]
        )
    )
    assert "今天完成了资料整理" in content.decode("utf-8")


def test_schedule_web_flow_executes_due_workflow_and_pause_stops_next_trigger(tmp_path):
    data_dir = tmp_path / "workspace"
    recipe = TaskRecipe.create(
        name="定时资料汇总",
        instruction_template="请总结以下资料：{{document}}",
        fields=[RecipeField("document", "待汇总资料")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)

    manager = FolderTaskManager(data_dir)
    runner = WorkflowScheduleRunner(data_dir, interval=0.02)
    handler = type(
        "ScheduleWebHandler",
        (FolderTaskHandler,),
        {"manager": manager, "workflow_schedule_runner": runner},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    runner.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _, created = _schedule_request(
            base_url,
            "/api/workflow-schedules",
            method="POST",
            body={
                "workflow_id": recipe.id,
                "values": {"document": "由真实定时执行生成的资料摘要"},
                "frequency": "once",
                "timezone": "UTC",
                "start_at": _local_start(minutes=0, seconds=5),
                "provider": "local-text",
            },
        )
        schedule_id = created["id"]
        deadline = time.monotonic() + 15
        execution = None
        while time.monotonic() < deadline:
            _, current = _schedule_request(base_url, f"/api/workflow-schedules/{schedule_id}")
            if current["history"] and current["history"][0]["status"] != "running":
                execution = current["history"][0]
                break
            time.sleep(0.05)
        assert execution and execution["status"] == "completed"
        assert execution["trigger"] == "scheduled"

        _, run_list = _schedule_request(base_url, "/api/runs")
        listed_run = next(
            item for item in run_list["runs"] if item["run_id"] == execution["run_id"]
        )
        assert listed_run["schedule_id"] == schedule_id
        assert listed_run["planned_at"] == execution["planned_at"]
        assert listed_run["trigger"] == "scheduled"

        _, detail = _schedule_request(base_url, f"/api/runs/{execution['run_id']}")
        assert detail["schedule_id"] == schedule_id
        assert detail["planned_at"] == execution["planned_at"]
        assert detail["trigger"] == "scheduled"
        assert detail["status"] == "completed"
        assert detail["inputs"] == {"document": "由真实定时执行生成的资料摘要"}
        assert "由真实定时执行生成" in detail["output"]

        _, updated_schedule = _schedule_request(
            base_url,
            f"/api/workflow-schedules/{schedule_id}",
            method="PATCH",
            body={"values": {"document": "供后续执行使用的新资料"}},
        )
        assert updated_schedule["values"] == {"document": "供后续执行使用的新资料"}
        _, historical_detail = _schedule_request(
            base_url, f"/api/runs/{execution['run_id']}"
        )
        assert historical_detail["inputs"] == {"document": "由真实定时执行生成的资料摘要"}

        with urlopen(base_url + detail["result_url"]) as response:
            assert "由真实定时执行生成" in response.read().decode("utf-8")

        _, next_schedule = _schedule_request(
            base_url,
            "/api/workflow-schedules",
            method="POST",
            body={
                "workflow_id": recipe.id,
                "values": {"document": "暂停后不得执行"},
                "frequency": "daily",
                "timezone": "UTC",
                "start_at": _local_start(minutes=0, seconds=5),
                "provider": "local-text",
            },
        )
        _, schedule_list = _schedule_request(base_url, "/api/workflow-schedules")
        visible_schedule = next(
            item
            for item in schedule_list["schedules"]
            if item["id"] == next_schedule["id"]
        )
        assert visible_schedule["next_run_at"] == visible_schedule["next_runs"][0]
        assert len(visible_schedule["next_runs"]) == 3

        _, paused = _schedule_request(
            base_url,
            f"/api/workflow-schedules/{next_schedule['id']}/pause",
            method="POST",
            body={},
        )
        assert paused["enabled"] is False
        _, resumed = _schedule_request(
            base_url,
            f"/api/workflow-schedules/{next_schedule['id']}/resume",
            method="POST",
            body={},
        )
        assert resumed["enabled"] is True
        assert resumed["next_run_at"] == paused["next_run_at"]
        assert resumed["next_runs"] == paused["next_runs"]
        _, paused = _schedule_request(
            base_url,
            f"/api/workflow-schedules/{next_schedule['id']}/pause",
            method="POST",
            body={},
        )
        assert paused["enabled"] is False
        due_at = datetime.fromisoformat(paused["next_run_at"].replace("Z", "+00:00"))
        wait_seconds = max(0, (due_at - datetime.now(ZoneInfo("UTC"))).total_seconds() + 0.2)
        time.sleep(wait_seconds)
        _, paused_detail = _schedule_request(
            base_url, f"/api/workflow-schedules/{next_schedule['id']}"
        )
        assert paused_detail["history"] == []
    finally:
        runner.stop()
        server.shutdown()
        server.server_close()
        server_thread.join()
