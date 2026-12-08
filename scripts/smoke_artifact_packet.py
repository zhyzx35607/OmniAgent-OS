"""通过真实本地文件运行验证详情浏览与成果包 CLI。"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from omniagent.folder_tasks.manager import FolderTaskManager  # noqa: E402
from omniagent.folder_tasks.webapp import FolderTaskHandler  # noqa: E402


def _request(url: str, payload: object | None = None) -> tuple[bytes, dict[str, str]]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    with urlopen(Request(url, data=data, headers=headers), timeout=5) as response:
        return response.read(), dict(response.headers.items())


def _cli(command: list[str], env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "omniagent.cli", "folder-tasks", *command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


def _artifact_rows(value: object) -> list[dict[str, object]]:
    if isinstance(value, list):
        rows = value
    elif isinstance(value, dict):
        rows = value.get("artifacts", value.get("items", []))
    else:
        rows = []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise AssertionError("CLI 未返回可读取的产物清单")
    return rows


def _quiet_log_message(_handler: FolderTaskHandler, _format: str, *_args: object) -> None:
    return None


def main() -> int:
    with tempfile.TemporaryDirectory(prefix=".artifact-packet-smoke-", dir=ROOT) as temporary:
        data_dir = Path(temporary) / "workspace"
        manager = FolderTaskManager(data_dir)
        handler = type(
            "SmokeFolderTaskHandler",
            (FolderTaskHandler,),
            {"manager": manager, "log_message": _quiet_log_message},
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"

        try:
            for attempt in range(20):
                try:
                    _request(f"{base_url}/folder-tasks")
                    break
                except URLError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)

            inputs = {
                "一月.csv": "类别,金额\n文档,120\n图片,80\n",
                "二月.csv": "类别,金额\n文档,140\n表格,60\n",
            }
            attachments = [
                {
                    "path": name,
                    "media_type": "text/csv",
                    "content_base64": base64.b64encode(content.encode("utf-8")).decode("ascii"),
                }
                for name, content in inputs.items()
            ]
            created, _ = _request(
                f"{base_url}/api/runs",
                {
                    "instruction": "合并 CSV 并生成运行摘要、数值图和合并表格。",
                    "attachments": attachments,
                    "execution": "local",
                },
            )
            run = json.loads(created)
            run_id = run["run_id"]

            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                detail_bytes, _ = _request(f"{base_url}/api/runs/{run_id}")
                detail = json.loads(detail_bytes)
                if detail["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.05)
            if detail["status"] != "completed":
                raise AssertionError(f"示例运行未完成：{detail['status']}")

            page, _ = _request(f"{base_url}/folder-tasks")
            direct_page, _ = _request(f"{base_url}/folder-tasks?run_id={run_id}")
            assets, _ = _request(f"{base_url}/folder-tasks/assets/app.js")
            assert page and direct_page == page and assets
            app_source = assets.decode("utf-8")
            assert "restoreRunFromQuery" in app_source
            assert "URLSearchParams(window.location.search)" in app_source
            assert 'id="delivery-form"' in page.decode("utf-8")
            assert "/delivery-bundle" in app_source
            assert "checkbox" in app_source
            detail_rows = detail.get("artifacts", [])
            expected_paths = {"summary.md", "chart.svg", "combined.csv"}
            assert {item["path"] for item in detail_rows} == expected_paths
            assert {item["kind"] for item in detail_rows} == {"markdown", "image", "csv"}

            downloaded: dict[str, bytes] = {}
            for artifact in detail_rows:
                preview, _ = _request(base_url + artifact["preview_url"])
                content, _ = _request(base_url + artifact["download_url"])
                assert preview == content, f"预览与下载不一致：{artifact['path']}"
                downloaded[artifact["path"]] = content

            markdown = downloaded["summary.md"].decode("utf-8")
            table = downloaded["combined.csv"].decode("utf-8")
            image = downloaded["chart.svg"].decode("utf-8")
            assert "金额" in markdown and "金额" in table
            assert "金额" in image and "<svg" in image
            assert "一月.csv" in table and "二月.csv" in table

            selected = [item for item in detail_rows if item["path"] != "combined.csv"]
            selected_ids = [item["artifact_id"] for item in selected]
            note = "请转发给项目同事，图片用于会上展示。"
            export_request = {
                "artifact_ids": selected_ids,
                "package_name": "同事交付包",
                "note": note,
            }
            page_packet, packet_headers = _request(
                f"{base_url}/api/runs/{run_id}/delivery-bundle", export_request
            )
            assert packet_headers.get("Content-Type") == "application/zip"
            assert quote("同事交付包.zip", safe="") in packet_headers.get(
                "Content-Disposition", ""
            )
            with zipfile.ZipFile(io.BytesIO(page_packet)) as packet:
                names = set(packet.namelist())
                assert names == {"交付说明.md", "文件清单.md", *(item["path"] for item in selected)}
                assert "combined.csv" not in names
                assert note in packet.read("交付说明.md").decode("utf-8")
                assert "combined.csv" not in packet.read("文件清单.md").decode("utf-8")
                for path in (item["path"] for item in selected):
                    content = downloaded[path]
                    assert path in names
                    assert packet.read(path) == content

            env = os.environ.copy()
            current_pythonpath = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = os.pathsep.join(
                part for part in (str(ROOT / "src"), current_pythonpath) if part
            )
            listed = json.loads(
                _cli(["artifacts", "list", run_id, "--data-dir", str(data_dir)], env)
            )
            cli_rows = _artifact_rows(listed)
            assert {str(item["path"]) for item in cli_rows} == expected_paths

            packet_path = Path(temporary) / "成果包.zip"
            _cli(
                [
                    "artifacts",
                    "export",
                    run_id,
                    str(packet_path),
                    *[
                        argument
                        for identity in selected_ids
                        for argument in ("--artifact-id", identity)
                    ],
                    "--package-name",
                    "同事交付包",
                    "--note",
                    note,
                    "--data-dir",
                    str(data_dir),
                ],
                env,
            )
            with zipfile.ZipFile(packet_path) as packet:
                names = set(packet.namelist())
                assert names == {"交付说明.md", "文件清单.md", *(item["path"] for item in selected)}
                assert "combined.csv" not in names
                for path in (item["path"] for item in selected):
                    content = downloaded[path]
                    assert path in names
                    assert packet.read(path) == content
                delivery_note = packet.read("交付说明.md").decode("utf-8")
                file_list = packet.read("文件清单.md").decode("utf-8")
                assert "同事交付包" in delivery_note and note in delivery_note
                assert all(item["path"] in file_list for item in selected)
                assert "combined.csv" not in file_list

            print(f"通过：运行 {run_id} 的成果选择、网页与 CLI 中文交付包内容一致。")
            return 0
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=2)


if __name__ == "__main__":
    raise SystemExit(main())
