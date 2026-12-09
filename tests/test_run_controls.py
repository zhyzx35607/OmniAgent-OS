from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.webapp import FolderTaskHandler


def test_local_agent_run_can_be_paused_resumed_cancelled_and_inspected(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    manager = FolderTaskManager(tmp_path / "runs")
    release = {"pause.md": threading.Event(), "cancel.md": threading.Event()}
    provider_started = {path: threading.Event() for path in release}
    provider_finished = {path: threading.Event() for path in release}

    class TestHandler(FolderTaskHandler):
        def do_POST(self):
            if self.path != "/chat/completions":
                return super().do_POST()
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = request["messages"][0]["content"]
            document_path = prompt.split("Source document: ", 1)[1].splitlines()[0]
            if document_path in release:
                provider_started[document_path].set()
                if not release[document_path].wait(timeout=30):
                    self.send_error(504)
                    return
            content = f"本地代理已完成 {document_path}"
            body = json.dumps({
                "choices": [{"message": {"content": content}}],
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if document_path in provider_finished:
                provider_finished[document_path].set()

        def log_message(self, format, *args):
            pass

    TestHandler.manager = manager
    server = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "openai-chat")
    monkeypatch.setenv("OMNIAGENT_API_KEY", "local-smoke")
    monkeypatch.setenv("OMNIAGENT_ENDPOINT", f"{base_url}/chat/completions")
    run = None

    def cli(action: str, run_id: str) -> str:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            item for item in (str(root / "src"), env.get("PYTHONPATH", "")) if item
        )
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from omniagent.cli import main; main()",
                "运行控制",
                action,
                run_id,
                "--服务地址",
                base_url,
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    def wait_for(predicate, message: str) -> None:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        raise AssertionError(message)

    try:
        run = manager.start_run("整理来源", [
            {"path": "fast.md", "content": "快速来源"},
            {"path": "pause.md", "content": "暂停来源"},
            {"path": "cancel.md", "content": "取消来源"},
        ])
        ids = {document["path"]: document["id"] for document in run["documents"]}
        assert provider_started["pause.md"].wait(timeout=5)
        assert provider_started["cancel.md"].wait(timeout=5)
        wait_for(
            lambda: manager.get_run(run["run_id"])["documents"][0]["status"] == "succeeded",
            "快速文档未能在其他代理任务运行时完成",
        )

        paused_output = cli("暂停", run["run_id"])
        assert "已暂停运行" in paused_output
        assert "运行状态 已暂停（paused）" in paused_output
        release["pause.md"].set()
        assert provider_finished["pause.md"].wait(timeout=5)
        wait_for(
            lambda: manager.get_run(run["run_id"])["status"] == "paused",
            "暂停后的任务未进入已暂停状态",
        )
        paused = manager.get_run(run["run_id"])
        assert paused["status"] == "paused"
        assert paused["documents"][1]["status"] == "running"

        resumed_output = cli("继续", run["run_id"])
        assert "已继续运行" in resumed_output
        assert "运行状态 运行中（running）" in resumed_output
        wait_for(
            lambda: manager.get_run(run["run_id"])["documents"][1]["status"] == "succeeded",
            "继续后暂停的文档没有完成",
        )
        status_output = cli("状态", run["run_id"])
        assert "运行状态 运行中（running）" in status_output
        assert "任务进度 2/3 项已完成" in status_output
        assert "暂停运行" in status_output and "继续运行" in status_output

        cancelled_output = cli("取消", run["run_id"])
        assert "正在取消" in cancelled_output
        assert "运行状态 正在取消（cancelling）" in cancelled_output
        assert "取消运行" in cancelled_output
        release["cancel.md"].set()
        wait_for(
            lambda: manager.get_run(run["run_id"])["status"] == "cancelled",
            "取消后的代理任务未能停止",
        )
        manager.wait(run["run_id"], timeout=5)

        detail = json.loads(urlopen(f"{base_url}/api/runs/{run['run_id']}").read())
        assert detail["status"] == "cancelled"
        assert [item["action"] for item in detail["control_log"]] == [
            "pause", "resume", "cancel",
        ]
        with urlopen(
            f"{base_url}/api/runs/{run['run_id']}/documents/{ids['fast.md']}/result"
        ) as response:
            assert response.read().decode("utf-8") == "本地代理已完成 fast.md"
        with urlopen(
            f"{base_url}/api/runs/{run['run_id']}/documents/{ids['pause.md']}/result"
        ) as response:
            assert response.read().decode("utf-8") == "本地代理已完成 pause.md"
        final_status = cli("状态", run["run_id"])
        assert "运行状态 已取消（cancelled）" in final_status
        assert all(
            label in final_status
            for label in ("暂停运行", "继续运行", "取消运行")
        )
    finally:
        for event in release.values():
            event.set()
        if run is not None:
            manager.wait(run["run_id"], timeout=2)
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
