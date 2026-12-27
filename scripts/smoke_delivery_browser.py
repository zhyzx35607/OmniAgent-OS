#!/usr/bin/env python3
"""用真实浏览器预览、编辑并下载两个无密钥示例的交付包。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import zipfile
from pathlib import Path

from smoke_task_output_browser import chromium_executable
from smoke_workflow_forms import get_json, start_server

ROOT = Path(__file__).resolve().parents[1]


def read_package(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None, f"ZIP 校验失败：{path.name}"
        names = archive.namelist()
        assert len(names) == len(set(names)), f"ZIP 包含重复路径：{path.name}"
        return {name: archive.read(name) for name in names}


def verify_run(page, expect, base: str, output_dir: Path, kind: str, run: dict) -> dict:
    label = {"text": "文本", "image": "图片"}[kind]
    expected_paths = run["selected_paths"]
    expected_entries = set(run["zip_entries"])
    cli = read_package(output_dir / run["exports"]["cli"])
    http = read_package(output_dir / run["exports"]["http"])
    assert set(cli) == set(http) == expected_entries, f"{label}示例 ZIP 路径不一致"
    for path in expected_paths:
        assert cli[path] == http[path], f"CLI 与 HTTP 成果字节不一致：{path}"
        assert hashlib.sha256(cli[path]).hexdigest() == run["sha256"][path]

    detail = get_json(base + f"/api/runs/{run['run_id']}")
    artifacts = {item["path"]: item for item in detail["artifacts"]}
    assert detail["status"] == "completed"
    assert [artifacts[path]["artifact_id"] for path in expected_paths] == run["artifact_ids"]
    page.goto(base + run["page"], wait_until="domcontentloaded")
    expect(page.locator("#artifact-count")).to_have_text(str(len(artifacts)))
    expect(page.locator("#delivery-form")).to_be_visible()

    kinds = {item["kind"] for item in artifacts.values()}
    for artifact_kind in kinds:
        page.locator("#artifact-filter").select_option(artifact_kind)
        expect(page.locator(".artifact-item")).to_have_count(
            sum(item["kind"] == artifact_kind for item in artifacts.values())
        )
    page.locator("#artifact-filter").select_option("all")

    for path in expected_paths:
        checkbox = page.get_by_role("checkbox", name=f"选择交付成果：{path}", exact=True)
        card = page.locator(".artifact-item").filter(has=checkbox)
        expect(card.locator(".artifact-source")).to_have_text(path)
        source_step = (
            artifacts[path].get("source_step_name")
            or artifacts[path].get("source_step")
            or "未记录"
        )
        expect(card.locator(".artifact-provenance")).to_have_text(
            f"来源步骤：{source_step} · 归属运行编号：{run['run_id']}"
        )
        if artifacts[path]["kind"] == "image":
            expect(card.locator(".artifact-preview img")).to_be_visible()
            page.wait_for_function(
                """path => [...document.querySelectorAll('.artifact-preview img')]
                    .some(image => image.alt === path && image.complete
                        && image.naturalWidth > 0)""",
                arg=path,
            )
        else:
            preview = card.locator(".preview-content")
            expect(preview).to_be_visible()
            assert preview.text_content() == cli[path].decode("utf-8"), f"文本预览不一致：{path}"
        with page.expect_download() as download_info:
            card.get_by_role("link", name="下载文件").click()
        download = download_info.value
        assert download.suggested_filename == Path(path).name
        direct_path = output_dir / f"{label}直接下载-{Path(path).name}"
        download.save_as(direct_path)
        assert download.failure() is None
        assert direct_path.read_bytes() == cli[path], f"直接下载内容不一致：{path}"

    page.locator("#delivery-select-all").click()
    expect(page.locator(".artifact-select input:checked")).to_have_count(len(artifacts))
    page.locator("#delivery-clear-selection").click()
    expect(page.locator(".artifact-select input:checked")).to_have_count(0)
    expect(page.locator("#delivery-submit")).to_be_disabled()
    for path in expected_paths:
        page.get_by_role("checkbox", name=f"选择交付成果：{path}", exact=True).check()
    for path in run["excluded_paths"]:
        expect(page.get_by_role(
            "checkbox", name=f"选择交付成果：{path}", exact=True
        )).not_to_be_checked()

    package_name = f"网页{run['package_name']}"
    note = f"网页编辑核验：{run['note']} 已确认目录和文件内容。"
    page.locator("#delivery-package-name").fill(package_name)
    page.locator("#delivery-note").fill(note)
    expect(page.locator("#delivery-file-list li")).to_have_count(len(expected_entries))
    preview_entries = page.locator("#delivery-file-list li").all_text_contents()
    assert set(preview_entries) == expected_entries, f"{label}示例包内文件预览不一致"
    expect(page.locator("#delivery-submit")).to_be_enabled()

    with page.expect_download() as download_info:
        page.locator("#delivery-submit").click()
    download = download_info.value
    assert download.suggested_filename == f"{package_name}.zip"
    bundle_path = output_dir / f"{label}交付包-网页.zip"
    download.save_as(bundle_path)
    assert download.failure() is None, f"{label}示例浏览器下载失败"
    expect(page.locator("#delivery-message")).to_contain_text("已下载")

    browser_bundle = read_package(bundle_path)
    assert set(browser_bundle) == expected_entries
    for path in expected_paths:
        assert browser_bundle[path] == cli[path] == http[path], f"网页成果字节不一致：{path}"
    delivery_note = browser_bundle["交付说明.md"].decode("utf-8")
    assert package_name in delivery_note and note in delivery_note
    manifest = browser_bundle["文件清单.md"].decode("utf-8")
    assert manifest.startswith("# 文件清单")
    assert all(path in manifest for path in expected_paths)
    assert all(path not in browser_bundle for path in run["excluded_paths"])

    screenshot = output_dir / f"{label}交付流程-网页.png"
    page.locator("#artifact-gallery").screenshot(path=str(screenshot), animations="disabled")
    return {
        "run_id": run["run_id"],
        "preview_verified": True,
        "type_filter_verified": True,
        "direct_download_verified": True,
        "selection_verified": True,
        "package_name": package_name,
        "note": note,
        "selected_paths": expected_paths,
        "zip_entries": list(browser_bundle),
        "sha256": {
            path: hashlib.sha256(browser_bundle[path]).hexdigest() for path in expected_paths
        },
        "matches_cli_and_http": True,
        "download_filename": download.suggested_filename,
        "export": bundle_path.name,
        "screenshot": screenshot.name,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir", type=Path, default=Path(".smoke/delivery-bundles"),
        help="无密钥示例的产出目录（含 verification.json）",
    )
    args = parser.parse_args()
    output_dir = args.output_dir.resolve()
    verification = output_dir / "verification.json"
    if not verification.is_file():
        parser.error(f"未找到运行验证记录：{verification}。请先运行交付包示例验证脚本。")
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "浏览器验证需要 Playwright。请安装 `.[dev,browser]`，并通过 "
            "PLAYWRIGHT_BROWSERS_PATH 或 PLAYWRIGHT_CHROMIUM_EXECUTABLE 指定缓存 Chromium。"
            "脚本不会下载或安装浏览器。"
        ) from error

    runs = json.loads(verification.read_text(encoding="utf-8"))
    assert runs["provider"] == "local-text" and runs["requires_api_key"] is False
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for key in ("OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        environment.pop(key, None)

    report_path = output_dir / "browser-verification.json"
    report_path.unlink(missing_ok=True)
    server, base = start_server(output_dir / runs["data_dir"], environment)
    try:
        with sync_playwright() as playwright:
            executable = chromium_executable(playwright)
            browser = playwright.chromium.launch(executable_path=str(executable))
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page.set_default_timeout(15000)
                page_errors = []
                console_errors = []
                http_5xx = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on(
                    "console",
                    lambda message: console_errors.append(message.text)
                    if message.type == "error" else None,
                )
                page.on(
                    "response",
                    lambda response: http_5xx.append(
                        {"status": response.status, "url": response.url}
                    ) if 500 <= response.status < 600 else None,
                )
                results = {
                    kind: verify_run(page, expect, base, output_dir, kind, runs[kind])
                    for kind in ("text", "image")
                }
                assert not page_errors, f"页面脚本报错：{page_errors}"
                assert not console_errors, f"浏览器控制台报错：{console_errors}"
                assert not http_5xx, f"HTTP 5xx 响应：{http_5xx}"
                report = {
                    "browser": "chromium",
                    "chromium_executable": str(executable),
                    "requires_api_key": False,
                    "page_errors": page_errors,
                    "console_errors": console_errors,
                    "http_5xx": http_5xx,
                    **results,
                }
                report_path.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
    print(f"浏览器验证通过：文本与图片均完成预览、选择、中文编辑和实际下载；记录见 {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
