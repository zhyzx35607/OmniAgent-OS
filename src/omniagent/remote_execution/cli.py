"""Run a deterministic subprocess workload and replay its JSONL event stream."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import tempfile
from pathlib import Path
from typing import Any

from .core import Coordinator, EventLog
from .model import ResultEnvelope, TaskEnvelope

EVENT_VERSION = 1


def _worker(job, output) -> None:
    task, worker_id = job
    payload = task["payload"]
    value = payload["value"]
    output.put(ResultEnvelope(task["run_id"], task["task_id"], task["attempt"], worker_id,
                              {"value": value * 2}).__dict__)


def run_workload(seed: int = 7, *, inject_loss: bool = True) -> str:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an integer")
    events: list[dict[str, Any]] = []
    def record(kind: str, **data: Any) -> None:
        events.append({"version": EVENT_VERSION, "kind": kind, **data})
    with tempfile.TemporaryDirectory(prefix="omniagent-remote-", dir=Path.cwd()) as directory:
        clock = [100.0]
        coordinator = Coordinator(EventLog(Path(directory) / "events.jsonl"), lease_seconds=3,
                                  clock=lambda: clock[0])
        tasks = [TaskEnvelope(f"run-{seed}", f"task-{index}", 1, (), {"value": seed + index})
                 for index in range(3)]
        for task in tasks:
            coordinator.submit(task)
            record("task.submitted", task_id=task.task_id, run_id=task.run_id)
        lost = coordinator.dispatch("worker-lost") if inject_loss else None
        if lost:
            record("lease.assigned", task_id=lost.task.task_id, worker_id=lost.worker_id,
                   attempt=lost.task.attempt, expires_at=lost.expires_at)
            clock[0] = lost.expires_at
            record("worker.lost", task_id=lost.task.task_id, worker_id=lost.worker_id)
        context = multiprocessing.get_context("spawn")
        for worker_id in ("worker-a", "worker-b"):
            while True:
                lease = coordinator.dispatch(worker_id)
                if lease is None:
                    break
                record("lease.assigned", task_id=lease.task.task_id, worker_id=worker_id,
                       attempt=lease.task.attempt, expires_at=lease.expires_at)
                queue = context.Queue()
                process = context.Process(
                    target=_worker, args=((lease.task.__dict__, worker_id), queue)
                )
                process.start()
                try:
                    result = queue.get(timeout=10)
                    process.join(timeout=10)
                    if process.exitcode != 0:
                        raise RuntimeError("worker process failed")
                finally:
                    if process.is_alive():
                        process.terminate()
                        process.join()
                    queue.close()
                    queue.join_thread()
                envelope = ResultEnvelope(**result)
                status = coordinator.reconcile(envelope)
                record("result", task_id=envelope.task_id, worker_id=worker_id,
                       attempt=envelope.attempt, status=status, value=envelope.result)
                if status == "accepted":
                    record("completion", task_id=envelope.task_id, worker_id=worker_id,
                           attempt=envelope.attempt)
        # Replay only the stable summary fields, excluding wall-clock and temp paths.
        state = coordinator.state
        summary = {"version": EVENT_VERSION, "seed": seed, "events": events,
                   "tasks": {key: {"status": value["status"], "attempt": value["attempt"]}
                             for key, value in sorted(state["tasks"].items())}}
        return json.dumps(summary, sort_keys=True, separators=(",", ":")) + "\n"


def replay_jsonl(path: str | Path) -> dict[str, Any]:
    summary = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(summary, dict) or summary.get("version") != EVENT_VERSION:
        raise ValueError("unsupported replay version")
    events = summary.get("events")
    if not isinstance(events, list):
        raise ValueError("replay events must be a list")
    completions = {event["task_id"] for event in events if event.get("kind") == "completion"}
    submitted = {event["task_id"] for event in events if event.get("kind") == "task.submitted"}
    if completions != submitted:
        raise ValueError("replay contains incomplete tasks")
    return {"seed": summary["seed"], "completed": len(completions),
            "recovered": any(event.get("kind") == "worker.lost" for event in events),
            "tasks": summary["tasks"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--replay", type=Path)
    args = parser.parse_args()
    if args.replay:
        print(json.dumps(replay_jsonl(args.replay), sort_keys=True, separators=(",", ":")))
    else:
        print(run_workload(args.seed), end="")


if __name__ == "__main__":
    main()
