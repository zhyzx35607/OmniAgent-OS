"""Fault-injection demonstration for durable distributed execution."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .coordinator import Coordinator
from .protocol import message


def _start_worker(assignment: dict[str, Any], worker_id: str) -> subprocess.Popen[str]:
    source_root = str(Path(__file__).resolve().parents[2])
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (source_root, environment.get("PYTHONPATH")))
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "omniagent.distributed.worker"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=environment,
    )
    assert process.stdin is not None
    process.stdin.write(
        message(
            "assignment",
            assignment["task_id"],
            assignment["idempotency_key"],
            worker_id,
            spec=assignment["spec"],
            attempt=assignment["attempt"],
            lease_until=assignment["lease_until"],
            trace_context=assignment.get("trace_context"),
        ).encode()
        + "\n"
    )
    process.stdin.flush()
    process.stdin.close()
    process.stdin = None
    return process


def run_demo(store: str | Path | None = None) -> dict[str, Any]:
    temporary = tempfile.TemporaryDirectory() if store is None else None
    path = Path(store) if store else Path(temporary.name) / "distributed.sqlite"
    coordinator = Coordinator(path, lease_seconds=1.0, max_attempts=3)
    key = coordinator.submit(
        "graph-node-1", {"operation": "sleep_add", "value": 20, "add": 22, "delay": 3}
    )
    first = coordinator.assign("worker-a")
    assert first is not None
    worker = _start_worker(first, "worker-a")
    time.sleep(0.1)
    worker.send_signal(signal.SIGKILL)
    worker.wait(timeout=3)

    time.sleep(1.05)
    coordinator = Coordinator(path, lease_seconds=1.0, max_attempts=3)
    second = coordinator.assign("worker-b")
    if second is None:
        raise RuntimeError("recovered coordinator did not reassign expired task")
    replacement = _start_worker(second, "worker-b")
    while True:
        try:
            stdout, _ = replacement.communicate(timeout=0.1)
            break
        except subprocess.TimeoutExpired:
            if not coordinator.heartbeat(second["task_id"], "worker-b"):
                replacement.kill()
                raise RuntimeError("replacement worker lost its lease") from None
    result_message = json.loads(stdout)
    if result_message["kind"] != "result":
        raise RuntimeError("worker returned an invalid result message")
    committed = coordinator.commit(
        second["task_id"],
        second["idempotency_key"],
        "worker-b",
        result_message["payload"]["result"],
    )
    events = coordinator.events()
    recovered = Coordinator(path)
    state = recovered.state["graph-node-1"]
    outcome = {
        "task_id": "graph-node-1",
        "idempotency_key": key,
        "result": state.get("result"),
        "status": state["status"],
        "attempts": state["attempts"],
        "committed": committed,
        "committed_result_count": recovered.result_count(key),
        "event_kinds": [event["kind"] for event in events],
        "replay_matches": recovered.state == coordinator.state,
    }
    if temporary:
        temporary.cleanup()
    return outcome
