"""Dispatch webhook-triggered recipes through the shared task submission path."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..task_recipes import TaskRecipeStore, submit_recipe
from .store import WorkflowWebhookStore


class WorkflowWebhookRunner:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.store = WorkflowWebhookStore(self.data_dir / "workflow-webhooks.sqlite")
        self.recipes = TaskRecipeStore(self.data_dir / "task-recipes")

    def create(self, workflow_id: str, provider: str | None = None) -> dict[str, Any]:
        recipe = self.recipes.get(workflow_id)
        return self.store.create(recipe.id, recipe.name, provider)

    def trigger(self, token: str, values: Mapping[str, str]) -> dict[str, str]:
        config = self.store.find_by_token(token)
        if not config["enabled"]:
            raise ValueError("工作流触发链接已停用")
        recipe = self.recipes.get(config["workflow_id"])
        recipe.render(values)
        run = self.store.begin_trigger(token, dict(values))
        try:
            threading.Thread(
                target=self._execute,
                args=(recipe, config, run),
                name=f"workflow-webhook-{run['run_id'][:8]}",
                daemon=True,
            ).start()
        except Exception as error:
            self._record_failure(recipe.id, run, error)
            raise
        return {
            "run_id": run["run_id"],
            "status": "running",
            "task_url": f"/api/runs/{run['run_id']}",
        }

    def _execute(
        self,
        recipe: Any,
        config: dict[str, Any],
        run: dict[str, Any],
    ) -> None:
        run_id = run["run_id"]
        try:
            result = submit_recipe(
                recipe,
                run["values"],
                trace_path=self.data_dir / "task-recipe-traces.sqlite",
                scheduler_path=self.data_dir / "task-recipe-scheduler.sqlite",
                artifacts_path=self.data_dir / "task-recipe-artifacts",
                approved=True,
                provider=config["provider"],
                run_id=run_id,
            )
        except Exception as error:
            self._record_failure(recipe.id, run, error)
            return

        if result["status"] != "completed":
            self.recipes.record_run(
                recipe.id,
                {**result, "status": "failed", "inputs": run["values"]},
            )
            self.store.record_execution(
                run["webhook_id"],
                run_id,
                "failed",
                error=f"工作流运行状态为 {result['status']}",
            )
            return

        self.recipes.record_run(
            recipe.id,
            {**result, "inputs": run["values"]},
        )
        self.store.record_execution(
            run["webhook_id"],
            run_id,
            "completed",
            output_url=f"/api/runs/{run_id}",
        )

    def _record_failure(
        self,
        recipe_id: str,
        run: dict[str, Any],
        error: Exception,
    ) -> None:
        self.recipes.record_run(
            recipe_id,
            {"run_id": run["run_id"], "status": "failed", "inputs": run["values"]},
        )
        self.store.record_execution(
            run["webhook_id"],
            run["run_id"],
            "failed",
            error=f"{type(error).__name__}: {error}",
        )
