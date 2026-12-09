"""运行真实本地 CSV 工作流，验证运行详情中的成果预览与下载。"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "delivery_bundles" / "image"
sys.path.insert(0, str(ROOT / "src"))

from omniagent.folder_tasks.manager import FolderTaskManager  # noqa: E402
from omniagent.folder_tasks.webapp import FolderTaskHandler  # noqa: E402


def request(url: str, payload: dict | None = None) -> tuple[bytes, dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers), timeout=10) as response:
        return response.read(), dict(response.headers.items())


def main() -> int:
    with tempfile.TemporaryDirectory(prefix=".run-output-gallery-", dir=ROOT) as directory:
        manager = FolderTaskManager(Path(directory))
        handler = type("SmokeHandler", (FolderTaskHandler,), {
            "manager": manager, "log_message": lambda *_args: None,
        })
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            attachments = [{
                "path": path.name,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
            } for path in sorted(FIXTURES.glob("*.csv"))]
            created, _ = request(f"{base}/api/runs", {
                "instruction": "合并 CSV 并生成运行摘要、数值图和合并表格。",
                "attachments": attachments,
                "execution": "local",
            })
            run_id = json.loads(created)["run_id"]
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                raw, _ = request(f"{base}/api/runs/{run_id}")
                detail = json.loads(raw)
                if detail["status"] in {"completed", "failed"}:
                    break
                time.sleep(0.05)
            assert detail["status"] == "completed", detail
            artifacts = {item["path"]: item for item in detail["artifacts"]}
            assert set(artifacts) == {"summary.md", "chart.svg", "combined.csv"}
            assert {item["kind"] for item in artifacts.values()} == {"markdown", "image", "csv"}
            assert all(item["source_step"] == "CSV 本地汇总" for item in artifacts.values())

            for path, row in artifacts.items():
                preview, preview_headers = request(base + row["preview_url"])
                downloaded, download_headers = request(base + row["download_url"])
                saved, _, _ = manager.artifact_content(run_id, row["artifact_id"])
                assert preview == downloaded == saved, path
                assert preview_headers["Content-Type"].startswith(row["media_type"]), path
                assert download_headers["Content-Disposition"].startswith("attachment;"), path
                if row["kind"] == "image":
                    assert preview.lstrip().startswith(b"<svg"), path
                elif row["kind"] == "markdown":
                    assert b"#" in preview, path

            print(f"通过：运行 {run_id} 的文本、SVG 图片和 CSV 均已预览并下载，来源步骤已关联。")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
