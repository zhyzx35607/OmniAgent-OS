"""Transactional SQLite lease authority with monotonically increasing epochs."""

from __future__ import annotations

import math
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

T = TypeVar("T")


class Clock(Protocol):
    """Callable clock interface returning Unix time in seconds."""

    def __call__(self) -> float: ...


@dataclass(frozen=True)
class Lease:
    """A task's current ownership claim and its fencing epoch."""

    task_id: str
    attempt_id: str
    worker_id: str
    epoch: int
    expires_at: float

    def __post_init__(self) -> None:
        _validate_id(self.task_id, "task_id")
        _validate_id(self.attempt_id, "attempt_id")
        _validate_id(self.worker_id, "worker_id")
        if isinstance(self.epoch, bool) or not isinstance(self.epoch, int) or self.epoch < 1:
            raise ValueError("epoch must be a positive integer")
        _validate_finite(self.expires_at, "expires_at")


class LeaseAuthority:
    """SQLite lease state serialized by ``BEGIN IMMEDIATE`` transactions.

    Lease rows remain after expiry so a later acquisition or ownership transfer
    can increment, rather than reset, the task's fencing epoch. ``current``
    returns the latest row even when its lease has expired. Callers can compare
    ``expires_at`` with their injected clock when they need an active lease.
    """

    def __init__(self, database_path: str | Path, *, clock: Clock = time.time):
        if not callable(clock):
            raise TypeError("clock must be callable")
        self.clock = clock
        raw_path = str(database_path)
        self._uri = raw_path.startswith("file:")
        self._memory_keeper: sqlite3.Connection | None = None
        if raw_path == ":memory:":
            raw_path = f"file:execution-leases-{uuid.uuid4().hex}?mode=memory&cache=shared"
            self._uri = True
            self._memory_keeper = sqlite3.connect(raw_path, uri=True, isolation_level=None)
        elif not self._uri:
            Path(raw_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.database_path = raw_path
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        """Open a configured connection for a transaction shared with result admission."""
        db = sqlite3.connect(
            self.database_path,
            timeout=30,
            isolation_level=None,
            uri=self._uri,
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def transaction(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        """Run an operation atomically with competing authorities serialized."""
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            result = operation(db)
            db.commit()
            return result
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def acquire(
        self, task_id: str, attempt_id: str, worker_id: str, ttl_seconds: float
    ) -> Lease | None:
        """Claim an unowned or expired task, preserving idempotency for its owner."""
        _validate_id(task_id, "task_id")
        _validate_id(attempt_id, "attempt_id")
        _validate_id(worker_id, "worker_id")
        ttl = _validate_ttl(ttl_seconds)

        def claim(db: sqlite3.Connection) -> Lease | None:
            now = self._now()
            row = db.execute(
                "SELECT task_id,attempt_id,worker_id,epoch,expires_at "
                "FROM execution_leases WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is not None and row["expires_at"] > now:
                if row["attempt_id"] == attempt_id and row["worker_id"] == worker_id:
                    return _lease(row)
                return None

            epoch = 1 if row is None else row["epoch"] + 1
            expires_at = now + ttl
            if not math.isfinite(expires_at):
                raise ValueError("lease expiry must be finite")
            db.execute(
                "INSERT INTO execution_leases "
                "(task_id,attempt_id,worker_id,epoch,expires_at,updated_at) "
                "VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(task_id) DO UPDATE SET attempt_id=excluded.attempt_id, "
                "worker_id=excluded.worker_id, epoch=excluded.epoch, "
                "expires_at=excluded.expires_at, updated_at=excluded.updated_at",
                (task_id, attempt_id, worker_id, epoch, expires_at, now),
            )
            return Lease(task_id, attempt_id, worker_id, epoch, expires_at)

        return self.transaction(claim)

    def renew(
        self,
        task_id: str,
        attempt_id: str,
        worker_id: str,
        epoch: int,
        ttl_seconds: float,
    ) -> Lease | None:
        """Extend an active lease only when its complete ownership tuple matches."""
        _validate_id(task_id, "task_id")
        _validate_id(attempt_id, "attempt_id")
        _validate_id(worker_id, "worker_id")
        _validate_epoch(epoch)
        ttl = _validate_ttl(ttl_seconds)

        def extend(db: sqlite3.Connection) -> Lease | None:
            now = self._now()
            expires_at = now + ttl
            if not math.isfinite(expires_at):
                raise ValueError("lease expiry must be finite")
            changed = db.execute(
                "UPDATE execution_leases SET expires_at=?, updated_at=? "
                "WHERE task_id=? AND attempt_id=? AND worker_id=? AND epoch=? AND expires_at>?",
                (expires_at, now, task_id, attempt_id, worker_id, epoch, now),
            ).rowcount
            if not changed:
                return None
            return Lease(task_id, attempt_id, worker_id, epoch, expires_at)

        return self.transaction(extend)

    def expire(self, task_id: str, attempt_id: str, worker_id: str, epoch: int) -> bool:
        """Expire an active matching lease while retaining its epoch history."""
        _validate_id(task_id, "task_id")
        _validate_id(attempt_id, "attempt_id")
        _validate_id(worker_id, "worker_id")
        _validate_epoch(epoch)

        def mark_expired(db: sqlite3.Connection) -> bool:
            now = self._now()
            changed = db.execute(
                "UPDATE execution_leases SET expires_at=?, updated_at=? "
                "WHERE task_id=? AND attempt_id=? AND worker_id=? AND epoch=? AND expires_at>?",
                (now, now, task_id, attempt_id, worker_id, epoch, now),
            ).rowcount
            return bool(changed)

        return self.transaction(mark_expired)

    def transfer(
        self, task_id: str, new_attempt_id: str, new_worker_id: str, ttl_seconds: float
    ) -> Lease:
        """Atomically supersede the current owner and issue a larger fencing epoch."""
        _validate_id(task_id, "task_id")
        _validate_id(new_attempt_id, "new_attempt_id")
        _validate_id(new_worker_id, "new_worker_id")
        ttl = _validate_ttl(ttl_seconds)

        def move(db: sqlite3.Connection) -> Lease:
            now = self._now()
            expires_at = now + ttl
            if not math.isfinite(expires_at):
                raise ValueError("lease expiry must be finite")
            row = db.execute(
                "SELECT epoch FROM execution_leases WHERE task_id=?", (task_id,)
            ).fetchone()
            epoch = 1 if row is None else row["epoch"] + 1
            db.execute(
                "INSERT INTO execution_leases "
                "(task_id,attempt_id,worker_id,epoch,expires_at,updated_at) "
                "VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(task_id) DO UPDATE SET attempt_id=excluded.attempt_id, "
                "worker_id=excluded.worker_id, epoch=excluded.epoch, "
                "expires_at=excluded.expires_at, updated_at=excluded.updated_at",
                (task_id, new_attempt_id, new_worker_id, epoch, expires_at, now),
            )
            return Lease(task_id, new_attempt_id, new_worker_id, epoch, expires_at)

        return self.transaction(move)

    def current(self, task_id: str) -> Lease | None:
        """Return the latest lease record, including a record that has expired."""
        _validate_id(task_id, "task_id")

        def read(db: sqlite3.Connection) -> Lease | None:
            row = db.execute(
                "SELECT task_id,attempt_id,worker_id,epoch,expires_at "
                "FROM execution_leases WHERE task_id=?",
                (task_id,),
            ).fetchone()
            return None if row is None else _lease(row)

        return self.transaction(read)

    def _initialize(self) -> None:
        if self._memory_keeper is not None:
            self._memory_keeper.execute("PRAGMA foreign_keys=ON")
            self._memory_keeper.execute("PRAGMA synchronous=FULL")
        else:
            db = self.connect()
            try:
                db.execute("PRAGMA journal_mode=WAL")
            finally:
                db.close()
        self.transaction(
            lambda db: db.execute(
                "CREATE TABLE IF NOT EXISTS execution_leases ("
                "task_id TEXT PRIMARY KEY, "
                "attempt_id TEXT NOT NULL, "
                "worker_id TEXT NOT NULL, "
                "epoch INTEGER NOT NULL CHECK(epoch > 0), "
                "expires_at REAL NOT NULL, "
                "updated_at REAL NOT NULL"
                ")"
            )
        )

    def _now(self) -> float:
        now = self.clock()
        _validate_finite(now, "clock time")
        return float(now)


def _validate_id(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _validate_epoch(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("epoch must be a positive integer")


def _validate_finite(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")


def _validate_ttl(value: float) -> float:
    _validate_finite(value, "ttl_seconds")
    ttl = float(value)
    if ttl <= 0:
        raise ValueError("ttl_seconds must be positive")
    return ttl


def _lease(row: sqlite3.Row) -> Lease:
    return Lease(
        row["task_id"], row["attempt_id"], row["worker_id"], row["epoch"], row["expires_at"]
    )
