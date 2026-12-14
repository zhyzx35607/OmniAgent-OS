from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run, show_run
from omniagent.run_reports import render_run_report


def test_run_detail_exposes_safe_markdown_report_preview(tmp_path):
    manager = FolderTaskManager(tmp_path / "workspace")
    workflow_path = Path(__file__).resolve().parents[1] / "examples/run-replay/workflow.json"
    run = create_run(
        workflow_path,
        runs=manager.root / "run-replay",
        artifacts=manager.root / "run-replay-artifacts",
    )
    handler = type("RunReportPreviewHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(f"{base_url}/run-replay/{run['run_id']}", timeout=5) as response:
            page = response.read().decode("utf-8")
            assert response.status == 200
            assert 'id="run-report-preview-button"' in page
            assert 'aria-controls="run-report-preview"' in page
            assert 'id="run-report-preview"' in page
            assert 'id="run-report-preview-content"' in page
            assert 'id="run-report-markdown"' in page
            assert 'id="run-report-html"' in page

        with urlopen(
            f"{base_url}/api/run-replay/{run['run_id']}/report.md", timeout=5
        ) as response:
            markdown = response.read().decode("utf-8")
            assert response.status == 200
            detail = show_run(
                run["run_id"],
                runs=manager.root / "run-replay",
                artifacts=manager.root / "run-replay-artifacts",
            )
            assert markdown == render_run_report(detail)

        script = (
            Path(__file__).resolve().parents[1]
            / "src/omniagent/folder_tasks/web/run-replay.js"
        ).read_text(encoding="utf-8")
        assert "runReportPreviewContent.textContent = markdown" in script
        assert "runReportPreviewContent.innerHTML" not in script
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
