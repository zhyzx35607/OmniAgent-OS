"""Background dispatcher for schedules in the local workflow workspace."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from ..task_recipes import TaskRecipeStore, submit_recipe
from .store import WorkflowScheduleStore


class WorkflowScheduleRunner:
    def __init__(self, data_dir: str | Path, *, interval: float = 0.5):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.store = WorkflowScheduleStore(self.data_dir / "workflow-schedules.sqlite")
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.store.recover_missed()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="omniagent-workflow-schedules", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def run_now(self, schedule_id: str) -> dict[str, str]:
        schedule = self.store.begin_run(schedule_id)
        self._dispatch(schedule)
        run_id = schedule["run_id"]
        return {
            "run_id": run_id,
            "status": "running",
            "task_url": f"/api/runs/{run_id}",
            "planned_at": schedule["planned_at"],
        }

    def _run(self) -> None:
        while not self._stop.is_set():
            for schedule in self.store.claim_due():
                self._dispatch(schedule)
            self._stop.wait(self.interval)

    def _dispatch(self, schedule: dict[str, Any]) -> None:
        threading.Thread(
            target=self._execute,
            args=(schedule,),
            name=f"workflow-schedule-{schedule['id'][:8]}",
            daemon=True,
        ).start()

    def _execute(self, schedule: dict[str, Any]) -> None:
        run_id = schedule["run_id"]
        schedule_id = schedule["id"]
        store = TaskRecipeStore(self.data_dir / "task-recipes")
        try:
            recipe = store.get(schedule["workflow_id"])
            result = submit_recipe(
                recipe,
                schedule["values"],
                trace_path=self.data_dir / "task-recipe-traces.sqlite",
                scheduler_path=self.data_dir / "task-recipe-scheduler.sqlite",
                artifacts_path=self.data_dir / "task-recipe-artifacts",
                approved=True,
                provider=schedule["provider"],
                run_id=run_id,
                schedule_id=schedule_id,
                schedule_values=schedule["values"],
                schedule_trigger=schedule["trigger"],
                schedule_planned_at=schedule["planned_at"],
            )
            if result["status"] != "completed":
                raise RuntimeError(f"工作流运行状态为 {result['status']}")
            store.record_run(recipe.id, result)
            output_url = f"/api/task-recipes/{recipe.id}/runs/{run_id}/artifact"
            self.store.record_execution(
                schedule_id, run_id, "completed", output_url, planned_at=schedule["planned_at"]
            )
        except Exception as error:
            self.store.record_execution(
                schedule_id,
                run_id,
                "failed",
                error=f"{type(error).__name__}: {error}",
                planned_at=schedule["planned_at"],
            )
