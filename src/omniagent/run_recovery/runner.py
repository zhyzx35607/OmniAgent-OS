"""Sequential run executor that commits each successful step before advancing."""

from __future__ import annotations

import inspect
import time
from collections.abc import Callable
from typing import Any

from .model import RunCheckpoint, Step
from .planner import RecoveryDecision, plan_recovery
from .store import CheckpointStore


class RecoverableRun:
    def __init__(self, store: CheckpointStore, *, max_age: float = 86400,
                 clock: Callable[[], float] = time.time):
        self.store, self.max_age, self.clock = store, max_age, clock

    async def run(self, *, run_id: str, graph_fingerprint: str,
                  steps: tuple[Step, ...], handlers: dict[str, Callable[[dict[str, Any]], Any]],
                  initial_state: dict[str, Any] | None = None,
                  checkpoint_digest: str | None = None,
                  artifacts: tuple[str, ...] = ()) -> dict[str, Any]:
        state = dict(initial_state or {})
        completed: tuple[str, ...] = ()
        if checkpoint_digest:
            try:
                saved = self.store.get(checkpoint_digest)
            except ValueError as error:
                decision = RecoveryDecision("corrupt", None, (), (str(error),))
                return {**decision.to_dict(), "state": state}
            decision = plan_recovery(saved, run_id=run_id, graph_fingerprint=graph_fingerprint,
                                     steps=steps, now=self.clock(), max_age=self.max_age)
            if decision.status != "resumable":
                return {**decision.to_dict(), "state": state}
            state = dict(saved.state or {})
            completed, artifacts = saved.completed_steps, saved.artifacts
        else:
            decision = RecoveryDecision("resumable", steps[0].step_id if steps else None)
        latest = checkpoint_digest
        for step in steps[len(completed):]:
            handler = handlers.get(step.step_id)
            if handler is None:
                raise ValueError(f"missing handler for step {step.step_id}")
            result = handler(dict(state))
            if inspect.isawaitable(result):
                result = await result
            if not isinstance(result, dict):
                raise ValueError(f"step {step.step_id} must return a state object")
            state = result
            completed += (step.step_id,)
            refs = tuple(sorted(set(artifacts) | set(state.get("artifact_refs", []))))
            checkpoint = RunCheckpoint(run_id, graph_fingerprint, steps, completed,
                                       state, refs, self.clock())
            latest = self.store.put(checkpoint)
        return {"status": "completed", "state": state, "completed_steps": list(completed),
                "checkpoint_digest": latest}
