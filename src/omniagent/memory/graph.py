"""SQLite-backed entity and relation store with bounded in-memory traversal."""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from dataclasses import dataclass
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


class KnowledgeGraph:
    """A small durable graph whose adjacency index is held in memory."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.connection = sqlite3.connect(str(path))
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(
            """CREATE TABLE IF NOT EXISTS entities (
                   id TEXT PRIMARY KEY, label TEXT NOT NULL, properties TEXT NOT NULL);
               CREATE TABLE IF NOT EXISTS relations (
                   source TEXT NOT NULL, target TEXT NOT NULL, predicate TEXT NOT NULL,
                   properties TEXT NOT NULL, PRIMARY KEY(source, target, predicate),
                   FOREIGN KEY(source) REFERENCES entities(id),
                   FOREIGN KEY(target) REFERENCES entities(id));
               CREATE INDEX IF NOT EXISTS relation_source ON relations(source);
               CREATE INDEX IF NOT EXISTS relation_target ON relations(target);"""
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

    def close(self) -> None:
        self.connection.close()
