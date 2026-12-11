from __future__ import annotations

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler
from omniagent.run_replay.runner import create_run


def test_approval_http_records_comment_and_resumes_downstream_steps(tmp_path):
    workflow = tmp_path / "approval.json"
    workflow.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": "approval-http-test",
                "tasks": [
                    {"id": "prepare", "payload": {"operation": "copy", "input": "Review"}},
                    {
                        "id": "review",
                        "depends_on": ["prepare"],
                        "payload": {"type": "approval", "prompt": "Confirm?"},
                    },
                    {
                        "id": "continue",
                        "depends_on": ["review"],
                        "payload": {"operation": "append", "suffix": " approved"},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    manager = FolderTaskManager(tmp_path / "workspace")
    created = create_run(
        workflow,
        runs=manager.root / "run-replay",
        artifacts=manager.root / "run-replay-artifacts",
    )
    assert created["status"] == "awaiting_approval"

    handler = type("ApprovalHandler", (FolderTaskHandler,), {"manager": manager})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = f"http://127.0.0.1:{server.server_port}/api/run-replay/{created['run_id']}/approval"

    def submit(decision: str, comment: str) -> dict:
        request = Request(
            endpoint,
            data=json.dumps({"decision": decision, "comment": comment}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            assert response.status == 200
            return json.loads(response.read())["run"]

    try:
        noted = submit("comment", "Checked the result")
        assert noted["status"] == "awaiting_approval"
        assert noted["approval"]["comments"][0]["comment"] == "Checked the result"

        resumed = submit("approve", "Proceed")
        assert resumed["status"] == "succeeded"
        assert [step["status"] for step in resumed["steps"]] == ["succeeded"] * 3
        assert resumed["steps"][2]["output"] == "Review approved"

        missing_endpoint = endpoint.replace(created["run_id"], "f" * 32)
        missing_request = Request(
            missing_endpoint,
            data=json.dumps({"decision": "approve"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urlopen(missing_request, timeout=5)
        except HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("missing run should return HTTP 404")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
