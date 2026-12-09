"""Watch one local folder and submit matching files through saved workflows."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..task_recipes import TaskRecipeStore, submit_recipe

_SOURCES = {"content", "name", "path"}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write_json(path: Path, value: Any) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


class FolderInboxService:
    """Poll a single directory and launch ordinary task-recipe runs for new files."""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        interval: float = 0.5,
        settle_seconds: float = 1.0,
    ) -> None:
        if interval <= 0 or settle_seconds < 0:
            raise ValueError("轮询间隔必须大于零，文件稳定时间不能小于零。")
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.inbox_dir = self.data_dir / "folder-inbox"
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self._config_path = self.inbox_dir / "config.json"
        self._records_path = self.inbox_dir / "records.json"
        self._recipes = TaskRecipeStore(self.data_dir / "task-recipes")
        self.interval = interval
        self.settle_seconds = settle_seconds
        self._lock = threading.RLock()
        self._submit_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._workers: set[threading.Thread] = set()
        self._active: set[str] = set()
        self._closing = False
        self._candidates: dict[str, tuple[tuple[int, int, int, int], float]] = {}
        self._config: dict[str, Any] | None = None
        self._enabled = False
        self._records: list[dict[str, Any]] = []
        self._load()

    def configure(self, config: dict[str, Any]) -> dict[str, Any]:
        """Validate and save the workflow, folder, extension and input mapping."""
        if not isinstance(config, dict):
            raise ValueError("收件箱设置必须是对象。")
        workflow_id = config.get("workflow_id")
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            raise ValueError("请选择已有工作流。")
        recipe = self._recipes.get(workflow_id)
        directory = config.get("directory")
        if not isinstance(directory, str) or not directory.strip():
            raise ValueError("请选择本地收件文件夹。")
        folder = Path(directory).expanduser().resolve()
        if not folder.is_dir():
            raise ValueError("收件文件夹不存在或不是目录。")
        extensions = config.get("extensions", [])
        if isinstance(extensions, str):
            extensions = extensions.split(",")
        if not isinstance(extensions, list) or any(
            not isinstance(item, str) or not item.strip() for item in extensions
        ):
            raise ValueError("文件扩展名必须是非空字符串列表。")
        normalized_extensions = sorted(
            {
                item.strip().lower()
                if item.strip().startswith(".")
                else "." + item.strip().lower()
                for item in extensions
            }
        )
        mapping = config.get("input_mapping", {})
        if not isinstance(mapping, dict):
            raise ValueError("工作流输入映射必须是对象。")
        fields = {field.name: field for field in recipe.fields}
        normalized_mapping: dict[str, str] = {}
        for field_name, source in mapping.items():
            if field_name not in fields:
                raise ValueError(f"工作流没有名为“{field_name}”的输入字段。")
            if source not in _SOURCES:
                raise ValueError("输入来源只能选择文件内容、文件名或文件路径。")
            normalized_mapping[field_name] = source
        for field in recipe.fields:
            if (
                field.required
                and not field.default.strip()
                and field.name not in normalized_mapping
            ):
                raise ValueError(f"请为必填字段“{field.label}”指定文件输入来源。")
        normalized = {
            "workflow_id": recipe.id,
            "directory": str(folder),
            "extensions": normalized_extensions,
            "input_mapping": normalized_mapping,
        }
        with self._lock:
            self._config = normalized
            self._candidates.clear()
            self._save()
        return normalized.copy()

    def get_config(self) -> dict[str, Any] | None:
        with self._lock:
            return self._config.copy() if self._config is not None else None

    def workflows(self) -> list[dict[str, Any]]:
        return [recipe.to_dict() for recipe in self._recipes.list()]

    def start(self, process_existing: bool = False) -> dict[str, Any]:
        if not isinstance(process_existing, bool):
            raise ValueError("处理已有文件选项必须是布尔值。")
        with self._lock:
            if self._config is None:
                raise ValueError("请先完成收件箱设置。")
            self._closing = False
            self._enabled = True
            self._save()
            self._seed_existing(process_existing)
            self._start_thread()
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._enabled = False
            self._save()
            self._stop_event.set()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=max(2.0, self.interval * 4))
        return self.status()

    def close(self) -> dict[str, Any]:
        with self._lock:
            self._closing = True
            self._stop_event.set()
            thread = self._thread
        with self._submit_lock:
            pass
        if thread is not None:
            thread.join()
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join()
        with self._lock:
            self._save()
        return self.status()

    def resume(self) -> dict[str, Any]:
        """Resume a previously enabled inbox without reprocessing recorded files."""
        with self._lock:
            if self._enabled and self._config is not None:
                self._closing = False
                for record in self._records:
                    if record["status"] == "processing":
                        record.update(
                            status="failed",
                            error="应用重启时运行状态未知，请检查运行记录后手动重试。",
                        )
                self._save()
                self._start_thread()
        return self.status()

    def process_existing(self) -> list[dict[str, Any]]:
        """Explicitly queue files that were present before monitoring began."""
        with self._lock:
            if self._config is None:
                raise ValueError("请先完成收件箱设置。")
            if not self._enabled:
                raise ValueError("请先开启收件箱，再处理已有文件。")
            queued_ids = self._queue_existing()
            self._start_thread()
            self._save()
            return [
                self._copy_record(item)
                for item in self._records
                if item["id"] in queued_ids
            ]

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._copy_record(record) for record in reversed(self._records)]

    def status(self) -> dict[str, Any]:
        with self._lock:
            counts: dict[str, int] = {}
            for record in self._records:
                counts[record["status"]] = counts.get(record["status"], 0) + 1
            return {
                "enabled": self._enabled,
                "config": self._config.copy() if self._config is not None else None,
                "records": [self._copy_record(record) for record in reversed(self._records)],
                "counts": counts,
            }

    def retry(self, record_id: str) -> dict[str, Any]:
        with self._lock:
            record = self._find_record(record_id)
            if record["status"] != "failed":
                raise ValueError("只有启动失败的文件可以重试。")
            self._ensure_enabled()
            record["_config"] = self._config.copy()
            record.update(status="waiting", error=None, run_url=None, result_url=None)
            self._prepare_candidate(record)
            self._save()
            self._start_thread()
            return self._copy_record(record)

    def reprocess(self, record_id: str) -> dict[str, Any]:
        with self._lock:
            source = self._find_record(record_id)
            if source["status"] not in {"completed", "ignored"}:
                raise ValueError("只有已处理或开启前已存在的文件可以再次处理。")
            self._ensure_enabled()
            record = {
                "id": uuid.uuid4().hex,
                "path": source["path"],
                "file_name": source["file_name"],
                "discovered_at": _now(),
                "status": "waiting",
                "run_id": None,
                "run_url": None,
                "result_url": None,
                "error": None,
                "source_record_id": source["id"],
                "_config": self._config.copy(),
            }
            self._records.append(record)
            self._prepare_candidate(record)
            self._save()
            self._start_thread()
            return self._copy_record(record)

    def _load(self) -> None:
        if self._config_path.exists():
            saved = json.loads(self._config_path.read_text(encoding="utf-8"))
            self._config = saved.get("config")
            self._enabled = bool(saved.get("enabled", False))
        if self._records_path.exists():
            saved_records = json.loads(self._records_path.read_text(encoding="utf-8"))
            if not isinstance(saved_records, list):
                raise ValueError("收件箱记录文件格式无效。")
            self._records = saved_records
            # Records written before file signatures were tracked must be treated as
            # representing the current on-disk version. This preserves restart
            # de-duplication when upgrading an existing inbox.
            for record in self._records:
                if "_file_signature" in record:
                    continue
                try:
                    record["_file_signature"] = list(self._signature(Path(record["path"])))
                except (KeyError, OSError):
                    record["_file_signature"] = None

    def _save(self) -> None:
        _write_json(
            self._config_path,
            {"config": self._config, "enabled": self._enabled, "version": 1},
        )
        _write_json(self._records_path, self._records)

    def _seed_existing(self, process_existing: bool) -> None:
        paths = self._matching_paths()
        for path in paths:
            value = str(path)
            previous = next(
                (record for record in reversed(self._records) if record["path"] == value),
                None,
            )
            if previous is not None:
                if process_existing and previous["status"] == "ignored":
                    previous.update(
                        status="waiting",
                        error=None,
                        _config=self._config.copy() if self._config is not None else None,
                    )
                    self._prepare_candidate(previous)
                continue
            record = self._new_record(path)
            if process_existing:
                self._records.append(record)
                self._prepare_candidate(record)
            else:
                record.update(status="ignored", error="开启收件箱前已存在，未自动处理。")
                self._records.append(record)
        self._save()

    def _queue_existing(self) -> set[str]:
        queued_ids: set[str] = set()
        for path in self._matching_paths():
            value = str(path)
            matching = [record for record in self._records if record["path"] == value]
            if not matching:
                record = self._new_record(path)
                self._records.append(record)
                self._prepare_candidate(record)
                queued_ids.add(record["id"])
                continue
            for record in matching:
                if record["status"] == "ignored":
                    record.update(
                        status="waiting",
                        error=None,
                        _config=self._config.copy() if self._config is not None else None,
                    )
                    self._prepare_candidate(record)
                    queued_ids.add(record["id"])
        return queued_ids

    def _new_record(self, path: Path) -> dict[str, Any]:
        return {
            "id": uuid.uuid4().hex,
            "path": str(path),
            "file_name": path.name,
            "discovered_at": _now(),
            "status": "waiting",
            "run_id": None,
            "run_url": None,
            "result_url": None,
            "error": None,
            "_config": self._config.copy() if self._config is not None else None,
            "_file_signature": list(self._signature(path)),
        }

    def _matching_paths(self) -> list[Path]:
        assert self._config is not None
        folder = Path(self._config["directory"])
        if not folder.is_dir():
            return []
        extensions = set(self._config["extensions"])
        return sorted(
            (
                path.resolve()
                for path in folder.iterdir()
                if path.is_file() and (not extensions or path.suffix.lower() in extensions)
            ),
            key=lambda path: (path.name.casefold(), str(path)),
        )

    def _start_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._closing = False
        self._thread = threading.Thread(
            target=self._run, name="omniagent-folder-inbox", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                if self._closing or not self._enabled or self._config is None:
                    break
                self._discover_new_files()
                ready = self._ready_records()
            for record in ready:
                with self._lock:
                    if self._closing or not self._enabled or record["id"] in self._active:
                        continue
                    self._active.add(record["id"])
                    worker = threading.Thread(
                        target=self._execute,
                        args=(record["id"],),
                        name=f"folder-inbox-{record['id'][:8]}",
                        daemon=True,
                    )
                    self._workers.add(worker)
                    worker.start()
            self._stop_event.wait(self.interval)

    def _discover_new_files(self) -> None:
        latest_by_path: dict[str, dict[str, Any]] = {}
        for record in self._records:
            latest_by_path[record["path"]] = record
        changed = False
        for path in self._matching_paths():
            value = str(path)
            current_signature = list(self._signature(path))
            previous = latest_by_path.get(value)
            if previous is not None:
                if previous["status"] in {"waiting", "processing"}:
                    continue
                if previous.get("_file_signature") == current_signature:
                    continue
            record = self._new_record(path)
            self._records.append(record)
            latest_by_path[value] = record
            self._prepare_candidate(record)
            changed = True
        if changed:
            self._save()

    def _ready_records(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        ready: list[dict[str, Any]] = []
        for record in self._records:
            if record["status"] != "waiting" or record["id"] in self._active:
                continue
            try:
                signature = self._signature(Path(record["path"]))
            except OSError:
                continue
            candidate = self._candidates.get(record["id"])
            if candidate is None or candidate[0] != signature:
                self._candidates[record["id"]] = (signature, now)
                continue
            if now - candidate[1] >= self.settle_seconds:
                ready.append(self._copy_record(record))
        return ready

    def _prepare_candidate(self, record: dict[str, Any]) -> None:
        try:
            signature = self._signature(Path(record["path"]))
        except OSError:
            self._candidates.pop(record["id"], None)
            return
        self._candidates[record["id"]] = (signature, time.monotonic())

    @staticmethod
    def _signature(path: Path) -> tuple[int, int, int, int]:
        stat = path.stat()
        if not path.is_file():
            raise OSError("文件已不存在。")
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def _execute(self, record_id: str) -> None:
        try:
            with self._lock:
                record = self._find_record(record_id)
                if self._closing or not self._enabled or record["status"] != "waiting":
                    return
                config = record.get("_config") or self._config
                config = config.copy() if config is not None else None
                if config is None:
                    return
                record.update(status="processing", error=None)
                self._save()

            recipe = self._recipes.get(config["workflow_id"])
            path = Path(record["path"])
            before = self._signature(path)
            content = None
            if "content" in config["input_mapping"].values():
                content = path.read_text(encoding="utf-8")
            after = self._signature(path)
            with self._lock:
                record = self._find_record(record_id)
                record["_file_signature"] = list(after)
                self._save()
            if before != after:
                raise RuntimeError("文件内容仍在变化，请稍后重试。")
            values: dict[str, str] = {}
            for field in recipe.fields:
                source = config["input_mapping"].get(field.name)
                if source == "content":
                    assert content is not None
                    values[field.name] = content
                elif source == "name":
                    values[field.name] = path.name
                elif source == "path":
                    values[field.name] = str(path)
            with self._submit_lock:
                with self._lock:
                    record = self._find_record(record_id)
                    if (
                        self._closing
                        or not self._enabled
                        or record["status"] != "processing"
                    ):
                        record.update(status="waiting", error=None)
                        self._save()
                        return
                    run_id = uuid.uuid4().hex
                    record["run_id"] = run_id
                    self._save()
                result = submit_recipe(
                    recipe,
                    values,
                    trace_path=self.data_dir / "task-recipe-traces.sqlite",
                    scheduler_path=self.data_dir / "task-recipe-scheduler.sqlite",
                    artifacts_path=self.data_dir / "task-recipe-artifacts",
                    approved=True,
                    run_id=run_id,
                )
            self._recipes.record_run(recipe.id, result)
            if result.get("status") != "completed":
                raise RuntimeError(f"工作流运行状态为 {result.get('status', '未知')}。")
            with self._lock:
                record = self._find_record(record_id)
                record.update(
                    status="completed",
                    run_id=run_id,
                    run_url=f"/folder-tasks?run_id={run_id}",
                    result_url=f"/api/task-recipes/{recipe.id}/runs/{run_id}/artifact",
                    error=None,
                )
                self._save()
        except Exception as error:
            with self._lock:
                try:
                    record = self._find_record(record_id)
                except KeyError:
                    return
                record.update(
                    status="failed",
                    run_url=f"/folder-tasks?run_id={record['run_id']}"
                    if record.get("run_id")
                    else None,
                    error=f"{type(error).__name__}: {error}",
                )
                self._save()
        finally:
            with self._lock:
                self._active.discard(record_id)
                self._candidates.pop(record_id, None)
                self._workers.discard(threading.current_thread())

    def _find_record(self, record_id: str) -> dict[str, Any]:
        record = next((item for item in self._records if item["id"] == record_id), None)
        if record is None:
            raise KeyError(record_id)
        return record

    def _ensure_enabled(self) -> None:
        if not self._enabled:
            raise ValueError("请先开启收件箱，再提交文件。")
        if self._config is None:
            raise ValueError("请先完成收件箱设置。")

    @staticmethod
    def _copy_record(record: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in record.items() if not key.startswith("_")}


__all__ = ["FolderInboxService"]
