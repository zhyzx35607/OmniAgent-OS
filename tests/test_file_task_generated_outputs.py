import base64
import io
import json
import zipfile
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.result_compare import ComparisonStore
from omniagent.router import LLMRouter


def test_agent_file_outputs_are_saved_downloadable_and_timed(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module

    response = json.dumps({
        "files": [
            {"path": "brief.md", "content": "First edition"},
            {
                "path": "preview.svg",
                "media_type": "image/svg+xml",
                "content": '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>',
            },
        ]
    })

    class Provider:
        def generate(self, prompt, **options):
            assert "Source document" in prompt
            return response

    actual_run_documents = manager_module.run_documents

    def run_with_provider(*args, **kwargs):
        return actual_run_documents(
            *args,
            router_factory=lambda: LLMRouter({"demo": Provider()}),
            **kwargs,
        )

    monkeypatch.setattr(manager_module, "run_documents", run_with_provider)
    manager = FolderTaskManager(tmp_path / "workspace")
    run = manager.start_run(
        "Write a brief and a small SVG preview.",
        attachments=[{
            "path": "source.txt",
            "content_base64": base64.b64encode(b"Demo source").decode("ascii"),
        }],
    )
    manager.wait(run["run_id"])

    completed = manager.get_run(run["run_id"])
    artifacts = {item["path"]: item for item in completed["artifacts"]}
    assert set(artifacts) == {"result.md", "brief.md", "preview.svg"}
    assert completed["metrics"]["elapsed_seconds"] >= 0
    assert manager.artifact_content(run["run_id"], artifacts["preview.svg"]["id"])[2] == (
        "image/svg+xml"
    )
    with zipfile.ZipFile(io.BytesIO(manager.artifacts_zip(run["run_id"]))) as bundle:
        assert "brief.md" in bundle.namelist()
        assert bundle.read("preview.svg").startswith(b"<svg")

    reloaded = FolderTaskManager(tmp_path / "workspace").get_run(run["run_id"])
    assert reloaded["metrics"] == completed["metrics"]

    second = manager.start_run(
        "Write a second brief and SVG preview.",
        attachments=[{
            "path": "source.txt",
            "content_base64": base64.b64encode(b"Demo source").decode("ascii"),
        }],
    )
    manager.wait(second["run_id"])
    comparison = ComparisonStore(tmp_path / "workspace").create(
        run["run_id"], second["run_id"]
    )
    pairs = {item["path"]: item for item in comparison["artifacts"]}
    assert set(pairs) == {"brief.md", "preview.svg", "result.md"}
    assert comparison["left"]["summary"] == "First edition"
    assert pairs["brief.md"]["kind"] == "text"
    assert all(
        side["data_url"].startswith("data:image/svg+xml;base64,")
        for side in (pairs["preview.svg"]["left"], pairs["preview.svg"]["right"])
    )


def test_agent_reads_saved_attachment_copies_and_folder_runs_still_work(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module

    prompts = []

    class Provider:
        def generate(self, prompt, **options):
            prompts.append(prompt)
            return "已根据附件完成整理。"

    actual_run_documents = manager_module.run_documents

    def run_with_provider(*args, **kwargs):
        return actual_run_documents(
            *args,
            router_factory=lambda: LLMRouter({"demo": Provider()}),
            **kwargs,
        )

    monkeypatch.setattr(manager_module, "run_documents", run_with_provider)
    campaign = tmp_path / "campaign.md"
    attendees = tmp_path / "attendees.csv"
    campaign.write_text("社区活动将于周六举行。", encoding="utf-8")
    attendees.write_text("姓名,人数\n林晓,2\n陈雨,3\n", encoding="utf-8")
    attachments = [
        {
            "path": path.name,
            "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
        }
        for path in (campaign, attendees)
    ]

    manager = FolderTaskManager(tmp_path / "workspace")
    run = manager.start_run("整理活动和报名人数", attachments=attachments)
    campaign.write_text("源文件后来被改写。", encoding="utf-8")
    attendees.write_text("姓名,人数\n其他报名者,99\n", encoding="utf-8")
    manager.wait(run["run_id"])

    saved = manager.get_run(run["run_id"])
    assert saved["status"] == "completed"
    assert len(saved["inputs"]) == 2
    assert "inputs/campaign.md" in prompts[0]
    assert "社区活动将于周六举行。" in prompts[0]
    assert "林晓,2" in prompts[0]
    assert "源文件后来被改写" not in prompts[0]
    reloaded = FolderTaskManager(tmp_path / "workspace")
    refreshed = reloaded.get_run(run["run_id"])
    saved_inputs = {item["path"]: item for item in refreshed["inputs"]}
    assert saved_inputs["campaign.md"]["preview_url"].endswith("/preview")
    assert saved_inputs["attendees.csv"]["download_url"].endswith("/download")
    assert reloaded.attachment_content(
        run["run_id"], saved_inputs["campaign.md"]["id"]
    )[0] == "社区活动将于周六举行。".encode()
    handler = type("AttachmentHandler", (FolderTaskHandler,), {"manager": reloaded})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base_url + saved_inputs["campaign.md"]["preview_url"]) as response:
            assert response.headers["Content-Type"] == "text/plain; charset=utf-8"
            assert response.read().decode("utf-8") == "社区活动将于周六举行。"
        with urlopen(base_url + saved_inputs["attendees.csv"]["download_url"]) as response:
            assert "attachment;" in response.headers["Content-Disposition"]
            assert response.read().decode("utf-8") == "姓名,人数\n林晓,2\n陈雨,3\n"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    folder_run = reloaded.start_run(
        "整理普通文件", [{"path": "notes.md", "content": "没有附件的普通文件任务。"}],
        attachments=None,
    )
    reloaded.wait(folder_run["run_id"])
    assert reloaded.get_run(folder_run["run_id"])["status"] == "completed"
    assert "没有附件的普通文件任务。" in prompts[-1]
