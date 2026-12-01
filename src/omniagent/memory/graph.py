"""SQLite-backed entity and relation store with bounded in-memory traversal."""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Entity:
    id: str
    label: str
    properties: dict[str, Any]


@dataclass(frozen=True)
class Relation:
    source: str
    target: str
    predicate: str
    properties: dict[str, Any]


@dataclass(frozen=True)
class Assertion:
    id: int
    subject: str
    predicate: str
    object: str
    observed_at: str
    valid_from: str | None
    valid_to: str | None
    source: str | None
    version: int
    supersedes: int | None
    properties: dict[str, Any]


class KnowledgeGraph:
    """A small durable graph whose adjacency index is held in memory."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.connection = sqlite3.connect(str(path))
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript(
            """CREATE TABLE IF NOT EXISTS entities (
                   id TEXT PRIMARY KEY, label TEXT NOT NULL, properties TEXT NOT NULL);
               CREATE TABLE IF NOT EXISTS relations (
                   source TEXT NOT NULL, target TEXT NOT NULL, predicate TEXT NOT NULL,
                   properties TEXT NOT NULL, PRIMARY KEY(source, target, predicate),
                   FOREIGN KEY(source) REFERENCES entities(id),
                   FOREIGN KEY(target) REFERENCES entities(id));
               CREATE INDEX IF NOT EXISTS relation_source ON relations(source);
               CREATE INDEX IF NOT EXISTS relation_target ON relations(target);
               CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
               INSERT INTO schema_version(version) SELECT 0 WHERE NOT EXISTS
                   (SELECT 1 FROM schema_version);
               CREATE TABLE IF NOT EXISTS assertions (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   subject TEXT NOT NULL, predicate TEXT NOT NULL, object TEXT NOT NULL,
                   observed_at TEXT NOT NULL, valid_from TEXT, valid_to TEXT,
                   source TEXT, version INTEGER NOT NULL, supersedes INTEGER,
                   properties TEXT NOT NULL DEFAULT '{}',
                   FOREIGN KEY(subject) REFERENCES entities(id),
                   FOREIGN KEY(object) REFERENCES entities(id),
                   FOREIGN KEY(supersedes) REFERENCES assertions(id),
                   CHECK(valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from));
               CREATE INDEX IF NOT EXISTS assertion_subject ON assertions(subject, predicate);
               CREATE INDEX IF NOT EXISTS assertion_valid ON assertions(valid_from, valid_to);
               CREATE INDEX IF NOT EXISTS assertion_observed ON assertions(observed_at);
               UPDATE schema_version SET version=1;"""
        )
        self._adjacency: dict[str, list[Relation]] = {}
        self._reload()

    def _reload(self) -> None:
        self._adjacency.clear()
        for row in self.connection.execute("SELECT * FROM relations ORDER BY source, target"):
            rel = Relation(
                row["source"], row["target"], row["predicate"], json.loads(row["properties"])
            )
            self._adjacency.setdefault(rel.source, []).append(rel)
            self._adjacency.setdefault(rel.target, []).append(rel)

    def add_entity(self, entity_id: str, label: str, **properties: Any) -> Entity:
        if not entity_id or not label:
            raise ValueError("entity id and label must be non-empty")
        payload = json.dumps(properties, sort_keys=True)
        self.connection.execute(
            "INSERT INTO entities VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "label=excluded.label, properties=excluded.properties",
            (entity_id, label, payload),
        )
        self.connection.commit()
        return Entity(entity_id, label, properties)

    def add_relation(
        self, source: str, target: str, predicate: str, **properties: Any
    ) -> Relation:
        if not predicate:
            raise ValueError("predicate must be non-empty")
        try:
            self.connection.execute(
                "INSERT INTO relations VALUES (?, ?, ?, ?) ON CONFLICT(source, target, predicate) "
                "DO UPDATE SET properties=excluded.properties",
                (source, target, predicate, json.dumps(properties, sort_keys=True)),
            )
            self.connection.commit()
        except sqlite3.IntegrityError as error:
            raise ValueError("both relation endpoints must exist") from error
        self._reload()
        return Relation(source, target, predicate, properties)

    def get_entity(self, entity_id: str) -> Entity | None:
        row = self.connection.execute("SELECT * FROM entities WHERE id=?", (entity_id,)).fetchone()
        return Entity(row["id"], row["label"], json.loads(row["properties"])) if row else None

    def neighbors(self, entity_id: str) -> list[tuple[Entity, Relation]]:
        found = []
        for relation in self._adjacency.get(entity_id, []):
            other = relation.target if relation.source == entity_id else relation.source
            entity = self.get_entity(other)
            if entity:
                found.append((entity, relation))
        return found

    def traverse(self, start: str, max_hops: int = 2) -> list[tuple[Entity, list[Relation]]]:
        """Return reachable entities in breadth-first order with their shortest paths."""
        if max_hops < 0:
            raise ValueError("max_hops must be non-negative")
        if self.get_entity(start) is None:
            return []
        queue = deque([(start, [])])
        visited = {start}
        results = []
        while queue:
            current, path = queue.popleft()
            if len(path) >= max_hops:
                continue
            for entity, relation in self.neighbors(current):
                if entity.id in visited:
                    continue
                visited.add(entity.id)
                next_path = [*path, relation]
                results.append((entity, next_path))
                queue.append((entity.id, next_path))
        return results

    @staticmethod
    def _time(value: str | datetime | None, *, default_now: bool = False) -> str | None:
        if value is None:
            return datetime.now(UTC).isoformat() if default_now else None
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            return value.astimezone(UTC).isoformat()
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("timestamps must be ISO-8601") from error
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()

    def assert_fact(
        self, subject: str, predicate: str, object: str, *,
        observed_at: str | datetime | None = None,
        valid_from: str | datetime | None = None,
        valid_to: str | datetime | None = None,
        source: str | None = None, properties: dict[str, Any] | None = None,
        supersedes: int | None = None,
    ) -> Assertion:
        """Append an immutable fact version, retaining its observation and source provenance."""
        if not predicate:
            raise ValueError("predicate must be non-empty")
        observed = self._time(observed_at, default_now=True)
        start, end = self._time(valid_from), self._time(valid_to)
        if start and end and end < start:
            raise ValueError("valid_to must not precede valid_from")
        if self.get_entity(subject) is None or self.get_entity(object) is None:
            raise ValueError("both assertion endpoints must exist")
        if supersedes is not None:
            old = self.connection.execute(
                "SELECT * FROM assertions WHERE id=?", (supersedes,)
            ).fetchone()
            if old is None or (old["subject"], old["predicate"]) != (subject, predicate):
                raise ValueError(
                    "superseded assertion must exist with the same subject and predicate"
                )
        row = self.connection.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM assertions WHERE subject=? AND predicate=?",
            (subject, predicate),
        ).fetchone()
        version = row[0]
        cursor = self.connection.execute(
            "INSERT INTO assertions(subject,predicate,object,observed_at,valid_from,valid_to,"
            "source,version,supersedes,properties) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (subject, predicate, object, observed, start, end, source, version, supersedes,
             json.dumps(properties or {}, sort_keys=True)),
        )
        self.connection.commit()
        return Assertion(cursor.lastrowid, subject, predicate, object, observed, start, end, source,
                         version, supersedes, properties or {})

    @staticmethod
    def _assertion(row: sqlite3.Row) -> Assertion:
        return Assertion(row["id"], row["subject"], row["predicate"], row["object"],
                         row["observed_at"], row["valid_from"], row["valid_to"], row["source"],
                         row["version"], row["supersedes"], json.loads(row["properties"]))

    def assertion_history(self, subject: str, predicate: str | None = None) -> list[Assertion]:
        sql = "SELECT * FROM assertions WHERE subject=?"
        params: tuple[Any, ...] = (subject,)
        if predicate is not None:
            sql += " AND predicate=?"
            params += (predicate,)
        rows = self.connection.execute(sql + " ORDER BY version,id", params)
        return [self._assertion(row) for row in rows]

    def query_assertions(
        self, *, subject: str | None = None, predicate: str | None = None,
        as_of: str | datetime | None = None, observed_as_of: str | datetime | None = None,
        interval: tuple[str | datetime, str | datetime] | None = None,
        include_superseded: bool = False,
    ) -> list[Assertion]:
        """Filter by valid time and evidence observation time; intervals are closed boundaries."""
        clauses, params = [], []
        if subject is not None:
            clauses.append("subject=?")
            params.append(subject)
        if predicate is not None:
            clauses.append("predicate=?")
            params.append(predicate)
        when, observed = self._time(as_of), self._time(observed_as_of)
        if when:
            clauses.extend(
                ["(valid_from IS NULL OR valid_from<=?)", "(valid_to IS NULL OR valid_to>=?)"]
            )
            params.extend([when, when])
        if observed:
            clauses.append("observed_at<=?")
            params.append(observed)
        if interval:
            start, end = self._time(interval[0]), self._time(interval[1])
            if end < start:
                raise ValueError("interval end must not precede start")
            clauses.extend(
                ["(valid_to IS NULL OR valid_to>=?)", "(valid_from IS NULL OR valid_from<=?)"]
            )
            params.extend([start, end])
        sql = "SELECT * FROM assertions" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        result_rows = self.connection.execute(sql + " ORDER BY observed_at,id", params)
        rows = [self._assertion(row) for row in result_rows]
        if not include_superseded:
            replaced = {item.supersedes for item in rows if item.supersedes is not None}
            rows = [item for item in rows if item.id not in replaced]
        return rows

    def traverse_temporal(
        self, start: str, *, max_hops: int = 2, as_of: str | datetime | None = None,
        observed_as_of: str | datetime | None = None,
    ) -> list[tuple[Entity, list[Assertion]]]:
        """BFS over assertions valid at the requested time, following directed edges."""
        if max_hops < 0:
            raise ValueError("max_hops must be non-negative")
        if self.get_entity(start) is None:
            return []
        outgoing: dict[str, list[Assertion]] = {}
        for assertion in self.query_assertions(as_of=as_of, observed_as_of=observed_as_of):
            outgoing.setdefault(assertion.subject, []).append(assertion)
        queue = deque([(start, [])])
        visited = {start}
        results = []
        while queue:
            current, path = queue.popleft()
            if len(path) >= max_hops:
                continue
            for assertion in outgoing.get(current, []):
                if assertion.object in visited:
                    continue
                visited.add(assertion.object)
                next_path = [*path, assertion]
                entity = self.get_entity(assertion.object)
                if entity:
                    results.append((entity, next_path))
                    queue.append((entity.id, next_path))
        return results

    def close(self) -> None:
        self.connection.close()
