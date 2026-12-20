"""Build and persist comparisons between completed folder-task runs."""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from ..artifact_store import ArtifactRef, ArtifactStoreError
from ..folder_tasks.manager import FolderTaskManager
from ..task_recipes import TaskRecipe
from ..trace import Event

IMAGE_TYPES = {
    ".gif": "image/gif",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
}
TEXT_TYPES = {
    "application/csv",
    "application/javascript",
    "application/json",
    "application/xml",
    "text/csv",
}
_UNSET = object()


class ComparisonStore:
    """Compare finished runs and keep their selection, notes, and preference on disk."""

    def __init__(self, data_dir: str | Path, manager: FolderTaskManager | None = None):
        self.root = Path(data_dir).expanduser().resolve()
        self.manager = manager
        self.comparisons = self.root / "comparisons"
        self.comparisons.mkdir(parents=True, exist_ok=True)

    def list_runs(self) -> list[dict[str, Any]]:
        runs = []
        for state_path in sorted((self.root / "runs").glob("*/state.json")):
            run_id = state_path.parent.name
            try:
                run = self._run(run_id)
            except (KeyError, OSError, ValueError):
                continue
            if run["status"] in {"completed", "failed"}:
                run["artifact_count"] = len(run["artifacts"])
                run["input_count"] = len(run["inputs"])
                run["artifacts"] = [
                    {
                        key: artifact[key]
                        for key in ("path", "media_type", "size", "kind", "missing")
                    }
                    for artifact in run["artifacts"]
                ]
                run["inputs"] = [
                    {key: item.get(key) for key in ("path", "media_type", "size")}
                    for item in run["inputs"]
                ]
                runs.append(run)
        for run_id in self._recipe_run_ids():
            try:
                run = self._run(run_id)
            except (KeyError, OSError, ValueError, RuntimeError):
                continue
            if run["status"] not in {"completed", "failed"}:
                continue
            run["artifact_count"] = len(run["artifacts"])
            run["input_count"] = len(run["inputs"])
            run["artifacts"] = [
                {key: artifact[key] for key in ("path", "media_type", "size", "kind", "missing")}
                for artifact in run["artifacts"]
            ]
            run["inputs"] = [
                {key: item.get(key) for key in ("path", "media_type", "size")}
                for item in run["inputs"]
            ]
            runs.append(run)
        return runs

    def list_comparisons(self) -> list[dict[str, Any]]:
        saved = []
        for path in sorted(self.comparisons.glob("*.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(value, dict) and isinstance(value.get("id"), str):
                saved.append(
                    {
                        "id": value["id"],
                        "left_run_id": value.get("left_run_id"),
                        "right_run_id": value.get("right_run_id"),
                        "notes": value.get("notes", ""),
                        "preferred_run_id": value.get("preferred_run_id"),
                    }
                )
        return saved

    def create(self, left_run_id: str, right_run_id: str) -> dict[str, Any]:
        if not isinstance(left_run_id, str) or not isinstance(right_run_id, str):
            raise ValueError("run IDs must be text")
        if left_run_id == right_run_id:
            raise ValueError("choose two different runs")
        left, right = self._run(left_run_id), self._run(right_run_id)
        if left["status"] not in {"completed", "failed"} or right["status"] not in {
            "completed", "failed"
        }:
            raise ValueError("both runs must be finished")
        identity = hashlib.sha256(f"{left_run_id}\0{right_run_id}".encode()).hexdigest()[:20]
        stored = self._read(identity) or {
            "id": identity,
            "left_run_id": left_run_id,
            "right_run_id": right_run_id,
            "notes": "",
            "preferred_run_id": None,
        }
        self._write(stored)
        return self._render(stored, left, right)

    def get(self, comparison_id: str) -> dict[str, Any]:
        stored = self._read(comparison_id)
        if stored is None:
            raise KeyError(comparison_id)
        return self._render(
            stored,
            self._run(stored["left_run_id"]),
            self._run(stored["right_run_id"]),
        )

    def update(
        self,
        comparison_id: str,
        *,
        notes: str | object = _UNSET,
        preferred_run_id: str | None | object = _UNSET,
    ) -> dict[str, Any]:
        stored = self._read(comparison_id)
        if stored is None:
            raise KeyError(comparison_id)
        if notes is not _UNSET:
            if not isinstance(notes, str):
                raise ValueError("notes must be text")
            stored["notes"] = notes
        if preferred_run_id is not _UNSET:
            if preferred_run_id is not None and preferred_run_id not in {
                stored["left_run_id"], stored["right_run_id"]
            }:
                raise ValueError("preferred run must belong to this comparison")
            stored["preferred_run_id"] = preferred_run_id
        self._write(stored)
        return self.get(comparison_id)

    def _run(self, run_id: str) -> dict[str, Any]:
        if not isinstance(run_id, str) or not run_id:
            raise KeyError(run_id)
        if run_id in {".", ".."} or "/" in run_id or "\\" in run_id:
            return self._recipe_run(run_id)
        run_dir = _saved_path(self.root / "runs", run_id)
        try:
            state = json.loads(_saved_path(run_dir, "state.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._recipe_run(run_id)
        if not isinstance(state, dict) or state.get("run_id") != run_id:
            raise ValueError("saved run is invalid")
        instruction_path = _saved_path(run_dir, "instruction.txt")
        instruction = (
            instruction_path.read_text(encoding="utf-8") if instruction_path.exists() else ""
        )
        inputs = self._inputs(state, run_dir)
        artifacts = self._artifacts(state, run_dir)
        documents = state.get("documents", [])
        summaries = []
        for document in documents:
            if document.get("status") != "succeeded":
                continue
            try:
                text = _document_result(run_dir, document)
            except (KeyError, OSError, ValueError):
                continue
            summaries.append(text)
        if state.get("file_task"):
            text_artifacts = [item for item in artifacts if item.get("text") is not None]
            if len(text_artifacts) > 1:
                text_artifacts = [item for item in text_artifacts if item["path"] != "result.md"]
            summaries.extend(item["text"] for item in text_artifacts)
        return {
            "run_id": run_id,
            "status": state.get("status", "unknown"),
            "instruction": instruction,
            "created_at": state.get("created_at"),
            "started_at": state.get("started_at"),
            "completed_at": state.get("completed_at"),
            "inputs": inputs,
            "summary": "\n\n".join(summaries),
            "metrics": state.get("metrics", {}),
            "artifacts": artifacts,
            "download_url": f"/api/runs/{quote(run_id, safe='')}/results.zip",
            "detail_url": f"/folder-tasks?run_id={quote(run_id, safe='')}",
        }

    def _recipe_run_ids(self) -> list[str]:
        run_ids = []
        for _, history in self._recipe_histories():
            for record in history:
                if record.get("status") in {"completed", "failed"}:
                    run_id = record.get("run_id")
                    if isinstance(run_id, str):
                        run_ids.append(run_id)
        return list(dict.fromkeys(run_ids))

    def _recipe_histories(self) -> list[tuple[TaskRecipe, list[dict[str, Any]]]]:
        recipes_dir = _saved_path(self.root, "task-recipes/recipes")
        history_dir = _saved_path(self.root, "task-recipes/history")
        histories = []
        for path in sorted(recipes_dir.glob("*.json")):
            definition = _saved_path(recipes_dir, path.name)
            recipe = TaskRecipe.from_dict(json.loads(definition.read_text(encoding="utf-8")))
            history_path = _saved_path(history_dir, f"{recipe.id}.jsonl")
            history = (
                [json.loads(line) for line in history_path.read_text(encoding="utf-8").splitlines()
                 if line]
                if history_path.exists() else []
            )
            histories.append((recipe, history))
        return histories

    def _recipe_events(self, run_id: str) -> list[Event]:
        path = _saved_path(self.root, "task-recipe-traces.sqlite")
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
            if database.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'"
            ).fetchone() is None:
                return []
            rows = database.execute(
                "SELECT sequence, run_id, kind, timestamp, payload FROM events "
                "WHERE run_id=? ORDER BY sequence", (run_id,),
            ).fetchall()
        return [Event(sequence, run, kind, stamp, json.loads(payload))
                for sequence, run, kind, stamp, payload in rows]

    def _recipe_run(self, run_id: str) -> dict[str, Any]:
        recipe = None
        record = None
        for candidate, history in self._recipe_histories():
            match = next(
                (item for item in history if item.get("run_id") == run_id),
                None,
            )
            if match is not None:
                recipe, record = candidate, match
                break
        if recipe is None or record is None:
            raise KeyError(run_id)

        events = self._recipe_events(run_id)
        submitted = next((event for event in events if event.kind == "run.submitted"), None)
        completed = next(
            (event for event in reversed(events) if event.kind == "run.completed"), None
        )
        failed = next((event for event in reversed(events) if event.kind == "run.failed"), None)
        output = next((event for event in reversed(events) if event.kind == "llm.completed"), None)
        instruction = submitted.payload.get("request") if submitted is not None else None
        instruction_source = "run.submitted.request"
        if not isinstance(instruction, str):
            instruction = output.payload.get("prompt") if output is not None else None
            instruction_source = "llm.completed.prompt"
        if not isinstance(instruction, str):
            instruction = (
                "未保存历史指令；以下是当前模板（可能已修改）：\n\n" + recipe.instruction_template
            )
            instruction_source = "current_recipe_template"
        status = "completed" if completed else "failed" if failed else record.get("status")
        if status not in {"completed", "failed"}:
            raise ValueError("recipe run has not finished")

        start_time = submitted.timestamp if submitted is not None else None
        end_event = completed or failed
        metrics: dict[str, Any] = {}
        if start_time is not None and end_event is not None:
            metrics["elapsed_seconds"] = max(0.0, end_event.timestamp - start_time)

        raw_inputs = record.get("inputs", {})
        inputs = []
        if isinstance(raw_inputs, dict):
            for name, value in raw_inputs.items():
                if not isinstance(name, str):
                    continue
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                inputs.append(
                    {
                        "path": name,
                        "media_type": "text/plain",
                        "size": len(text.encode("utf-8")),
                        "text": text,
                        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    }
                )

        output_text = output.payload.get("output", "") if output is not None else ""
        artifacts = []
        if completed is not None:
            references = completed.payload.get("artifacts", [])
            reference = next(
                (item.get("reference", item) for item in references if isinstance(item, dict)),
                None,
            ) if isinstance(references, list) else None
            if isinstance(reference, dict) and "digest" in reference:
                try:
                    content = _recipe_artifact_content(
                        reference,
                        self.root / "task-recipe-artifacts",
                        run_id,
                    )
                except (ArtifactStoreError, KeyError, OSError, ValueError, RuntimeError,
                        sqlite3.DatabaseError):
                    content = None
                side = self._artifact_side(
                    run_id,
                    f"results/{recipe.id}/output.txt",
                    None,
                    reference.get("media_type", "text/plain"),
                    content,
                    reference.get("size"),
                    document=False,
                )
                side["download_url"] = (
                    f"/api/task-recipes/{quote(recipe.id, safe='')}/runs/"
                    f"{quote(run_id, safe='')}/artifact"
                )
                artifacts.append(side)

        created_at = (
            _timestamp(start_time)
            if start_time is not None
            else record.get("created_at")
        )
        completed_at = _timestamp(end_event.timestamp) if end_event is not None else None
        return {
            "run_id": run_id,
            "status": status,
            "instruction": instruction,
            "instruction_source": instruction_source,
            "created_at": created_at,
            "started_at": created_at,
            "completed_at": completed_at,
            "inputs": inputs,
            "summary": output_text,
            "metrics": metrics,
            "artifacts": artifacts,
            "download_url": artifacts[0]["download_url"] if artifacts else None,
            "detail_url": f"/folder-tasks?run_id={quote(run_id, safe='')}",
            "workflow_id": recipe.id,
            "workflow_name": recipe.name,
        }

    def _inputs(self, state: dict[str, Any], run_dir: Path) -> list[dict[str, Any]]:
        if state.get("file_task"):
            records = []
            for item in state.get("inputs", []):
                path = _logical_path(item.get("path", "input"))
                content = _read_saved_file(run_dir / "inputs", path)
                record = {
                    "path": path,
                    "media_type": item.get("media_type", "application/octet-stream"),
                    "size": item.get("size", len(content) if content is not None else None),
                    "missing": content is None,
                }
                if content is not None:
                    record["content_hash"] = hashlib.sha256(content).hexdigest()
                text = _decode_text(path, record["media_type"], content)
                if text is not None:
                    record["text"] = text
                records.append(record)
            return records
        records = []
        for document in state.get("documents", []):
            path = _logical_path(document.get("path", "input.txt"))
            document_id = document.get("id", "")
            content = (
                _read_saved_file(run_dir / "sources", f"{document_id}.txt")
                if isinstance(document_id, str) and re.fullmatch(r"[a-f0-9]{16}", document_id)
                else None
            )
            record = {"path": path, "media_type": "text/plain"}
            if content is not None:
                record["size"] = len(content)
                record["text"] = content.decode("utf-8", errors="replace")
                record["content_hash"] = hashlib.sha256(content).hexdigest()
            else:
                record["missing"] = True
            records.append(record)
        return records

    def _artifacts(self, state: dict[str, Any], run_dir: Path) -> list[dict[str, Any]]:
        records = []
        for artifact in state.get("artifacts", []):
            if artifact.get("status") != "completed":
                continue
            artifact_id = artifact.get("id")
            media_type = artifact.get("media_type", "application/octet-stream")
            content = (
                _read_saved_file(run_dir / "artifacts", f"{artifact_id}.blob")
                if isinstance(artifact_id, str) and re.fullmatch(r"[a-f0-9]{16}", artifact_id)
                else None
            )
            records.append(
                self._artifact_side(
                    state["run_id"],
                    _logical_path(artifact.get("path", artifact.get("id", "artifact"))),
                    artifact.get("id"),
                    media_type,
                    content,
                    artifact.get("size"),
                    document=False,
                )
            )
        if state.get("file_task"):
            return records
        for document in state.get("documents", []):
            if document.get("status") != "succeeded":
                continue
            try:
                text = _document_result(run_dir, document)
                filename = PurePosixPath(document["path"]).name + ".result.md"
            except (KeyError, OSError, ValueError):
                records.append(
                    self._artifact_side(
                        state["run_id"],
                        _logical_path(f"results/{document.get('path', 'result')}.result.md"),
                        None,
                        "text/markdown",
                        None,
                        None,
                        document=True,
                    )
                )
                continue
            records.append(
                self._artifact_side(
                    state["run_id"],
                    _logical_path(f"results/{document.get('path', filename)}.result.md"),
                    None,
                    "text/markdown",
                    text.encode("utf-8"),
                    len(text.encode("utf-8")),
                    document=True,
                    document_id=document["id"],
                )
            )
        return records

    def _artifact_side(
        self,
        run_id: str,
        path: str,
        artifact_id: str | None,
        media_type: str,
        content: bytes | None,
        size: int | None,
        *,
        document: bool,
        document_id: str | None = None,
    ) -> dict[str, Any]:
        suffix = PurePosixPath(path).suffix.lower()
        normalized_type = media_type.split(";", 1)[0].lower()
        if suffix in IMAGE_TYPES or normalized_type in IMAGE_TYPES.values():
            kind = "image"
        elif _is_text(path, normalized_type, content):
            kind = "text"
        else:
            kind = "binary"
        side: dict[str, Any] = {
            "path": path,
            "media_type": media_type,
            "size": len(content) if content is not None else size,
            "kind": kind,
            "missing": content is None,
        }
        if content is not None:
            side["content_hash"] = hashlib.sha256(content).hexdigest()
        encoded_run = quote(run_id, safe="")
        if not document and artifact_id is not None:
            encoded_id = quote(artifact_id, safe="")
            base = f"/api/runs/{encoded_run}/artifacts/{encoded_id}"
            side["download_url"] = f"{base}/download"
            side["preview_url"] = f"{base}/preview"
        elif document and document_id is not None:
            side["download_url"] = (
                f"/api/runs/{encoded_run}/documents/{quote(document_id, safe='')}/result"
            )
        if content is not None and kind == "text":
            side["text"] = content.decode("utf-8-sig")
        elif content is not None and kind == "image":
            image_content = (
                _safe_svg(content)
                if normalized_type == "image/svg+xml" or suffix == ".svg"
                else content
            )
            if image_content is not None:
                side["data_url"] = (
                    f"data:{IMAGE_TYPES.get(suffix, normalized_type)};base64,"
                    f"{base64.b64encode(image_content).decode('ascii')}"
                )
        return side

    def _render(
        self, stored: dict[str, Any], left: dict[str, Any], right: dict[str, Any]
    ) -> dict[str, Any]:
        input_diffs = _input_diffs(left["inputs"], right["inputs"])
        left_by_path = {item["path"]: item for item in left["artifacts"]}
        right_by_path = {item["path"]: item for item in right["artifacts"]}
        artifacts = []
        for path in sorted(left_by_path.keys() | right_by_path.keys()):
            left_side, right_side = left_by_path.get(path), right_by_path.get(path)
            if (left_side and left_side["missing"]) or (right_side and right_side["missing"]):
                status = "missing"
            elif left_side is None:
                status = "added"
            elif right_side is None:
                status = "removed"
            elif _side_content(left_side) == _side_content(right_side):
                status = "unchanged"
            else:
                status = "changed"
            sides = [item for item in (left_side, right_side) if item is not None]
            kinds = {item["kind"] for item in sides}
            kind = next(iter(kinds)) if len(kinds) == 1 else "binary"
            diff = None
            if kind == "text" and status in {"added", "removed", "changed"}:
                left_text = left_side.get("text", "") if left_side else ""
                right_text = right_side.get("text", "") if right_side else ""
                diff = "".join(
                    difflib.unified_diff(
                        left_text.splitlines(keepends=True),
                        right_text.splitlines(keepends=True),
                        fromfile=f"left/{path}",
                        tofile=f"right/{path}",
                    )
                )
            artifacts.append(
                {"path": path, "status": status, "kind": kind, "left": left_side,
                 "right": right_side, "diff": diff}
            )
        summary_status = "unchanged" if left["summary"] == right["summary"] else "changed"
        return {
            "id": stored["id"],
            "left": left,
            "right": right,
            "input_diffs": input_diffs,
            "summary_status": summary_status,
            "summary_diff": (
                _text_diff(left["summary"], right["summary"], "left/output", "right/output")
                if summary_status == "changed"
                else None
            ),
            "artifacts": artifacts,
            "notes": stored.get("notes", ""),
            "preferred_run_id": stored.get("preferred_run_id"),
        }

    def _read(self, identity: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[a-f0-9]{20}", identity):
            raise KeyError(identity)
        path = self.comparisons / f"{identity}.json"
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(value, dict) or value.get("id") != identity:
            raise ValueError("saved comparison is invalid")
        return value

    def _write(self, value: dict[str, Any]) -> None:
        path = self.comparisons / f"{value['id']}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")
        temporary.replace(path)


def _logical_path(value: str) -> str:
    return PurePosixPath(value.replace("\\", "/")).as_posix()


def _timestamp(value: float) -> str:
    return datetime.fromtimestamp(value).astimezone().isoformat(timespec="seconds")


def _saved_path(directory: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ValueError("saved path must be relative")
    path = PurePosixPath(relative.replace("\\", "/"))
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ValueError("saved path must stay within its directory")
    target = directory.joinpath(*path.parts)
    if not target.resolve().is_relative_to(directory):
        raise ValueError("saved path must stay within its directory")
    return target


def _read_saved_file(directory: Path, relative: str) -> bytes | None:
    try:
        return _read_if_file(_saved_path(directory, relative))
    except (OSError, ValueError, RuntimeError):
        return None


def _document_result(run_dir: Path, document: dict[str, Any]) -> str:
    document_id = document.get("id")
    if (
        document.get("status") != "succeeded"
        or not isinstance(document_id, str)
        or not re.fullmatch(r"[a-f0-9]{16}", document_id)
    ):
        raise ValueError("document has no completed result")
    return _saved_path(run_dir / "results", document["result_file"]).read_text(encoding="utf-8")


def _recipe_artifact_registered(root: Path, reference: ArtifactRef) -> bool:
    index_path = _saved_path(root, "index.sqlite3")
    if index_path.is_file():
        with closing(sqlite3.connect(index_path.as_uri() + "?mode=ro", uri=True)) as database:
            if database.execute("SELECT 1 FROM artifacts LIMIT 1").fetchone() is not None:
                rows = database.execute(
                    "SELECT artifacts.size, artifact_references.media_type, "
                    "artifact_references.producer_run, artifact_references.run_scope, "
                    "artifact_references.provenance_json, artifact_references.step_id "
                    "FROM artifacts JOIN artifact_references USING (digest) "
                    "WHERE digest=? AND run_scope=?",
                    (reference.digest, reference.run_scope),
                ).fetchall()
                for size, media_type, producer, scope, provenance, step in rows:
                    registered = ArtifactRef(
                        digest=reference.digest,
                        size=size,
                        media_type=media_type,
                        producer_run=producer,
                        run_scope=scope,
                        provenance=json.loads(provenance),
                        task_id=step,
                    )
                    if registered.size != reference.size:
                        raise ValueError("artifact size conflicts with its registered size")
                return bool(rows)

    legacy_path = _saved_path(root, "index.json")
    if not legacy_path.is_file():
        return False
    legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    if (
        not isinstance(legacy, dict)
        or legacy.get("schema_version") != 1
        or not isinstance(legacy.get("artifacts"), dict)
    ):
        raise ValueError("legacy artifact metadata index has an unsupported format")
    registrations = {}
    for digest, record in legacy["artifacts"].items():
        if (
            not re.fullmatch(r"sha256:[a-f0-9]{64}", digest)
            or not isinstance(record, dict)
            or isinstance(record.get("size"), bool)
            or not isinstance(record.get("size"), int)
            or record["size"] < 0
        ):
            raise ValueError("legacy artifact metadata is malformed")
        scopes = record.get("run_scopes", [])
        if not isinstance(scopes, list) or any(
            not isinstance(scope, str) or not scope for scope in scopes
        ):
            raise ValueError("legacy artifact run scopes are malformed")
        registrations[digest] = {"size": record["size"], "run_scopes": set(scopes)}
    manifests = _saved_path(root, "manifests")
    for path in sorted(manifests.glob("*/*.json")):
        saved = _saved_path(manifests, path.relative_to(manifests).as_posix())
        manifest = ArtifactRef.from_dict(json.loads(saved.read_text(encoding="utf-8")))
        registered = registrations.setdefault(
            manifest.digest, {"size": manifest.size, "run_scopes": set()}
        )
        if registered["size"] != manifest.size:
            raise ValueError("legacy artifact manifest size conflicts with index")
        registered["run_scopes"].add(manifest.run_scope)
    registered = registrations.get(reference.digest)
    return (
        registered is not None
        and registered["size"] == reference.size
        and reference.run_scope in registered["run_scopes"]
    )


def _recipe_artifact_content(
    value: dict[str, Any], root: Path, run_id: str
) -> bytes:
    reference = ArtifactRef.from_dict(value)
    if reference.run_scope != run_id or not _recipe_artifact_registered(root, reference):
        raise ArtifactStoreError("artifact is not registered in its run scope")
    digest = reference.digest.removeprefix("sha256:")
    path = _saved_path(root, f"objects/{digest[:2]}/{digest[2:]}")
    checksum = hashlib.sha256()
    content = bytearray()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            content.extend(chunk)
            if len(content) > 1 << 30 or len(content) > reference.size:
                raise ArtifactStoreError("artifact size exceeds reference")
            checksum.update(chunk)
    if len(content) != reference.size or "sha256:" + checksum.hexdigest() != reference.digest:
        raise ArtifactStoreError("artifact bytes do not match reference")
    return bytes(content)


def _read_if_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _is_text(path: str, media_type: str, content: bytes | None) -> bool:
    recognized = (
        media_type.startswith("text/")
        or media_type in TEXT_TYPES
        or PurePosixPath(path).suffix.lower()
        in {".csv", ".json", ".md", ".markdown", ".rst", ".tsv", ".txt", ".xml", ".yaml", ".yml"}
    )
    if not recognized or content is None:
        return False
    try:
        return "\0" not in content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False


def _decode_text(path: str, media_type: str, content: bytes | None) -> str | None:
    if not _is_text(path, media_type, content):
        return None
    assert content is not None
    return content.decode("utf-8-sig")


def _safe_svg(content: bytes) -> bytes | None:
    try:
        raw = content.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    if re.search(r"<!DOCTYPE|<!ENTITY", raw, flags=re.IGNORECASE):
        return None
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    blocked = {"script", "foreignObject"}
    for parent in root.iter():
        for child in list(parent):
            if child.tag.rsplit("}", 1)[-1] in blocked:
                parent.remove(child)
        for attribute in list(parent.attrib):
            name = attribute.rsplit("}", 1)[-1].lower()
            value = parent.attrib[attribute].strip().lower()
            if name.startswith("on") or (
                name in {"href", "src"}
                and value
                and not value.startswith(
                    (
                        "#",
                        "data:image/png",
                        "data:image/jpeg",
                        "data:image/gif",
                        "data:image/webp",
                    )
                )
            ):
                del parent.attrib[attribute]
        if parent.tag.rsplit("}", 1)[-1] == "style" and parent.text:
            external_reference = re.search(r"url\(\s*['\"]?(?!#)", parent.text, re.I)
            if "@import" in parent.text.lower() or external_reference:
                parent.text = ""
        for attribute, value in list(parent.attrib.items()):
            if attribute.rsplit("}", 1)[-1].lower() == "style" and re.search(
                r"url\(\s*['\"]?(?!#)", value, re.I
            ):
                del parent.attrib[attribute]
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _side_content(side: dict[str, Any]) -> str | None:
    return side.get("text") if side["kind"] == "text" else side.get("content_hash")


def _text_diff(left: str, right: str, fromfile: str, tofile: str) -> str:
    return "".join(
        difflib.unified_diff(
            left.splitlines(keepends=True),
            right.splitlines(keepends=True),
            fromfile=fromfile,
            tofile=tofile,
        )
    )


def _input_diffs(
    left_inputs: list[dict[str, Any]], right_inputs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    left_by_path = {item["path"]: item for item in left_inputs}
    right_by_path = {item["path"]: item for item in right_inputs}
    diffs = []
    for path in sorted(left_by_path.keys() | right_by_path.keys()):
        left, right = left_by_path.get(path), right_by_path.get(path)
        if (left and left.get("missing")) or (right and right.get("missing")):
            status = "missing"
        elif left is None:
            status = "added"
        elif right is None:
            status = "removed"
        elif _input_content(left) == _input_content(right):
            status = "unchanged"
        else:
            status = "changed"
        sides = [item for item in (left, right) if item is not None]
        kind = "text" if any("text" in item for item in sides) else "binary"
        diff = None
        if kind == "text" and status in {"added", "removed", "changed"}:
            diff = _text_diff(
                left.get("text", "") if left else "",
                right.get("text", "") if right else "",
                f"left/{path}",
                f"right/{path}",
            )
        diffs.append(
            {
                "path": path,
                "status": status,
                "kind": kind,
                "left": left,
                "right": right,
                "diff": diff,
            }
        )
    return diffs


def _input_content(item: dict[str, Any]) -> str | None:
    if "text" in item:
        return item["text"]
    return item.get("content_hash")
