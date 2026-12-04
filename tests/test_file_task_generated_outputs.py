import base64
import io
import json
import zipfile

from omniagent.folder_tasks.manager import FolderTaskManager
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
