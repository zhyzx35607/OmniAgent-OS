"""SQLite persistence and recurrence calculations for workflow schedules."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_FREQUENCIES = {"once", "daily", "weekly"}
_LOCAL_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$")


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _local_datetime(value: str) -> datetime:
    if not isinstance(value, str) or not _LOCAL_DATETIME.fullmatch(value):
        raise ValueError("运行时间请使用 YYYY-MM-DDTHH:MM[:SS] 格式")
    try:
        return datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError("运行时间无效") from error


def _zone(value: str) -> ZoneInfo:
    if not isinstance(value, str) or not value:
        raise ValueError("时区不能为空")
    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError(f"未知时区：{value}") from error


def _instant(local: datetime, zone: ZoneInfo) -> datetime:
    """Resolve local wall time, moving a nonexistent DST time to its next valid time."""
    candidate = local.replace(tzinfo=zone, fold=0)
    resolved = candidate.astimezone(UTC).astimezone(zone)
    if resolved.replace(tzinfo=None) != local:
        candidate = resolved
    return candidate.astimezone(UTC)


def _validate_values(values: Any) -> dict[str, str]:
    if not isinstance(values, dict) or any(
        not isinstance(name, str) or not isinstance(value, str)
        for name, value in values.items()
    ):
        raise ValueError("工作流输入必须是字符串键和值组成的对象")
    return values


class WorkflowScheduleStore:
    """Store schedules and their ordinary task run references in SQLite."""

    def __init__(self, root_or_db_path: str | Path):
        path = Path(root_or_db_path).expanduser()
        self.path = (
            path
            if path.suffix in {".sqlite", ".sqlite3", ".db"}
            else path / "workflow-schedules.sqlite"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflow_schedules (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    values_json TEXT NOT NULL,
                    frequency TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    start_at TEXT NOT NULL,
                    provider TEXT,
                    enabled INTEGER NOT NULL,
                    next_run_at TEXT,
                    missed_count INTEGER NOT NULL DEFAULT 0,
                    last_missed_at TEXT,
                    last_run_id TEXT,
                    last_run_status TEXT,
                    last_run_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_schedule_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schedule_id TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    planned_at TEXT NOT NULL,
                    trigger TEXT NOT NULL DEFAULT 'scheduled',
                    finished_at TEXT,
                    output_url TEXT,
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS workflow_schedule_runs_schedule
                    ON workflow_schedule_runs(schedule_id, id DESC);
                """
            )
            run_columns = {
                row[1]
                for row in db.execute("PRAGMA table_info(workflow_schedule_runs)")
            }
            if "trigger" not in run_columns:
                db.execute(
                    """ALTER TABLE workflow_schedule_runs
                       ADD COLUMN trigger TEXT NOT NULL DEFAULT 'scheduled'"""
                )

    def create(
        self,
        workflow_id: str,
        values: dict[str, str],
        frequency: str,
        timezone: str,
        start_at: str,
        provider: str | None = None,
        workflow_name: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(workflow_id, str) or not workflow_id:
            raise ValueError("请选择已有工作流")
        if frequency not in _FREQUENCIES:
            raise ValueError("运行频率必须是 once、daily 或 weekly")
        values = _validate_values(values)
        local = _local_datetime(start_at)
        zone = _zone(timezone)
        next_run = _instant(local, zone)
        if next_run <= datetime.now(UTC):
            raise ValueError("首次运行时间必须晚于当前时间")
        workflow_name = workflow_name or workflow_id
        if not isinstance(workflow_name, str) or not workflow_name.strip():
            raise ValueError("工作流名称不能为空")
        if provider is not None and (not isinstance(provider, str) or not provider.strip()):
            raise ValueError("执行服务商不能为空")
        now = _utc_text(datetime.now(UTC))
        schedule_id = uuid.uuid4().hex
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """INSERT INTO workflow_schedules
                   (id, workflow_id, workflow_name, values_json, frequency, timezone,
                    start_at, provider, enabled, next_run_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
                (
                    schedule_id,
                    workflow_id,
                    workflow_name,
                    json.dumps(values, ensure_ascii=False, sort_keys=True),
                    frequency,
                    timezone,
                    start_at,
                    provider,
                    _utc_text(next_run),
                    now,
                    now,
                ),
            )
        return self.get(schedule_id)

    def list(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT * FROM workflow_schedules ORDER BY enabled DESC, next_run_at, created_at"
            ).fetchall()
            return [self._serialize(db, row) for row in rows]

    def get(self, schedule_id: str) -> dict[str, Any]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM workflow_schedules WHERE id = ?", (schedule_id,)
            ).fetchone()
            if row is None:
                raise KeyError(schedule_id)
            return self._serialize(db, row)

    def update(self, schedule_id: str, **changes: Any) -> dict[str, Any]:
        allowed = {
            "workflow_id", "workflow_name", "values", "frequency", "timezone", "start_at",
            "provider",
        }
        if set(changes) - allowed:
            raise ValueError("不支持修改此定时任务字段")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM workflow_schedules WHERE id = ?", (schedule_id,)
            ).fetchone()
            if row is None:
                raise KeyError(schedule_id)
            workflow_id = changes.get("workflow_id", row["workflow_id"])
            workflow_name = changes.get("workflow_name", row["workflow_name"])
            values = _validate_values(changes.get("values", json.loads(row["values_json"])))
            frequency = changes.get("frequency", row["frequency"])
            timezone = changes.get("timezone", row["timezone"])
            start_at = changes.get("start_at", row["start_at"])
            provider = changes.get("provider", row["provider"])
            if not isinstance(workflow_id, str) or not workflow_id:
                raise ValueError("请选择已有工作流")
            if not isinstance(workflow_name, str) or not workflow_name.strip():
                raise ValueError("工作流名称不能为空")
            if frequency not in _FREQUENCIES:
                raise ValueError("运行频率必须是 once、daily 或 weekly")
            if provider is not None and (not isinstance(provider, str) or not provider.strip()):
                raise ValueError("执行服务商不能为空")
            timing_changed = any(
                key in changes for key in ("frequency", "timezone", "start_at")
            )
            if timing_changed:
                zone = _zone(timezone)
                if "start_at" in changes:
                    local = _local_datetime(start_at)
                    next_run = _instant(local, zone)
                    if next_run <= datetime.now(UTC):
                        raise ValueError("下次运行时间必须晚于当前时间")
                else:
                    if row["next_run_at"] is None:
                        raise ValueError("请指定新的下次运行时间")
                    next_run = _parse_utc(row["next_run_at"])
                    start_at = next_run.astimezone(zone).replace(tzinfo=None).isoformat(
                        timespec="seconds"
                    )
                next_run_at = _utc_text(next_run)
            else:
                next_run_at = row["next_run_at"]
            enabled = int(
                bool(row["enabled"]) or (timing_changed and row["next_run_at"] is None)
            )
            db.execute(
                """UPDATE workflow_schedules SET workflow_id=?, workflow_name=?, values_json=?,
                   frequency=?, timezone=?, start_at=?, provider=?, enabled=?, next_run_at=?,
                   updated_at=? WHERE id=?""",
                (
                    workflow_id,
                    workflow_name,
                    json.dumps(values, ensure_ascii=False, sort_keys=True),
                    frequency,
                    timezone,
                    start_at,
                    provider,
                    enabled,
                    next_run_at,
                    _utc_text(datetime.now(UTC)),
                    schedule_id,
                ),
            )
        return self.get(schedule_id)

    def pause(self, schedule_id: str) -> dict[str, Any]:
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                """UPDATE workflow_schedules SET enabled=0, updated_at=?
                   WHERE id=? AND next_run_at IS NOT NULL""",
                (_utc_text(datetime.now(UTC)), schedule_id),
            )
            if cursor.rowcount == 0:
                self._require(schedule_id, db)
        return self.get(schedule_id)

    def resume(self, schedule_id: str) -> dict[str, Any]:
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute(
                "SELECT next_run_at FROM workflow_schedules WHERE id=?", (schedule_id,)
            ).fetchone()
            if row is None:
                raise KeyError(schedule_id)
            if row[0] is None:
                raise ValueError("一次性任务已到期，请修改下次运行时间后再启用")
            db.execute(
                "UPDATE workflow_schedules SET enabled=1, updated_at=? WHERE id=?",
                (_utc_text(datetime.now(UTC)), schedule_id),
            )
        # Resuming a schedule may skip occurrences that elapsed while paused, but it
        # must not mark an execution already running in this process as interrupted.
        self.recover_missed(schedule_id=schedule_id, recover_running=False)
        return self.get(schedule_id)

    def delete(self, schedule_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute("DELETE FROM workflow_schedules WHERE id=?", (schedule_id,))
            if cursor.rowcount == 0:
                raise KeyError(schedule_id)
            db.execute("DELETE FROM workflow_schedule_runs WHERE schedule_id=?", (schedule_id,))

    def recover_missed(
        self,
        now: datetime | None = None,
        schedule_id: str | None = None,
        *,
        recover_running: bool = True,
    ) -> int:
        """Skip overdue occurrences after restart and mark unfinished launches as missed."""
        current = _as_utc(now or datetime.now(UTC))
        current_text = _utc_text(current)
        missed = 0
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            if recover_running:
                running_query = "SELECT * FROM workflow_schedule_runs WHERE status='running'"
                running_args: tuple[Any, ...] = ()
                if schedule_id is not None:
                    running_query += " AND schedule_id=?"
                    running_args = (schedule_id,)
                for run in db.execute(running_query, running_args).fetchall():
                    db.execute(
                        """UPDATE workflow_schedule_runs SET status='missed', finished_at=?, error=?
                           WHERE id=?""",
                        (current_text, "服务重启时运行尚未完成，已跳过", run["id"]),
                    )
                    db.execute(
                        """UPDATE workflow_schedules SET missed_count=missed_count+1,
                           last_missed_at=?, updated_at=? WHERE id=?""",
                        (run["planned_at"], current_text, run["schedule_id"]),
                    )
                    db.execute(
                        """UPDATE workflow_schedules SET last_run_status='missed'
                           WHERE id=? AND last_run_id=?""",
                        (run["schedule_id"], run["run_id"]),
                    )
                    missed += 1

            query = (
                "SELECT * FROM workflow_schedules "
                "WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=?"
            )
            query_args: tuple[Any, ...] = (current_text,)
            if schedule_id is not None:
                query += " AND id=?"
                query_args = (current_text, schedule_id)
            for row in db.execute(query, query_args).fetchall():
                due_at = row["next_run_at"]
                count = 0
                while due_at is not None and _parse_utc(due_at) <= current:
                    count += 1
                    due_at = self._next_after(row, due_at)
                next_run = due_at
                enabled = row["enabled"]
                if row["frequency"] == "once":
                    next_run = None
                    enabled = 0
                latest_missed = self._previous_due(row, row["next_run_at"], count)
                db.execute(
                    """UPDATE workflow_schedules SET enabled=?, next_run_at=?,
                       missed_count=missed_count+?, last_missed_at=?, last_run_status='missed',
                       updated_at=? WHERE id=?""",
                    (enabled, next_run, count, latest_missed, current_text, row["id"]),
                )
                missed += count
        return missed

    def claim_due(self, now: datetime | None = None) -> list[dict[str, Any]]:
        current = _as_utc(now or datetime.now(UTC))
        current_text = _utc_text(current)
        claimed: list[dict[str, Any]] = []
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.row_factory = sqlite3.Row
            rows = db.execute(
                """SELECT * FROM workflow_schedules
                   WHERE enabled=1 AND next_run_at IS NOT NULL AND next_run_at<=?
                   ORDER BY next_run_at""",
                (current_text,),
            ).fetchall()
            for row in rows:
                planned_at = row["next_run_at"]
                run_id = uuid.uuid4().hex
                next_run = self._next_after(row, planned_at)
                enabled = row["enabled"] if row["frequency"] != "once" else 0
                db.execute(
                    """UPDATE workflow_schedules SET enabled=?, next_run_at=?, last_run_id=?,
                       last_run_status='running', last_run_at=?, updated_at=? WHERE id=?""",
                    (enabled, next_run, run_id, current_text, current_text, row["id"]),
                )
                db.execute(
                    """INSERT INTO workflow_schedule_runs
                       (schedule_id, run_id, status, planned_at, trigger)
                       VALUES (?, ?, 'running', ?, 'scheduled')""",
                    (row["id"], run_id, planned_at),
                )
                claimed.append({
                    **dict(row),
                    "id": row["id"],
                    "values": json.loads(row["values_json"]),
                    "run_id": run_id,
                    "planned_at": planned_at,
                    "trigger": "scheduled",
                    "next_run_at": next_run,
                    "enabled": bool(enabled),
                })
        return claimed

    def begin_run(
        self, schedule_id: str, planned_at: datetime | None = None
    ) -> dict[str, Any]:
        """Create a history entry for an immediate run without changing its recurrence."""
        current = _as_utc(planned_at or datetime.now(UTC))
        current_text = _utc_text(current)
        run_id = uuid.uuid4().hex
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM workflow_schedules WHERE id=?", (schedule_id,)
            ).fetchone()
            if row is None:
                raise KeyError(schedule_id)
            db.execute(
                """UPDATE workflow_schedules SET last_run_id=?, last_run_status='running',
                   last_run_at=?, updated_at=? WHERE id=?""",
                (run_id, current_text, current_text, schedule_id),
            )
            db.execute(
                """INSERT INTO workflow_schedule_runs
                   (schedule_id, run_id, status, planned_at, trigger)
                   VALUES (?, ?, 'running', ?, 'manual')""",
                (schedule_id, run_id, current_text),
            )
            return {
                **dict(row),
                "values": json.loads(row["values_json"]),
                "run_id": run_id,
                "planned_at": current_text,
                "trigger": "manual",
                "enabled": bool(row["enabled"]),
            }

    def record_execution(
        self,
        schedule_id: str,
        run_id: str,
        status: str,
        output_url: str | None = None,
        error: str | None = None,
        planned_at: str | None = None,
    ) -> dict[str, Any]:
        if status not in {"completed", "failed"}:
            raise ValueError("运行结果必须是 completed 或 failed")
        finished_at = _utc_text(datetime.now(UTC))
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                """UPDATE workflow_schedule_runs SET status=?, finished_at=?, output_url=?, error=?
                   WHERE schedule_id=? AND run_id=?""",
                (status, finished_at, output_url, error, schedule_id, run_id),
            )
            if cursor.rowcount == 0:
                if planned_at is None:
                    raise KeyError(run_id)
                db.execute(
                    """INSERT INTO workflow_schedule_runs
                       (schedule_id, run_id, status, planned_at, trigger,
                        finished_at, output_url, error)
                       VALUES (?, ?, ?, ?, 'scheduled', ?, ?, ?)""",
                    (schedule_id, run_id, status, planned_at, finished_at, output_url, error),
                )
            db.execute(
                """UPDATE workflow_schedules SET last_run_id=?, last_run_status=?,
                   last_run_at=?, updated_at=? WHERE id=? AND last_run_id=?""",
                (run_id, status, finished_at, finished_at, schedule_id, run_id),
            )
            self._require(schedule_id, db)
        return self.get(schedule_id)

    def _require(self, schedule_id: str, db: sqlite3.Connection) -> sqlite3.Row:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM workflow_schedules WHERE id=?", (schedule_id,)).fetchone()
        if row is None:
            raise KeyError(schedule_id)
        return row

    def _serialize(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["values"] = json.loads(result.pop("values_json"))
        result["enabled"] = bool(result["enabled"])
        result["next_runs"] = self._next_runs(row, 3)
        result["history"] = [
            dict(run)
            for run in db.execute(
                """SELECT run_id, status, trigger, planned_at, finished_at, output_url, error
                   FROM workflow_schedule_runs WHERE schedule_id=? ORDER BY id DESC""",
                (row["id"],),
            ).fetchall()
        ]
        return result

    def _next_runs(self, row: sqlite3.Row, count: int) -> list[str]:
        due_at = row["next_run_at"]
        if due_at is None:
            return []
        runs = []
        for _ in range(count):
            if due_at is None:
                break
            runs.append(due_at)
            due_at = self._next_after(row, due_at)
        return runs

    def _next_after(self, row: sqlite3.Row, due_at: str) -> str | None:
        if row["frequency"] == "once":
            return None
        zone = _zone(row["timezone"])
        start = _local_datetime(row["start_at"])
        planned_date = _parse_utc(due_at).astimezone(zone).date()
        days = 1 if row["frequency"] == "daily" else 7
        local = datetime.combine(planned_date + timedelta(days=days), start.time())
        return _utc_text(_instant(local, zone))

    def _previous_due(self, row: sqlite3.Row, first_due: str, count: int) -> str:
        due_at = first_due
        for _ in range(max(0, count - 1)):
            next_due = self._next_after(row, due_at)
            if next_due is None:
                break
            due_at = next_due
        return due_at


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("调度时间必须包含时区")
    return value.astimezone(UTC)
