from __future__ import annotations

import base64
import io
import json
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import pytest

from omniagent.delivery_bundles import (
    create_delivery_bundle,
    create_task_artifact_bundle,
    list_delivery_artifacts,
)
from omniagent.file_tasks.local_csv import GeneratedFile
from omniagent.folder_tasks.cli import main as folder_tasks_main
from omniagent.folder_tasks.manager import FolderTaskManager


class BundleIndexParser(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.tags = []
        self.links = []
        self.text = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        self.tags.append((tag, attributes))
        if tag == "a" and attributes.get("href") is not None:
            self.links.append(attributes["href"])

    def handle_data(self, data):
        self.text.append(data)


@pytest.fixture
def artifact_run(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "1" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "execution": "local",
        "instruction": "整理项目资料并保留已有处理结果。",
        "summary": "项目资料已整理。",
        "documents": [],
        "artifacts": [],
        "declared_artifacts": [],
    }
    return manager, run_id


@pytest.fixture
def csv_run(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run = manager.start_run(
        "合并 CSV 并生成摘要、图表和表格。",
        attachments=[
            {
                "path": path,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(content).decode("ascii"),
            }
            for path, content in [
                ("north.csv", b"region,amount\nnorth,10\n"),
                ("south.csv", b"region,amount\nsouth,20\n"),
            ]
        ],
        execution="local",
        declared_artifacts=[{
            "path": "not-created.txt",
            "display_name": "未生成的文件",
            "source_step": "optional-output",
        }],
    )
    manager.wait(run["run_id"], timeout=10)
    assert manager.get_run(run["run_id"])["status"] == "completed"
    return manager, run["run_id"]


def test_task_bundle_contains_results_and_all_real_local_csv_artifacts(csv_run):
    manager, run_id = csv_run
    listed = {item["path"]: item for item in list_delivery_artifacts(manager, run_id)}
    assert set(listed) == {"summary.md", "combined.csv", "chart.svg", "chart.png"}

    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", *listed,
        }
        file_list = archive.read("文件清单.md").decode("utf-8")
        for path, artifact in listed.items():
            content, _, _ = manager.artifact_content(run_id, artifact["artifact_id"])
            assert archive.read(path) == content
            assert f"`{path}`" in file_list
            assert f"{len(content)} 字节" in file_list
        assert "合并总行数：2" in archive.read("summary.md").decode("utf-8")
        assert "north,10,north.csv" in archive.read("combined.csv").decode("utf-8")
        assert archive.read("chart.png").startswith(b"\x89PNG\r\n\x1a\n")
        assert "not-created.txt" in file_list
        result = archive.read("任务结果.md").decode("utf-8")
        assert f"运行编号：`{run_id}`" in result
        assert "运行状态：已完成" in result
        assert "合并 CSV 并生成摘要、图表和表格。" in result
        assert "合并总行数：2" in result
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["schema_version"] == 1
        assert manifest["run_id"] == run_id
        assert manifest["status"] == "completed"
        assert manifest["instruction"] == "合并 CSV 并生成摘要、图表和表格。"
        assert "合并总行数：2" in manifest["summary"]
        assert {item["path"]: item for item in manifest["artifacts"]} == listed


def test_cli_exports_task_bundle_and_preserves_selected_export(csv_run, tmp_path, capsys):
    manager, run_id = csv_run
    data_args = ["--data-dir", str(manager.root)]
    assert folder_tasks_main(["artifacts", "list", run_id, *data_args]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert {item["path"] for item in listed} == {
        "summary.md", "combined.csv", "chart.svg", "chart.png",
    }

    output = tmp_path / "exports" / "task-bundle.zip"
    assert folder_tasks_main(["results", "bundle", run_id, str(output), *data_args]) == 0
    console = capsys.readouterr().out
    assert "任务成果归档已导出" in console
    assert "没有可读取的成果" not in console
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json",
            *[item["path"] for item in listed],
        }
        assert json.loads(archive.read("manifest.json"))["run_id"] == run_id
        for artifact in listed:
            expected, _, _ = manager.artifact_content(run_id, artifact["artifact_id"])
            assert archive.read(artifact["path"]) == expected

    selected_output = tmp_path / "exports" / "selected-bundle.zip"
    selected = [item for item in listed if item["path"] in {"summary.md", "combined.csv"}]
    selection_args = [
        value for item in selected for value in ["--artifact-id", item["artifact_id"]]
    ]
    assert folder_tasks_main([
        "artifacts", "export", run_id, str(selected_output), *selection_args, *data_args,
    ]) == 0
    assert "成果包已导出" in capsys.readouterr().out
    with zipfile.ZipFile(selected_output) as archive:
        assert set(archive.namelist()) == {
            "交付说明.md", "文件清单.md", "summary.md", "combined.csv",
        }
        for artifact in selected:
            expected, _, _ = manager.artifact_content(run_id, artifact["artifact_id"])
            assert archive.read(artifact["path"]) == expected


def test_zero_byte_artifact_is_listed_and_preserved_in_bundle(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "0" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(run_id, [GeneratedFile("empty.txt", "text/plain", b"")])
    manager = FolderTaskManager(manager.root)

    artifact, = list_delivery_artifacts(manager, run_id)
    assert artifact["path"] == "empty.txt"
    assert artifact["size"] == 0
    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", "empty.txt",
        }
        assert archive.read("empty.txt") == b""
        assert "`empty.txt` | 文本 | 0 字节" in archive.read("文件清单.md").decode("utf-8")
        assert json.loads(archive.read("manifest.json"))["artifacts"] == [artifact]


def test_cli_bundle_without_artifacts_exports_only_explicit_task_records(tmp_path, capsys):
    manager = FolderTaskManager(tmp_path / "runs")
    run = manager.start_run(
        "合并 CSV",
        attachments=[{
            "path": "only.csv",
            "media_type": "text/csv",
            "content_base64": base64.b64encode(b"region,amount\nnorth,10\n").decode("ascii"),
        }],
        execution="local",
    )
    run_id = run["run_id"]
    manager.wait(run_id, timeout=10)
    assert manager.get_run(run_id)["status"] == "failed"
    assert list_delivery_artifacts(manager, run_id) == []

    with pytest.raises(ValueError, match="至少选择一个成果文件"):
        create_delivery_bundle(manager, run_id, [])

    output = tmp_path / "empty-bundle.zip"
    assert folder_tasks_main([
        "results", "bundle", run_id, str(output), "--data-dir", str(manager.root),
    ]) == 0
    console = capsys.readouterr().out
    assert "任务成果归档已导出" in console
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json",
        }
        result = archive.read("任务结果.md").decode("utf-8")
        assert "运行状态：失败" in result
        assert "## 无产物说明" in result
        assert "不代表已生成可交付成果" in result
        assert "清单为空" in archive.read("文件清单.md").decode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["status"] == "failed"
        assert manifest["instruction"] == "合并 CSV"
        assert manifest["artifacts"] == []


