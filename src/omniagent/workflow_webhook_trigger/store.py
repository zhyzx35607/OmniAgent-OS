"""SQLite persistence for workflow trigger links and their execution history."""

from __future__ import annotations

import json
import secrets
import sqlite3
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_values(values: Any) -> dict[str, str]:
    if not isinstance(values, dict) or any(
        not isinstance(name, str) or not isinstance(value, str)
        for name, value in values.items()
    ):
        raise ValueError("工作流参数必须是字符串键和值组成的对象")
    return values


class WorkflowWebhookStore:
    """Persist enabled links and run references for reusable workflow recipes."""

    def __init__(self, root_or_db_path: str | Path):
        path = Path(root_or_db_path).expanduser()
        self.path = (
            path
            if path.suffix in {".sqlite", ".sqlite3", ".db"}
            else path / "workflow-webhooks.sqlite"
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflow_webhooks (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    token TEXT NOT NULL UNIQUE,
                    provider TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_webhook_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    webhook_id TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    values_json TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    finished_at TEXT,
                    output_url TEXT,
                    error TEXT,
                    FOREIGN KEY (webhook_id) REFERENCES workflow_webhooks(id)
                );
                CREATE INDEX IF NOT EXISTS workflow_webhook_runs_history
                    ON workflow_webhook_runs(webhook_id, id DESC);
                """
            )

    def create(
        self,
        workflow_id: str,
        workflow_name: str,
        provider: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(workflow_id, str) or not workflow_id:
            raise ValueError("请选择已有工作流")
        if not isinstance(workflow_name, str) or not workflow_name.strip():
            raise ValueError("工作流名称不能为空")
        if provider is not None and (not isinstance(provider, str) or not provider.strip()):
            raise ValueError("执行服务商不能为空")
        webhook_id = uuid.uuid4().hex
        now = _now()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """INSERT INTO workflow_webhooks
                   (id, workflow_id, workflow_name, token, provider, enabled, created_at,
                    updated_at)
                   VALUES (?, ?, ?, ?, ?, 1, ?, ?)""",
                (
                    webhook_id,
                    workflow_id,
                    workflow_name,
                    secrets.token_urlsafe(32),
                    provider,
                    now,
                    now,
                ),
            )
        return self.get(webhook_id)

    def list(self) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT * FROM workflow_webhooks ORDER BY created_at DESC, id"
            ).fetchall()
            return [self._serialize(db, row) for row in rows]

    def get(self, webhook_id: str) -> dict[str, Any]:
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM workflow_webhooks WHERE id=?", (webhook_id,)
            ).fetchone()
            if row is None:
                raise KeyError(webhook_id)
            return self._serialize(db, row)

    def find_by_token(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str) or not token:
            raise KeyError("webhook")
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM workflow_webhooks WHERE token=?", (token,)
            ).fetchone()
            if row is None:
                raise KeyError("webhook")
            return self._serialize(db, row)

    def update(self, webhook_id: str, *, enabled: bool) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise ValueError("enabled 必须是布尔值")
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                "UPDATE workflow_webhooks SET enabled=?, updated_at=? WHERE id=?",
                (int(enabled), _now(), webhook_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(webhook_id)
        return self.get(webhook_id)

    def rotate(self, webhook_id: str) -> dict[str, Any]:
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                "UPDATE workflow_webhooks SET token=?, updated_at=? WHERE id=?",
                (secrets.token_urlsafe(32), _now(), webhook_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(webhook_id)
        return self.get(webhook_id)

    def delete(self, webhook_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute("DELETE FROM workflow_webhooks WHERE id=?", (webhook_id,))
            if cursor.rowcount == 0:
                raise KeyError(webhook_id)
            db.execute("DELETE FROM workflow_webhook_runs WHERE webhook_id=?", (webhook_id,))

    def begin_trigger(self, token: str, values: dict[str, str]) -> dict[str, Any]:
        values = _validate_values(values)
        run_id = uuid.uuid4().hex
        received_at = _now()
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT * FROM workflow_webhooks WHERE token=?", (token,)
            ).fetchone()
            if row is None:
                raise KeyError("webhook")
            if not row["enabled"]:
                raise ValueError("工作流触发链接已停用")
            db.execute(
                """INSERT INTO workflow_webhook_runs
                   (webhook_id, run_id, status, values_json, received_at)
                   VALUES (?, ?, 'running', ?, ?)""",
                (
                    row["id"],
                    run_id,
                    json.dumps(values, ensure_ascii=False, sort_keys=True, allow_nan=False),
                    received_at,
                ),
            )
            return {
                "webhook_id": row["id"],
                "workflow_id": row["workflow_id"],
                "workflow_name": row["workflow_name"],
                "provider": row["provider"],
                "run_id": run_id,
                "received_at": received_at,
                "values": values,
            }

    def record_execution(
        self,
        webhook_id: str,
        run_id: str,
        status: str,
        output_url: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        if status not in {"completed", "failed"}:
            raise ValueError("运行结果必须是 completed 或 failed")
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute(
                """UPDATE workflow_webhook_runs
                   SET status=?, finished_at=?, output_url=?, error=?
                   WHERE webhook_id=? AND run_id=?""",
                (status, _now(), output_url, error, webhook_id, run_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(run_id)
        return self.get(webhook_id)

    def _serialize(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["enabled"] = bool(result["enabled"])
        result["history"] = [
            {
                **dict(run),
                "values": json.loads(run["values_json"]),
            }
            for run in db.execute(
                """SELECT run_id, status, values_json, received_at, finished_at, output_url, error
                   FROM workflow_webhook_runs WHERE webhook_id=? ORDER BY id DESC""",
                (row["id"],),
            ).fetchall()
        ]
        for run in result["history"]:
            run.pop("values_json")
        return result
