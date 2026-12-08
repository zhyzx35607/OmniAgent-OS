from __future__ import annotations

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from omniagent.artifact_store import ArtifactRef, FileArtifactStore
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.trace import EventLedger
from omniagent.workflow_schedules import WorkflowScheduleRunner, WorkflowScheduleStore


def _local_start(minutes: int = 1, *, timezone: str = "UTC", seconds: int = 0) -> str:
    local = datetime.now(ZoneInfo(timezone)) + timedelta(minutes=minutes, seconds=seconds)
    return local.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def test_schedule_store_shows_timezone_next_runs_and_missed_occurrences(tmp_path):
    store = WorkflowScheduleStore(tmp_path / "workflow-schedules.sqlite")
    timezone = "Asia/Shanghai"
    start_at = _local_start(timezone=timezone)
    schedule = store.create(
        "daily-summary",
        {"document": "例行汇总资料"},
        "daily",
        timezone,
        start_at,
        provider="local-text",
        workflow_name="每日资料汇总",
    )

    assert schedule["timezone"] == timezone
    assert len(schedule["next_runs"]) == 3
    local_runs = [
        datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ZoneInfo(timezone))
        for value in schedule["next_runs"]
    ]
    local_start = datetime.fromisoformat(start_at)
    assert all((run.hour, run.minute, run.second) == (
        local_start.hour, local_start.minute, local_start.second
    ) for run in local_runs)
    assert [(later.date() - earlier.date()).days for earlier, later in zip(
        local_runs, local_runs[1:], strict=False
    )] == [1, 1]

    runner = WorkflowScheduleRunner(tmp_path, interval=30)
    runner.start()
    try:
        restored = WorkflowScheduleStore(store.path).get(schedule["id"])
        assert restored["enabled"] is True
        assert restored["next_run_at"] == schedule["next_run_at"]
    finally:
        runner.stop()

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
        _local_start(minutes=0, seconds=2),
        provider="local-text",
        workflow_name=recipe.name,
    )
    runner = WorkflowScheduleRunner(data_dir, interval=0.05)
    runner.start()
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            schedule = schedules.get(schedule["id"])
            if schedule["history"] and schedule["history"][0]["status"] != "running":
                break
            time.sleep(0.05)
    finally:
        runner.stop()

    history = schedules.get(schedule["id"])["history"]
    assert history[0]["status"] == "completed"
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