def test_task_bundle_includes_completed_document_results(tmp_path, monkeypatch):
    def run_selected(documents, instruction, *, status_callback, **kwargs):
        return {"documents": {
            document.document_id: {"status": "succeeded", "text": "已保存的文档处理结果"}
            for document in documents
        }}

    monkeypatch.setattr("omniagent.folder_tasks.manager.run_documents", run_selected)
    manager = FolderTaskManager(tmp_path / "runs")
    run = manager.start_run("总结文档", [{"path": "report.md", "content": "Source"}])
    run_id = run["run_id"]
    manager.wait(run_id, timeout=10)

    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        result_path = "results/report.md.result.md"
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", result_path,
        }
        assert archive.read(result_path).decode("utf-8") == "已保存的文档处理结果"
        assert result_path in archive.read("任务结果.md").decode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["instruction"] == "总结文档"
        assert manifest["documents"] == [{
            "path": "report.md", "status": "succeeded", "result": result_path, "error": None,
        }]
        assert [item["path"] for item in manifest["artifacts"]] == [result_path]


def test_task_bundle_index_is_self_contained_and_links_survive_relocation(csv_run, tmp_path):
    manager, run_id = csv_run
    artifact_paths = {item["path"] for item in list_delivery_artifacts(manager, run_id)}
    packet = create_task_artifact_bundle(manager, run_id)

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        content = archive.read("index.html").decode("utf-8")
        index = BundleIndexParser(content)
        assert any(
            tag == "html" and attrs.get("lang", "").startswith("zh")
            for tag, attrs in index.tags
        )
        assert any(
            tag == "meta" and attrs.get("charset", "").lower() == "utf-8"
            for tag, attrs in index.tags
        )
        assert not {tag for tag, _ in index.tags}.intersection(
            {"script", "iframe", "frame", "object", "embed", "base", "form"}
        )
        assert "@import" not in content.lower()
        assert "url(" not in content.lower()
        for _, attributes in index.tags:
            for name, value in attributes.items():
                assert not name.startswith("on")
                if name in {"href", "src", "action"} and value:
                    parsed = urlsplit(value)
                    assert not parsed.scheme
                    assert not parsed.netloc
                    assert not parsed.path.startswith("/")

        linked_paths = set()
        for href in index.links:
            parsed = urlsplit(href)
            if not parsed.path:
                continue
            assert not parsed.query
            assert not parsed.fragment
            path = unquote(parsed.path)
            assert ".." not in PurePosixPath(path).parts
            assert path in archive.namelist()
            linked_paths.add(path)
        assert {"任务结果.md", "文件清单.md", "manifest.json", *artifact_paths} <= linked_paths
        visible = "".join(index.text)
        assert run_id in visible
        assert "已完成" in visible
        assert "合并 CSV 并生成摘要、图表和表格。" in visible
        assert "合并总行数：2" in visible

        unpacked = tmp_path / "unpacked"
        relocated = tmp_path / "moved" / "任务交接包"
        archive.extractall(unpacked)
        relocated.parent.mkdir()
        unpacked.rename(relocated)
        assert not unpacked.exists()
        for path in linked_paths:
            target = relocated.joinpath(*PurePosixPath(path).parts).resolve()
            assert target.is_relative_to(relocated.resolve())
            assert target.is_file()
            assert target.read_bytes() == archive.read(path)


