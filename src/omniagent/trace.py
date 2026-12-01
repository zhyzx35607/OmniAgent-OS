"""Append-only JSONL and SQLite event ledger."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Event:
    sequence: int
    run_id: str
    kind: str
    timestamp: float
    payload: dict[str, Any]


class EventLedger:
    def __init__(self, sqlite_path: str | Path, jsonl_path: str | Path | None = None):
        self.sqlite_path = Path(sqlite_path)
        self.jsonl_path = Path(jsonl_path) if jsonl_path else None
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        if self.jsonl_path:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, kind TEXT NOT NULL, "
                "timestamp REAL NOT NULL, payload TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.sqlite_path)

    def append(self, run_id: str, kind: str, timestamp: float, payload: dict[str, Any]) -> Event:
        with self._connect() as db:
            row = db.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM events").fetchone()
            event = Event(row[0], run_id, kind, timestamp, payload)
            encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
            db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?)",
                (event.sequence, run_id, kind, timestamp, encoded),
            )
        if self.jsonl_path:
            with self.jsonl_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(asdict(event), sort_keys=True) + "\n")
        return event

    def events(self, run_id: str | None = None) -> list[Event]:
        with self._connect() as db:
            if run_id is None:
                rows = db.execute(
                    "SELECT sequence, run_id, kind, timestamp, payload FROM events "
                    "ORDER BY sequence"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT sequence, run_id, kind, timestamp, payload FROM events "
                    "WHERE run_id=? ORDER BY sequence",
                    (run_id,),
                ).fetchall()
        return [
            Event(seq, run, kind, stamp, json.loads(payload))
            for seq, run, kind, stamp, payload in rows
        ]

    def diff(self, left: str, right: str) -> list[dict[str, Any]]:
        a, b = self.events(left), self.events(right)
        return [
            {
                "index": i,
                "left": asdict(a[i]) if i < len(a) else None,
                "right": asdict(b[i]) if i < len(b) else None,
            }
            for i in range(max(len(a), len(b)))
            if i >= len(a) or i >= len(b) or a[i] != b[i]
        ]
