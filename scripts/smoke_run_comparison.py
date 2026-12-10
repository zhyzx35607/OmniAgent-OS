"""运行同一 CSV 工作流两次，并从运行记录界面验证并排比较与跳转。"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "delivery_bundles" / "image" / "一月.csv"
sys.path.insert(0, str(ROOT / "src"))

from omniagent.folder_tasks.manager import FolderTaskManager  # noqa: E402
from omniagent.folder_tasks.webapp import FolderTaskHandler  # noqa: E402


def request(url: str, payload: dict | None = None) -> tuple[bytes, dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers), timeout=30) as response:
        return response.read(), dict(response.headers.items())


def start_run(base: str, source: bytes, companion: bytes) -> str:
    created, _ = request(f"{base}/api/runs", {
        "instruction": "合并 CSV 并生成运行摘要、数值图和合并表格。",
        "attachments": [
            {
                "path": name,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(content).decode("ascii"),
            }
            for name, content in ((FIXTURE.name, source), ("二月.csv", companion))
        ],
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
    return run_id


def open_comparison_from_history(base: str, left_id: str, right_id: str) -> None:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "界面验证需要 Playwright 与 Chromium：安装 `.[browser]`，再运行 "
            "`python -m playwright install chromium`。"
        ) from error

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
        )
        try:
            page = browser.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(f"{base}/folder-tasks")
            left_select = page.locator("#compare-left")
            right_select = page.locator("#compare-right")
            expect(left_select).to_be_visible()
            expect(right_select).to_be_visible()
            expect(left_select.locator(f'option[value="{left_id}"]')).to_have_count(1)
            expect(right_select.locator(f'option[value="{right_id}"]')).to_have_count(1)
            left_select.select_option(value=left_id)
            right_select.select_option(value=right_id)
            page.locator("#compare-selected").click()
            view = page.locator("#comparison-view")
            expect(view).to_be_visible()
            expect(view).to_contain_text(left_id)
            expect(view).to_contain_text(right_id)
            expect(view).to_contain_text("已完成")
            input_diff = view.locator(".comparison-differences").nth(0)
            output_diff = view.locator(".comparison-differences").nth(1)
            expect(input_diff).to_contain_text("内容已变化")
            expect(input_diff.locator(".comparison-diff")).to_be_visible()
            expect(output_diff).to_contain_text("输出差异")
            expect(output_diff.locator(".comparison-diff")).to_be_visible()

            # Verify text and image artifacts render in the browser comparison.
            text_previews = view.locator(".comparison-artifact-side pre")
            expect(text_previews.first).to_be_visible()
            assert text_previews.evaluate_all(
                "nodes => nodes.some(node => node.textContent.trim().length > 0)"
            ), "比较页没有显示文本产物预览"
            image_previews = view.locator(".comparison-artifact-side img")
            expect(image_previews.first).to_be_visible()
            for index in range(image_previews.count()):
                image = image_previews.nth(index)
                expect(image).to_be_visible()
                assert image.evaluate(
                    "element => element.complete && element.naturalWidth > 0"
                ), f"图片产物预览未加载：{image.get_attribute('alt')}"

            # The comparison links each side back to its run detail and exposes
            # artifact URLs that work for both preview and download.
            detail_links = view.locator('a[href*="run_id="]')
            hrefs = detail_links.evaluate_all("links => links.map(link => link.href)")
            assert any(f"run_id={left_id}" in href for href in hrefs), hrefs
            assert any(f"run_id={right_id}" in href for href in hrefs), hrefs
            artifact_links = view.locator('a[href*="/artifacts/"][href$="/download"]')
            artifact_hrefs = artifact_links.evaluate_all("links => links.map(link => link.href)")
            assert any("/artifacts/" in href for href in artifact_hrefs), artifact_hrefs
            with page.expect_download() as artifact_download:
                artifact_links.first.click()
            download = artifact_download.value
            assert download.suggested_filename, "产物链接没有触发下载"
            assert download.failure() is None, download.failure()

            first_detail = next(href for href in hrefs if f"run_id={left_id}" in href)
            detail_index = hrefs.index(first_detail)
            with page.expect_navigation():
                detail_links.nth(detail_index).click()
            expect(page.locator("#open-run-id")).to_have_value(left_id)
            expect(page.locator("#run-state")).to_contain_text("已完成")
            assert not page_errors, f"页面脚本报错：{page_errors}"
        finally:
            browser.close()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix=".run-comparison-", dir=ROOT) as directory:
        manager = FolderTaskManager(Path(directory))
        handler = type("SmokeHandler", (FolderTaskHandler,), {
            "manager": manager, "log_message": lambda *_args: None,
        })
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            original = FIXTURE.read_bytes()
            companion = "类别,金额\n视频,140\n".encode()
            left_id = start_run(base, original, companion)
            changed = original.rstrip() + "\n新增行,42\n".encode()
            right_id = start_run(base, changed, companion)

            runs_bytes, _ = request(f"{base}/api/result-comparisons/runs")
            listed = {item["run_id"] for item in json.loads(runs_bytes)["runs"]}
            assert {left_id, right_id} <= listed, listed
            created, _ = request(f"{base}/api/result-comparisons", {
                "left_run_id": left_id,
                "right_run_id": right_id,
            })
            comparison = json.loads(created)
            left, right = comparison["left"], comparison["right"]
            assert left["status"] == right["status"] == "completed"
            assert left["metrics"]["elapsed_seconds"] >= 0
            assert right["metrics"]["elapsed_seconds"] >= 0
            assert left["inputs"][0]["text"] != right["inputs"][0]["text"]
            assert left["summary"] != right["summary"]
            assert any(item["status"] == "changed" for item in comparison["input_diffs"])
            assert comparison["summary_status"] == "changed"
            assert comparison["summary_diff"]
            changed_artifacts = [
                item for item in comparison["artifacts"] if item["status"] == "changed"
            ]
            assert changed_artifacts, comparison["artifacts"]

            for artifact in comparison["artifacts"]:
                for side in (artifact["left"], artifact["right"]):
                    if side is None or side.get("missing"):
                        continue
                    for key in ("preview_url", "download_url"):
                        url = side.get(key)
                        if url:
                            body, _ = request(base + url)
                            assert body, (artifact["path"], key)

            open_comparison_from_history(base, left_id, right_id)
            print(f"通过：运行记录已并排比较 {left_id} 与 {right_id}，且详情和产物链接可用。")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