def test_task_bundle_encodes_chinese_nested_links_and_escapes_html(artifact_run):
    manager, run_id = artifact_run
    instruction = '整理 <script>alert("指令")</script> & "资料"'
    summary = '结论 <img src=x onerror="alert(1)"> & <b>保留原文</b>'
    manager._runs[run_id].update(instruction=instruction, summary=summary)
    contents = {
        "报告/季度 汇总 #1?进度=100% & <终稿>.md": "# 已整理的项目结论\n".encode(),
        "图片/流程 图 #2 & '说明'.svg": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
    }
    manager._store_file_artifacts(run_id, [
        GeneratedFile(path, "text/markdown" if path.endswith(".md") else "image/svg+xml", data)
        for path, data in contents.items()
    ])

    with zipfile.ZipFile(io.BytesIO(create_task_artifact_bundle(manager, run_id))) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", *contents,
        }
        content = archive.read("index.html").decode("utf-8")
        index = BundleIndexParser(content)
        visible = "".join(index.text)
        assert instruction in visible
        assert summary in visible
        assert "&lt;script&gt;" in content
        assert "&lt;img" in content
        assert "&amp;" in content
        assert "script" not in {tag for tag, _ in index.tags}
        assert not any(name.startswith("on") for _, attrs in index.tags for name in attrs)
        for path, data in contents.items():
            assert archive.read(path) == data
            assert path in visible
            matches = [href for href in index.links if unquote(urlsplit(href).path) == path]
            assert len(matches) == 1
            href, = matches
            parsed = urlsplit(href)
            assert not parsed.scheme
            assert not parsed.netloc
            assert not parsed.query
            assert not parsed.fragment
            assert not parsed.path.startswith("/")
            assert "%20" in href
            assert "%23" in href
            assert "%26" in href
            if "?" in path:
                assert "%3f" in href.lower()
                assert "%25" in href
                assert "%3c" in href.lower()
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["instruction"] == instruction
        assert manifest["summary"] == summary
        assert {item["path"] for item in manifest["artifacts"]} == set(contents)


