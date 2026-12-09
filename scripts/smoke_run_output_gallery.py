"""运行真实本地 CSV 工作流，验证运行详情中的成果预览与下载。"""

from __future__ import annotations

import base64
import csv
import io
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

from omniagent.file_tasks.local_csv import GeneratedFile  # noqa: E402
from omniagent.folder_tasks.manager import FolderTaskManager  # noqa: E402
from omniagent.folder_tasks.webapp import FolderTaskHandler  # noqa: E402


def request(url: str, payload: dict | None = None) -> tuple[bytes, dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers), timeout=30) as response:
        return response.read(), dict(response.headers.items())


def display_kind(artifact: dict) -> str:
    if artifact["kind"] in {"markdown", "image", "csv"}:
        return artifact["kind"]
    media_type = artifact["media_type"].split(";", 1)[0].lower()
    path = artifact["path"].lower()
    text_extensions = (
        ".txt", ".text", ".json", ".xml", ".yaml", ".yml", ".log", ".py", ".js", ".css"
    )
    if artifact["kind"] == "text" or media_type.startswith("text/"):
        return "text"
    if path.endswith(text_extensions):
        return "text"
    return "other"


def verify_gallery_in_browser(base: str, run_id: str, artifacts: dict, directory: Path) -> None:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "界面验证需要 Playwright 和 Chromium，请安装 `.[browser]` 并运行 "
            "`python -m playwright install chromium`。"
        ) from error

    expected_names = set(artifacts)
    expected_counts = {
        kind: sum(display_kind(item) == kind for item in artifacts.values())
        for kind in ("markdown", "image", "csv", "text", "other")
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(accept_downloads=True)
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"{base}/folder-tasks?run_id={run_id}")
            expect(page.locator("#artifact-count")).to_have_text(str(len(artifacts)))
            filter_control = page.locator("#artifact-filter")

            for kind, expected_count in expected_counts.items():
                filter_control.select_option(kind)
                cards = page.locator(".artifact-item")
                expect(cards).to_have_count(expected_count)
                assert set(page.locator(".artifact-item-heading strong").all_text_contents()) == {
                    path for path, item in artifacts.items() if display_kind(item) == kind
                }

            filter_control.select_option("other")
            other_count = expected_counts["other"]
            expect(page.locator(".artifact-item")).to_have_count(other_count)
            if other_count == 0:
                expect(page.locator("#artifact-empty")).to_be_visible()
            filter_control.select_option("all")
            visible_names = set(page.locator(".artifact-item-heading strong").all_text_contents())
            assert visible_names == expected_names

            for path, artifact in artifacts.items():
                card = page.locator(".artifact-item").filter(has_text=path)
                expect(card).to_have_count(1)
                if display_kind(artifact) in {"markdown", "text"}:
                    preview = card.locator(".preview-content")
                    expect(preview).to_be_visible()
                    expected_text = request(base + artifact["preview_url"])[0].decode("utf-8")
                    assert preview.text_content() == expected_text, path
                elif artifact["kind"] == "image":
                    image = card.locator(".artifact-preview img")
                    expect(image).to_be_visible()
                    page.wait_for_function(
                        """name => [...document.querySelectorAll('.artifact-preview img')]
                            .some(image => image.alt === name && image.complete
                                && image.naturalWidth > 0)""",
                        arg=path,
                    )
                elif artifact["kind"] == "csv":
                    table = card.locator("table.artifact-csv-table")
                    expect(table).to_be_visible()
                    content = request(base + artifact["preview_url"])[0].decode("utf-8")
                    rows = list(csv.reader(io.StringIO(content)))
                    expected_rows = [row[:12] for row in rows[:31]]
                    actual_rows = table.locator("tr").evaluate_all(
                        "rows => rows.map(row => [...row.cells].map(cell => cell.textContent))"
                    )
                    assert actual_rows == expected_rows, path
                else:
                    raise AssertionError(f"未预期的产物类型：{artifact['kind']}（{path}）")

                with page.expect_download() as download_info:
                    card.get_by_role("link", name="下载文件").click()
                download = download_info.value
                assert download.suggested_filename == Path(path).name
                downloaded = directory / f"browser-{Path(path).name}"
                download.save_as(downloaded)
                expected = request(base + artifact["download_url"])[0]
                assert downloaded.read_bytes() == expected, path

            assert not page_errors, f"页面脚本报错：{page_errors}"
        finally:
            browser.close()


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
            workflow_artifacts = {item["path"]: item for item in detail["artifacts"]}
            assert set(workflow_artifacts) == {"summary.md", "chart.svg", "combined.csv"}
            assert {item["kind"] for item in workflow_artifacts.values()} == {
                "markdown", "image", "csv"
            }
            assert all(
                item["source_step"] == "CSV 本地汇总"
                for item in workflow_artifacts.values()
            )

            generated = [
                GeneratedFile(
                    item["path"],
                    item["media_type"],
                    manager.artifact_content(run_id, item["artifact_id"])[0],
                )
                for item in workflow_artifacts.values()
            ]
            text_content = json.dumps(
                {"run_id": run_id, "verified": True}, ensure_ascii=False, indent=2
            ).encode("utf-8")
            generated.append(GeneratedFile("smoke-metrics.json", "application/json", text_content))
            manager._store_file_artifacts(
                run_id, generated, source_step="浏览器冒烟附加产物"
            )
            raw, _ = request(f"{base}/api/runs/{run_id}")
            detail = json.loads(raw)
            artifacts = {item["path"]: item for item in detail["artifacts"]}
            assert set(artifacts) == {
                "summary.md", "chart.svg", "combined.csv", "smoke-metrics.json"
            }
            assert artifacts["smoke-metrics.json"]["kind"] == "other"
            assert artifacts["smoke-metrics.json"]["source_step"] == "浏览器冒烟附加产物"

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

            verify_gallery_in_browser(base, run_id, artifacts, Path(directory))

            print(
                f"通过：运行 {run_id} 的 Markdown、SVG、CSV 和 JSON 文本已验证筛选、预览和下载。"
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
