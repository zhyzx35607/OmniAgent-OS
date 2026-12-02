"""Atomic SQLite storage for task ownership and fencing state."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Protocol, TypeVar

from .model import Lease

T = TypeVar("T")


class LeaseStore(Protocol):
    def transaction(self, operation: Any) -> Any: ...


class SQLiteLeaseStore:
    """SQLite store whose immediate transactions serialize competing coordinators."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at REAL NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending', 'leased', 'completed'))
                );
                CREATE TABLE IF NOT EXISTS task_fences (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id), fence INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS leases (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id), worker_id TEXT NOT NULL,
                    fence INTEGER NOT NULL, acquired_at REAL NOT NULL, expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lease_requests (
                    request_id TEXT PRIMARY KEY, task_id TEXT, fence INTEGER, worker_id TEXT
                );
                CREATE TABLE IF NOT EXISTS completions (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id), worker_id TEXT NOT NULL,
                    fence INTEGER NOT NULL, result TEXT NOT NULL, completed_at REAL NOT NULL
                );
                """
            )
            # Databases created by the initial release had no worker_id column.
            columns = {row["name"] for row in db.execute("PRAGMA table_info(lease_requests)")}
            if "worker_id" not in columns:
                db.execute("ALTER TABLE lease_requests ADD COLUMN worker_id TEXT")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def transaction(self, operation: Any) -> T:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                result = operation(db)
                db.commit()
                return result
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def lease(row: sqlite3.Row | None) -> Lease | None:
        if row is None:
            return None
        return Lease(
            row["task_id"],
            row["worker_id"],
            row["fence"],
            row["acquired_at"],
            row["expires_at"],
        )

    @staticmethod
    def encode(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