def test_task_bundle_explicitly_records_lost_and_never_generated_artifacts(artifact_run):
    manager, run_id = artifact_run
    state = manager._runs[run_id]
    state["declared_artifacts"] = manager._declared_artifacts([{
        "path": "报告/尚未生成.csv",
        "display_name": "尚未生成的表格",
        "source_step": "expected-output",
    }])
    state["documents"] = [{
        "id": "lost-document-result",
        "path": "资料/已处理.md",
        "status": "succeeded",
        "result_file": "missing-result.md",
        "error": None,
        "clarification_ids": [],
    }]
    manager._store_file_artifacts(run_id, [
        GeneratedFile("报告/可读取.md", "text/markdown", "仍可交付的成果".encode()),
        GeneratedFile("报告/已丢失.txt", "text/plain", b"removed after registration"),
    ])
    lost = next(item for item in state["artifacts"] if item["path"] == "报告/已丢失.txt")
    (manager.root / "runs" / run_id / "artifacts" / f"{lost['id']}.blob").unlink()
    missing_paths = {
        "报告/已丢失.txt", "报告/尚未生成.csv", "results/资料/已处理.md.result.md",
    }
    assert [item["path"] for item in list_delivery_artifacts(manager, run_id)] == [
        "报告/可读取.md",
    ]

    with zipfile.ZipFile(io.BytesIO(create_task_artifact_bundle(manager, run_id))) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", "报告/可读取.md",
        }
        index = BundleIndexParser(archive.read("index.html").decode("utf-8"))
        linked_paths = {unquote(urlsplit(href).path) for href in index.links}
        assert not missing_paths.intersection(linked_paths)
        for text in ["".join(index.text), archive.read("任务结果.md").decode("utf-8")]:
            assert "缺失" in text or "不可读取" in text
            for path in missing_paths:
                assert path in text
        file_list = archive.read("文件清单.md").decode("utf-8")
        assert "报告/可读取.md" in file_list
        assert all(path in file_list for path in missing_paths)
        assert "## 缺失成果（未打包）" in file_list
        manifest = json.loads(archive.read("manifest.json"))
        assert [item["path"] for item in manifest["artifacts"]] == ["报告/可读取.md"]
        missing = {item["path"]: item for item in manifest["missing_artifacts"]}
        assert set(missing) == missing_paths
        assert all(item["status"] == "missing" for item in missing.values())
        assert all(item["missing_reason"] for item in missing.values())
        assert missing["报告/尚未生成.csv"]["source_step"] == "expected-output"
        assert manifest["documents"] == [{
            "path": "资料/已处理.md", "status": "succeeded", "result": None, "error": None,
        }]


