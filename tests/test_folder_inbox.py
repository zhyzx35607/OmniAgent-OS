import time
from threading import Event, Thread

import omniagent.folder_inbox as folder_inbox_module
from omniagent.folder_inbox import FolderInboxService
from omniagent.task_recipes import RecipeField, TaskRecipe, TaskRecipeStore
from omniagent.trace import EventLedger


def _wait_for(service, count, status="completed"):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        records = service.list()
        if sum(record["status"] == status for record in records) >= count:
            return records
        time.sleep(0.02)
    raise AssertionError(f"收件箱未在期限内完成 {count} 条记录：{service.list()}")


def test_folder_inbox_runs_files_once_and_supports_explicit_reprocessing(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    data_dir = tmp_path / "app"
    folder = tmp_path / "incoming"
    folder.mkdir()
    store = TaskRecipeStore(data_dir / "task-recipes")
    recipe = TaskRecipe.create(
        name="整理文件",
        instruction_template="请整理这份文件并保留关键事实：\n{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    store.save(recipe)
    sources = {
        "访谈.md": "访谈记录：用户需要保留来源和关键决定。",
        "同步.txt": "项目同步：周三交付，负责人需要确认验收清单。",
    }
    service = FolderInboxService(data_dir, interval=0.02, settle_seconds=0.02)
    service.configure(
        {
            "workflow_id": recipe.id,
            "directory": str(folder),
            "extensions": [".md", "txt"],
            "input_mapping": {"document": "content"},
        }
    )
    service.start()
    for name, content in sources.items():
        (folder / name).write_text(content, encoding="utf-8")

    completed = _wait_for(service, len(sources))
    records = [record for record in completed if record["status"] == "completed"]
    assert {record["file_name"] for record in records} == set(sources)
    assert all(record["run_id"] and record["result_url"] for record in records)
    for record in records:
        assert (folder / record["file_name"]).read_text(encoding="utf-8") == sources[
            record["file_name"]
        ]
        events = EventLedger(data_dir / "task-recipe-traces.sqlite").events(record["run_id"])
        assert any(event.kind == "run.completed" for event in events)
        assert any(event.kind == "llm.completed" for event in events)

    service.close()
    restarted = FolderInboxService(data_dir, interval=0.02, settle_seconds=0.02)
    restarted.resume()
    time.sleep(0.1)
    assert sum(record["status"] == "completed" for record in restarted.list()) == 2

    source_record = next(record for record in restarted.list() if record["file_name"] == "访谈.md")
    restarted.reprocess(source_record["id"])
    _wait_for(restarted, 3)
    assert len({record["run_id"] for record in restarted.list() if record["run_id"]}) == 3

    restarted.stop()
    (folder / "停止后.txt").write_text("停止后不应启动运行。", encoding="utf-8")
    time.sleep(0.1)
    assert not any(record["file_name"] == "停止后.txt" for record in restarted.list())
    restarted.close()


def test_stop_prevents_queued_files_from_starting_runs(tmp_path, monkeypatch):
    folder = tmp_path / "incoming"
    folder.mkdir()
    data_dir = tmp_path / "app"
    recipe = TaskRecipe.create(
        name="整理文件",
        instruction_template="整理文件：{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)
    service = FolderInboxService(data_dir, interval=0.01, settle_seconds=0)
    service.configure(
        {
            "workflow_id": recipe.id,
            "directory": str(folder),
            "extensions": ["txt"],
            "input_mapping": {"document": "content"},
        }
    )

    first_started = Event()
    release_first = Event()
    stop_finished = Event()
    submitted: list[str] = []
    stop_thread = None

    def submit_recipe(*args, run_id, **kwargs):
        submitted.append(run_id)
        if len(submitted) == 1:
            first_started.set()
            assert release_first.wait(5)
        return {"run_id": run_id, "status": "completed"}

    monkeypatch.setattr(folder_inbox_module, "submit_recipe", submit_recipe)
    try:
        service.start()
        (folder / "甲.txt").write_text("第一份", encoding="utf-8")
        (folder / "乙.txt").write_text("第二份", encoding="utf-8")
        assert first_started.wait(5)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            records = service.list()
            if len(records) == 2 and all(
                record["status"] == "processing" for record in records
            ):
                break
            time.sleep(0.01)
        assert len(service.list()) == 2
        assert all(record["status"] == "processing" for record in service.list())

        stop_thread = Thread(target=lambda: (service.stop(), stop_finished.set()))
        stop_thread.start()
        assert stop_finished.wait(1)
        assert not service.status()["enabled"]
    finally:
        release_first.set()
        if stop_thread is not None:
            stop_thread.join(timeout=2)
        service.close()

    assert len(submitted) == 1
    statuses = {record["status"] for record in service.list()}
    assert statuses == {"completed", "waiting"}


def test_start_can_explicitly_process_files_previously_marked_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    data_dir = tmp_path / "app"
    folder = tmp_path / "incoming"
    folder.mkdir()
    (folder / "已有.txt").write_text("开启前放入的文本", encoding="utf-8")
    recipe = TaskRecipe.create(
        name="整理文件",
        instruction_template="整理文件：{{document}}",
        fields=[RecipeField("document", "文件内容")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)
    service = FolderInboxService(data_dir, interval=0.02, settle_seconds=0.01)
    service.configure(
        {
            "workflow_id": recipe.id,
            "directory": str(folder),
            "extensions": ["txt"],
            "input_mapping": {"document": "content"},
        }
    )

    service.start(process_existing=False)
    record = service.list()[0]
    assert record["status"] == "ignored"
    service.stop()
    service.start(process_existing=True)

    records = _wait_for(service, 1)
    assert len(records) == 1
    assert records[0]["status"] == "completed"
    assert records[0]["run_id"]
    service.close()


def test_name_mapping_processes_non_utf8_files(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    data_dir = tmp_path / "app"
    folder = tmp_path / "incoming"
    folder.mkdir()
    (folder / "说明.bin").write_bytes(b"\xff\x00\xfe")
    recipe = TaskRecipe.create(
        name="整理文件名",
        instruction_template="请整理这个文件名：{{filename}}",
        fields=[RecipeField("filename", "文件名")],
    )
    TaskRecipeStore(data_dir / "task-recipes").save(recipe)
    service = FolderInboxService(data_dir, interval=0.02, settle_seconds=0.01)
    service.configure(
        {
            "workflow_id": recipe.id,
            "directory": str(folder),
            "extensions": ["bin"],
            "input_mapping": {"filename": "name"},
        }
    )

    service.start(process_existing=True)
    records = _wait_for(service, 1)
    assert records[0]["status"] == "completed"
    assert records[0]["file_name"] == "说明.bin"
    service.close()
