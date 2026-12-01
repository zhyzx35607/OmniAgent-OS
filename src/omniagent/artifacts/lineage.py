"""Versioned artifact provenance graph stored independently from artifact payloads."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

FORMAT_VERSION = 1


@dataclass(frozen=True)
class LineageRecord:
    artifact_key: str
    source_artifacts: tuple[str, ...]
    run_id: str
    derivation: dict[str, Any]
    format_version: int = FORMAT_VERSION

    def validate(self) -> None:
        if self.format_version != FORMAT_VERSION:
            raise ValueError(f"unsupported lineage format version {self.format_version}")
        if not self.artifact_key or not self.run_id:
            raise ValueError("artifact_key and run_id must be non-empty")
        if len(set(self.source_artifacts)) != len(self.source_artifacts):
            raise ValueError("duplicate source artifact")
        if self.artifact_key in self.source_artifacts:
            raise ValueError("artifact cannot derive from itself")
        json.dumps(self.derivation, sort_keys=True, allow_nan=False)

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        value = asdict(self)
        value["source_artifacts"] = list(self.source_artifacts)
        return value


class LineageIndex:
    """SQLite lineage index; writes replace a key's current provenance atomically."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS lineage (artifact_key TEXT PRIMARY KEY, "
                       "run_id TEXT NOT NULL, derivation TEXT NOT NULL, version INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS lineage_edges (parent TEXT NOT NULL, "
                       "child TEXT NOT NULL, PRIMARY KEY(parent, child))")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def record(self, item: LineageRecord) -> None:
        item.validate()
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO lineage VALUES (?, ?, ?, ?)",
                       (item.artifact_key, item.run_id,
                        json.dumps(item.derivation, sort_keys=True, allow_nan=False),
                        item.format_version))
            db.execute("DELETE FROM lineage_edges WHERE child=?", (item.artifact_key,))
            db.executemany("INSERT INTO lineage_edges VALUES (?, ?)",
                           [(parent, item.artifact_key) for parent in item.source_artifacts])

    def get(self, key: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT run_id, derivation, version FROM lineage WHERE artifact_key=?",
                             (key,)).fetchone()
            if row is None:
                return None
            parents = [r[0] for r in db.execute(
                "SELECT parent FROM lineage_edges WHERE child=? ORDER BY parent", (key,))]
        return LineageRecord(key, tuple(parents), row[0], json.loads(row[1]), row[2]).to_dict()

    def traverse(self, key: str, *, direction: str = "ancestors",
                 max_depth: int = 32) -> dict[str, Any]:
        if direction not in {"ancestors", "descendants"}:
            raise ValueError("direction must be ancestors or descendants")
        if max_depth < 0:
            raise ValueError("max_depth must be non-negative")
        column = "parent" if direction == "ancestors" else "child"
        lookup = "child" if direction == "ancestors" else "parent"
        seen = {key}
        frontier = [(key, 0, [key])]
        paths: dict[str, list[str]] = {}
        missing: set[str] = set()
        bounded = False
        with self._connect() as db:
            while frontier:
                node, depth, path = frontier.pop(0)
                neighbors = [row[0] for row in db.execute(
                    f"SELECT {column} FROM lineage_edges WHERE {lookup}=? ORDER BY {column}",
                    (node,))]
                if depth == max_depth and neighbors:
                    bounded = True
                    continue
                for neighbor in neighbors:
                    exists = db.execute("SELECT 1 FROM lineage WHERE artifact_key=?",
                                        (neighbor,)).fetchone()
                    if direction == "ancestors" and exists is None:
                        missing.add(neighbor)
                    if neighbor in seen:
                        continue
                    seen.add(neighbor)
                    paths[neighbor] = path + [neighbor]
                    frontier.append((neighbor, depth + 1, path + [neighbor]))
        return {"start": key, "direction": direction, "artifacts": sorted(paths),
                "paths": {name: paths[name] for name in sorted(paths)},
                "missing_parents": sorted(missing), "truncated": bounded}

    def plan_invalidation(self, changed: list[str], *, max_depth: int = 32) -> dict[str, Any]:
        paths: dict[str, list[str]] = {}
        for key in sorted(set(changed)):
            result = self.traverse(key, direction="descendants", max_depth=max_depth)
            for artifact, path in result["paths"].items():
                paths.setdefault(artifact, path)
        return {"changed": sorted(set(changed)), "affected": sorted(paths),
                "paths": {key: paths[key] for key in sorted(paths)}, "deletes_data": False}