@pytest.mark.parametrize(("status", "label"), [
    ("running", "运行中"),
    ("queued", "排队中"),
    ("paused", "已暂停"),
    ("awaiting_answer", "等待补充信息"),
    ("awaiting_approval", "等待审批"),
    ("cancelling", "正在取消"),
    ("cancelled", "已取消"),
    ("failed", "失败"),
])
def test_task_bundle_preserves_unfinished_status_and_existing_outputs(artifact_run, status, label):
    manager, run_id = artifact_run
    manager._runs[run_id]["status"] = status
    manager._store_file_artifacts(run_id, [
        GeneratedFile("部分结果.txt", "text/plain", b"saved before completion"),
    ])

    with zipfile.ZipFile(io.BytesIO(create_task_artifact_bundle(manager, run_id))) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", "部分结果.txt",
        }
        assert archive.read("部分结果.txt") == b"saved before completion"
        assert f"运行状态：{label}" in archive.read("任务结果.md").decode("utf-8")
        index = BundleIndexParser(archive.read("index.html").decode("utf-8"))
        assert label in "".join(index.text)
        assert "部分结果.txt" in {unquote(urlsplit(href).path) for href in index.links}
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["status"] == status
        assert [item["path"] for item in manifest["artifacts"]] == ["部分结果.txt"]


def test_task_bundle_preserves_mixed_document_step_results(artifact_run):
    manager, run_id = artifact_run
    error = {"type": "processing_error", "message": "无法处理 <字段> & 需要修复"}
    manager._runs[run_id].update(status="running", documents=[
        {
            "id": "saved-document", "path": "资料/输入 #1.md", "status": "succeeded",
            "result_file": "saved-result.md", "error": None, "clarification_ids": [],
        },
        {
            "id": "failed-document", "path": "失败 & <输入>.txt", "status": "failed",
            "error": error, "clarification_ids": [],
        },
        {
            "id": "queued-document", "path": "尚未开始.md", "status": "queued",
            "error": None, "clarification_ids": [],
        },
    ])
    result_dir = manager.root / "runs" / run_id / "results"
    result_dir.mkdir()
    result_content = "# 已保存的步骤结果\n\n保留真实输出，不重新执行。\n".encode()
    (result_dir / "saved-result.md").write_bytes(result_content)
    result_path = "results/资料/输入 #1.md.result.md"

    with zipfile.ZipFile(io.BytesIO(create_task_artifact_bundle(manager, run_id))) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", result_path,
        }
        assert archive.read(result_path) == result_content
        index = BundleIndexParser(archive.read("index.html").decode("utf-8"))
        visible = "".join(index.text)
        assert result_path in {unquote(urlsplit(href).path) for href in index.links}
        for text in [visible, archive.read("任务结果.md").decode("utf-8")]:
            assert "资料/输入 #1.md" in text
            assert "失败 & <输入>.txt" in text
            assert "尚未开始.md" in text
            assert error["message"] in text
            assert "成功" in text
            assert "失败" in text
            assert "排队中" in text
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["status"] == "running"
        assert manifest["documents"] == [
            {"path": "资料/输入 #1.md", "status": "succeeded", "result": result_path,
             "error": None},
            {"path": "失败 & <输入>.txt", "status": "failed", "result": None, "error": error},
            {"path": "尚未开始.md", "status": "queued", "result": None, "error": None},
        ]


