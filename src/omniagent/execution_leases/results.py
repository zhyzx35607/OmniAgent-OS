"""Transactional admission of results from the current fenced lease holder."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any


class AdmissionStatus(StrEnum):
    ACCEPTED = "accepted"
    IDEMPOTENT = "idempotent"
    STALE = "stale_epoch"
    CONFLICT = "conflicting_result"


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    task_id: str
    status: AdmissionStatus
    epoch: int
    committed_epoch: int | None = None

    @property
    def accepted(self) -> bool:
        return self.status in (AdmissionStatus.ACCEPTED, AdmissionStatus.IDEMPOTENT)


class ResultAdmission:
    """Admit at most one authoritative result per task using the lease database."""

    def __init__(self, database_path: str | Path, clock: Callable[[], float]):
        self.database_path = str(database_path)
        if not callable(clock):
            raise TypeError("clock must be callable")
        self.clock = clock
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS execution_results (
                    task_id TEXT PRIMARY KEY,
                    attempt_id TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    epoch INTEGER NOT NULL CHECK (epoch > 0),
                    payload_json TEXT NOT NULL,
                    committed_at REAL NOT NULL
                )
                """
            )

    def publish(
        self,
        task_id: str,
        attempt_id: str,
        worker_id: str,
        epoch: int,
        payload: Any,
    ) -> AdmissionResult:
        _validate_identity(task_id, "task_id")
        _validate_identity(attempt_id, "attempt_id")
        _validate_identity(worker_id, "worker_id")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
            raise ValueError("epoch must be a positive integer")
        payload_json = _canonical_json(payload)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = self.clock()
            if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
                raise ValueError("clock must return a finite number")
            committed = connection.execute(
                "SELECT attempt_id, worker_id, epoch, payload_json "
                "FROM execution_results WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if committed is not None:
                committed_epoch = int(committed["epoch"])
                if committed["payload_json"] != payload_json:
                    return AdmissionResult(
                        task_id,
                        AdmissionStatus.CONFLICT,
                        epoch,
                        committed_epoch,
                    )
                if (
                    committed["attempt_id"],
                    committed["worker_id"],
                    committed_epoch,
                ) == (attempt_id, worker_id, epoch):
                    return AdmissionResult(
                        task_id,
                        AdmissionStatus.IDEMPOTENT,
                        epoch,
                        committed_epoch,
                    )

            lease = connection.execute(
                "SELECT attempt_id, worker_id, epoch, expires_at "
                "FROM execution_leases WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if (
                lease is None
                or lease["attempt_id"] != attempt_id
                or lease["worker_id"] != worker_id
                or int(lease["epoch"]) != epoch
                or float(lease["expires_at"]) <= now
            ):
                return AdmissionResult(
                    task_id,
                    AdmissionStatus.STALE,
                    epoch,
                    None if committed is None else int(committed["epoch"]),
                )

            if committed is not None:
                return AdmissionResult(task_id, AdmissionStatus.IDEMPOTENT, epoch, committed_epoch)

            connection.execute(
                "INSERT INTO execution_results "
                "(task_id, attempt_id, worker_id, epoch, payload_json, committed_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, attempt_id, worker_id, epoch, payload_json, now),
            )
            return AdmissionResult(task_id, AdmissionStatus.ACCEPTED, epoch, epoch)

    def ledger(self) -> list[dict[str, Any]]:
        """Return the authoritative results in stable task-id order."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT task_id, attempt_id, worker_id, epoch, payload_json, committed_at "
                "FROM execution_results ORDER BY task_id"
            ).fetchall()
        return [
            {
                "task_id": row["task_id"],
                "attempt_id": row["attempt_id"],
                "worker_id": row["worker_id"],
                "epoch": int(row["epoch"]),
                "payload": json.loads(row["payload_json"]),
                "committed_at": float(row["committed_at"]),
            }
            for row in rows
        ]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.database_path,
            timeout=30,
            isolation_level=None,
            uri=self.database_path.startswith("file:"),
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        return connection


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_identity(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
