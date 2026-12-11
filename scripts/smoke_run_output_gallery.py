"""通过正式 CLI 和浏览器验证真实工作流的运行成果页面。"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "delivery_bundles" / "image"


def request(url: str, payload: dict | None = None) -> tuple[bytes, dict[str, str]]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers), timeout=30) as response:
        return response.read(), dict(response.headers.items())


def display_kind(artifact: dict) -> str:
    kind = artifact["kind"]
    if kind in {"markdown", "image", "csv"}:
        return kind
    media_type = artifact["media_type"].split(";", 1)[0].lower()
    if kind == "text" or media_type.startswith("text/"):
        return "text"
    return "other"


def available_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def start_cli(data_dir: Path, port: int) -> subprocess.Popen[bytes]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omniagent.folder_tasks",
            "web",
            "--data-dir",
            str(data_dir),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def wait_for_server(process: subprocess.Popen[bytes], base: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"正式 CLI 服务提前退出，退出码：{process.returncode}")
        try:
            request(f"{base}/folder-tasks")
            return
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    raise AssertionError("正式 CLI 服务未能在 30 秒内启动。")


def verify_gallery_in_browser(
    base: str, run_id: str, artifacts: dict[str, dict], directory: Path
) -> None:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "界面验证需要 Playwright 和 Chromium，请在临时虚拟环境安装 `.[browser]`，"
            "并设置 PLAYWRIGHT_BROWSERS_PATH=.tmp/playwright-browsers 后安装 Chromium。"
        ) from error

    expected_names = set(artifacts)
    expected_by_kind = {
        kind: {path for path, item in artifacts.items() if display_kind(item) == kind}
        for kind in ("markdown", "image", "csv", "text", "other")
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(accept_downloads=True)
            page_errors: list[str] = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))

            page.goto(f"{base}/folder-tasks?run_id={run_id}")
            step_group = page.locator(".artifact-step-group")
            expect(step_group).to_have_count(1)
            expect(step_group).to_have_attribute("data-source-step", "CSV 本地汇总")
            expect(step_group.locator(".artifact-step-heading")).to_have_text("CSV 本地汇总")
            detail_cards = page.locator(".artifact-item")
            expect(detail_cards).to_have_count(len(artifacts) + 1)
            missing_card = page.locator(".artifact-missing")
            expect(missing_card).to_have_count(1)
            expect(missing_card).to_contain_text("smoke-missing.txt")
            expect(missing_card).to_contain_text("未生成")
            expect(missing_card.locator(".download-link")).to_have_count(0)
            expect(missing_card.locator(".artifact-preview")).to_have_count(0)

            for path, artifact in artifacts.items():
                card = detail_cards.filter(has_text=path)
                expect(card).to_have_count(1)
                expect(card.locator(".artifact-source")).to_have_text(path)
                if display_kind(artifact) == "csv":
                    preview = card.locator(".artifact-csv-table")
                    expect(preview).to_be_visible()
                    expect(preview.locator("tbody tr")).to_have_count(4)
                elif display_kind(artifact) == "image":
                    image = card.locator(".artifact-preview img")
                    expect(image).to_be_visible()
                    page.wait_for_function(
                        "image => image.complete && image.naturalWidth > 0",
                        arg=image.element_handle(),
                    )
                elif display_kind(artifact) in {"markdown", "text"}:
                    expect(card.locator(".artifact-preview pre")).to_be_visible()

                with page.expect_download() as download_info:
                    card.locator(".download-link").click()
                download = download_info.value
                assert download.suggested_filename == Path(path).name
                downloaded = directory / f"detail-{Path(path).name}"
                download.save_as(downloaded)
                expected = request(base + artifact["download_url"])[0]
                assert downloaded.read_bytes() == expected, path

            page.goto(f"{base}/folder-tasks?run_id={run_id}")
            detail_link = page.get_by_role("link", name=re.compile("查看运行成果"))
            expect(detail_link).to_be_visible()
            expect(detail_link).to_have_attribute(
                "href", f"/run-artifacts?run_id={run_id}"
            )
            detail_link.click()
            expect(page).to_have_url(re.compile(r"/run-artifacts\?run_id=" + re.escape(run_id)))
            expect(page.locator("#artifact-run-subtitle")).to_contain_text(run_id)
            cards = page.locator(".artifact-card:visible")
            expect(cards).to_have_count(len(artifacts))

            step_filter = page.locator("#artifact-step-filter")
            type_filter = page.locator("#artifact-type-filter")
            source_steps = {item["source_step"] for item in artifacts.values()}
            assert len(source_steps) == 1, source_steps
            source_step = next(iter(source_steps))
            step_filter.select_option(label=source_step)
            expect(cards).to_have_count(len(artifacts))

            for kind, paths in expected_by_kind.items():
                if not paths:
                    continue
                type_filter.select_option(kind)
                expect(cards).to_have_count(len(paths))
                visible_names = set(
                    page.locator(".artifact-filename:visible").all_text_contents()
                )
                assert visible_names == paths, (kind, visible_names, paths)
            type_filter.select_option("")
            step_filter.select_option("")

            for path, artifact in artifacts.items():
                card = page.locator(".artifact-card").filter(has_text=path)
                expect(card).to_have_count(1)
                expect(card.locator(".artifact-metadata")).to_contain_text(source_step)
                expect(card.locator(".artifact-metadata")).to_contain_text("文件大小")
                expect(card.locator(".artifact-metadata")).to_contain_text("生成时间")

                card.locator(".artifact-preview-toggle").click()
                preview = card.locator(".artifact-preview")
                expect(preview).to_be_visible()
                if display_kind(artifact) in {"markdown", "csv", "text"}:
                    preview_text = card.locator(".artifact-preview-text")
                    expected_text = request(base + artifact["preview_url"])[0].decode("utf-8")
                    expect(preview_text).to_have_text(expected_text)
                elif display_kind(artifact) == "image":
                    image = card.locator(".artifact-preview-image")
                    expect(image).to_be_visible()
                    page.wait_for_function(
                        "image => image.complete && image.naturalWidth > 0",
                        arg=image.element_handle(),
                    )
                else:
                    raise AssertionError(f"工作流产生了未支持预览的文件类型：{path}")

                with page.expect_download() as download_info:
                    card.locator(".artifact-download-link").click()
                download = download_info.value
                assert download.suggested_filename == Path(path).name
                downloaded = directory / f"browser-{Path(path).name}"
                download.save_as(downloaded)
                expected = request(base + artifact["download_url"])[0]
                assert downloaded.read_bytes() == expected, path

            with page.expect_download() as download_info:
                page.locator("#artifact-download-all").click()
            packet_download = download_info.value
            assert packet_download.suggested_filename.endswith(".zip")
            packet_path = directory / "browser-run-artifacts.zip"
            packet_download.save_as(packet_path)
            with zipfile.ZipFile(packet_path) as archive:
                assert set(archive.namelist()) == {"README_成果说明.md", *expected_names}
                for path, artifact in artifacts.items():
                    assert archive.read(path) == request(base + artifact["download_url"])[0]

            source_link = page.locator(".artifact-source-link").first
            source_link.click()
            expect(page).to_have_url(re.compile(r"/folder-tasks\?run_id=.*#step="))
            assert page.evaluate(
                "new URLSearchParams(location.hash.slice(1)).get('step')"
            ) == source_step
            target_group = page.locator(
                f'.artifact-step-group[data-source-step="{source_step}"]'
            )
            expect(target_group).to_be_visible()
            assert not page_errors, f"页面脚本报错：{page_errors}"
        finally:
            browser.close()


def run_smoke(directory: Path) -> str:
    port = available_port()
    base = f"http://127.0.0.1:{port}"
    process = start_cli(directory / "cli-data", port)
    try:
        wait_for_server(process, base)
        attachments = [
            {
                "path": path.name,
                "media_type": "text/csv",
                "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
            }
            for path in sorted(FIXTURES.glob("*.csv"))
        ]
        created, _ = request(
            f"{base}/api/runs",
            {
                "instruction": "合并 CSV 并生成运行摘要、数值图和合并表格。",
                "attachments": attachments,
                "execution": "local",
                "declared_artifacts": [
                    {
                        "path": "smoke-missing.txt",
                        "display_name": "预期中的可选文件",
                        "source_step": "CSV 本地汇总",
                        "source_step_name": "CSV 本地汇总",
                    }
                ],
            },
        )
        run_id = json.loads(created)["run_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            raw, _ = request(f"{base}/api/runs/{run_id}")
            detail = json.loads(raw)
            if detail["status"] in {"completed", "failed"}:
                break
            time.sleep(0.1)
        assert detail["status"] == "completed", detail

        artifacts = {
            item["path"]: item
            for item in detail["artifacts"]
            if item.get("status") != "missing"
        }
        missing_artifacts = [
            item for item in detail["artifacts"] if item.get("status") == "missing"
        ]
        assert len(missing_artifacts) == 1, missing_artifacts
        assert missing_artifacts[0]["path"] == "smoke-missing.txt"
        assert set(artifacts) == {"summary.md", "chart.svg", "chart.png", "combined.csv"}
        assert {item["kind"] for item in artifacts.values()} == {"markdown", "image", "csv"}
        assert {item["source_step"] for item in artifacts.values()} == {"CSV 本地汇总"}
        for path, artifact in artifacts.items():
            assert artifact["size"] > 0, path
            assert artifact["generated_at"], path
            preview, preview_headers = request(base + artifact["preview_url"])
            downloaded, download_headers = request(base + artifact["download_url"])
            assert preview == downloaded, path
            assert preview_headers["Content-Type"].startswith(artifact["media_type"]), path
            assert download_headers["Content-Disposition"].startswith("attachment;"), path
            if path == "chart.svg":
                assert preview.lstrip().startswith(b"<svg"), path
            elif path == "chart.png":
                assert preview.startswith(b"\x89PNG\r\n\x1a\n"), path
            elif artifact["kind"] == "markdown":
                assert b"#" in preview, path
            elif artifact["kind"] == "csv":
                rows = list(csv.reader(io.StringIO(preview.decode("utf-8"))))
                assert len(rows) > 1, path

        verify_gallery_in_browser(base, run_id, artifacts, directory)
        return run_id
    finally:
        process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def main() -> int:
    smoke_root = ROOT / ".smoke"
    smoke_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="run-artifacts-", dir=smoke_root) as directory:
        run_id = run_smoke(Path(directory))
    print(
        f"通过：真实 CLI 运行 {run_id} 的成果页筛选、预览、单文件和 ZIP 下载，"
        "以及来源步骤回链均已验证。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