def test_task_bundle_excludes_unregistered_unsafe_symlink_and_credential_files(
    artifact_run, tmp_path, monkeypatch,
):
    manager, run_id = artifact_run
    secret = "synthetic-openai-credential-canary-value"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    state = manager._runs[run_id]
    state["provider_api_key"] = secret
    state["conversation"] = [{"role": "user", "content": secret}]
    manager._store_file_artifacts(run_id, [
        GeneratedFile("已登记/结果.txt", "text/plain", b"shareable result"),
        GeneratedFile("已登记/外部链接.txt", "text/plain", b"replace with a symlink"),
    ])
    run_dir = manager.root / "runs" / run_id
    artifact_dir = run_dir / "artifacts"
    (artifact_dir / "unregistered.txt").write_text(secret)
    (run_dir / "conversation.json").write_text(json.dumps(state["conversation"]))
    workspace = run_dir / "workspace"
    workspace.mkdir()
    (workspace / ".env").write_text(f"OPENAI_API_KEY={secret}\n")
    outside = tmp_path / "private-credentials.txt"
    outside.write_text(secret)
    linked = next(item for item in state["artifacts"] if item["path"] == "已登记/外部链接.txt")
    blob = artifact_dir / f"{linked['id']}.blob"
    blob.unlink()
    blob.symlink_to(outside)
    for artifact_id, path in [("2" * 16, "../越界.txt"), ("3" * 16, "/绝对路径.txt")]:
        (artifact_dir / f"{artifact_id}.blob").write_text(secret)
        state["artifacts"].append({
            "id": artifact_id, "path": path, "status": "completed",
            "media_type": "text/plain", "size": len(secret),
        })
    listed = list_delivery_artifacts(manager, run_id)
    assert [item["path"] for item in listed] == ["已登记/结果.txt"]

    with zipfile.ZipFile(io.BytesIO(create_task_artifact_bundle(manager, run_id))) as archive:
        assert set(archive.namelist()) == {
            "index.html", "任务结果.md", "文件清单.md", "manifest.json", "已登记/结果.txt",
        }
        assert archive.read("已登记/结果.txt") == b"shareable result"
        assert all(secret.encode() not in archive.read(path) for path in archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["artifacts"] == listed
        assert {item["path"] for item in manifest["missing_artifacts"]} == {"已登记/外部链接.txt"}
        index = BundleIndexParser(archive.read("index.html").decode("utf-8"))
        linked_paths = {unquote(urlsplit(href).path) for href in index.links}
        assert "已登记/外部链接.txt" not in linked_paths
        assert "unregistered.txt" not in "".join(index.text)


@pytest.mark.parametrize(("path", "message"), [
    ("index.html", "说明文件重名"),
    ("index.html/附件.txt", "文件/目录路径冲突"),
])
def test_task_bundle_reserves_index_path_without_changing_selected_exports(
    artifact_run, path, message,
):
    manager, run_id = artifact_run
    manager._store_file_artifacts(run_id, [GeneratedFile(path, "text/plain", b"original file")])
    artifact, = list_delivery_artifacts(manager, run_id)

    with pytest.raises(ValueError, match=message):
        create_task_artifact_bundle(manager, run_id)

    selected = create_delivery_bundle(manager, run_id, [artifact["artifact_id"]])
    with zipfile.ZipFile(io.BytesIO(selected)) as archive:
        assert set(archive.namelist()) == {"交付说明.md", "文件清单.md", path}
        assert archive.read(path) == b"original file"


def test_bundle_contains_only_selected_registered_files_with_chinese_docs(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "a" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "execution": "local",
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(run_id, [
        GeneratedFile("报告/总结.md", "text/markdown", "可交付的结论".encode()),
        GeneratedFile("图片/流程.png", "image/png", b"PNG bytes"),
    ])
    # An unregistered blob must not be discovered or copied into the bundle.
    (manager.root / "runs" / run_id / "artifacts" / "unregistered.txt").write_text("secret")

    listed = list_delivery_artifacts(manager, run_id)
    report = next(item for item in listed if item["path"] == "报告/总结.md")
    packet = create_delivery_bundle(
        manager, run_id, [report["artifact_id"]], package_name="周会材料",
        note="请同事先阅读结论，再讨论后续安排。",
    )

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert set(archive.namelist()) == {"交付说明.md", "文件清单.md", "报告/总结.md"}
        assert archive.read("报告/总结.md").decode() == "可交付的结论"
        assert "周会材料" in archive.read("交付说明.md").decode()
        assert "请同事先阅读结论" in archive.read("交付说明.md").decode()
        assert "报告/总结.md" in archive.read("文件清单.md").decode()


def test_bundle_delivery_note_includes_task_summary(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "e" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "completed",
        "execution": "local",
        "created_at": 1_700_000_000,
        "completed_at": 1_700_000_060,
        "documents": [],
        "artifacts": [],
    }
    manager._store_file_artifacts(run_id, [
        GeneratedFile("结果.md", "text/markdown", "处理结果".encode()),
    ])
    artifact = list_delivery_artifacts(manager, run_id)[0]

    packet = create_delivery_bundle(manager, run_id, [artifact["artifact_id"]])

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        note = archive.read("交付说明.md").decode()
        assert "## 任务摘要" in note
        assert f"运行编号：`{run_id}`" in note
        assert "运行状态：已完成" in note
        assert "执行方式：本地执行" in note
        assert "本包成果：1 个已登记且可读取的文件" in note


def test_failed_run_can_export_registered_artifact(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "f" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {
        "run_id": run_id,
        "status": "failed",
        "execution": "agent",
        "documents": [{
            "id": "failed-document",
            "path": "input.txt",
            "status": "failed",
            "error": {"type": "processing_error", "message": "failed"},
            "clarification_ids": [],
        }],
        "artifacts": [],
    }
    content = b"Saved before the run failed"
    manager._store_file_artifacts(run_id, [
        GeneratedFile("partial.txt", "text/plain", content),
    ])
    listed = list_delivery_artifacts(manager, run_id)
    assert len(listed) == 1

    packet = create_delivery_bundle(manager, run_id, [listed[0]["artifact_id"]])

    with zipfile.ZipFile(io.BytesIO(packet)) as archive:
        assert archive.read("partial.txt") == content
        note = archive.read("交付说明.md").decode()
        assert "运行状态：失败" in note
        assert "本包仍包含运行过程中已生成并登记的成果" in note


def test_bundle_rejects_file_directory_conflicts_with_selected_and_reserved_paths(tmp_path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "b" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}
    manager._store_file_artifacts(run_id, [
        GeneratedFile("报告", "text/plain", b"file"),
        GeneratedFile("报告/图片.png", "image/png", b"image"),
        GeneratedFile("交付说明.md/附加.txt", "text/plain", b"reserved path"),
    ])
    artifacts = {item["path"]: item for item in list_delivery_artifacts(manager, run_id)}

    with pytest.raises(ValueError, match="文件/目录路径冲突"):
        create_delivery_bundle(
            manager, run_id,
            [artifacts["报告"]["artifact_id"], artifacts["报告/图片.png"]["artifact_id"]],
        )
    with pytest.raises(ValueError, match="文件/目录路径冲突"):
        create_delivery_bundle(manager, run_id, [artifacts["交付说明.md/附加.txt"]["artifact_id"]])


@pytest.mark.parametrize("path", ["报告.md\0附件.txt", "报告/换\n行.md"])
def test_bundle_does_not_publish_paths_that_zip_or_windows_would_reinterpret(tmp_path, path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "c" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}
    manager._store_file_artifacts(run_id, [GeneratedFile(path, "text/plain", b"content")])
    artifact_id = manager.get_run(run_id)["artifacts"][0]["id"]

    assert list_delivery_artifacts(manager, run_id) == []
    with pytest.raises(KeyError, match="不属于本次运行"):
        create_delivery_bundle(manager, run_id, [artifact_id])


@pytest.mark.parametrize("path", ["C:/报告.md", "C:报告.md"])
def test_file_artifact_store_rejects_windows_drive_paths(tmp_path, path):
    manager = FolderTaskManager(tmp_path / "runs")
    run_id = "d" * 16
    (manager.root / "runs" / run_id / "artifacts").mkdir(parents=True)
    manager._runs[run_id] = {"run_id": run_id, "documents": [], "artifacts": []}

    with pytest.raises(ValueError, match="generated artifact path is invalid"):
        manager._store_file_artifacts(
            run_id, [GeneratedFile(path, "text/plain", b"content")],
        )

    assert manager.get_run(run_id)["artifacts"] == []
