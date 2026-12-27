"""通过正式 CLI 与缓存 Chromium 验证真实本地任务的产物浏览、下载和异常状态。"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from pathlib import Path
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SOURCE_STEP = "CSV 本地汇总"
MISSING_REASON = "文件已移走或无法读取"


class ChineseArgumentParser(argparse.ArgumentParser):
    def format_help(self) -> str:
        return super().format_help().replace("usage:", "用法：", 1)

    def format_usage(self) -> str:
        return super().format_usage().replace("usage:", "用法：", 1)

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(2, f"参数错误：{message}\n")


def request(base: str, path: str, payload: dict | None = None) -> tuple[bytes, dict]:
    from smoke_run_output_gallery import request as gallery_request

    return gallery_request(base + path, payload)


def json_request(base: str, path: str, payload: dict | None = None) -> dict:
    content, headers = request(base, path, payload)
    assert "application/json" in headers["Content-Type"], f"接口未返回 JSON：{headers}"
    return json.loads(content)


def save_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def wait_for_run(base: str, run_id: str, expected: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run = json_request(base, f"/api/runs/{run_id}")
        if run["status"] in {"completed", "failed", "cancelled"}:
            assert run["status"] == expected, f"任务状态不符合预期：{run}"
            assert run["execution"] == "local", f"任务并非真实本地执行：{run}"
            return run
        time.sleep(0.1)
    raise AssertionError(f"任务 {run_id} 未在 30 秒内完成。")


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def start_server(directory: Path, report: dict) -> tuple[subprocess.Popen, str]:
    from smoke_run_output_gallery import wait_for_server

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(ROOT / "src"), environment.get("PYTHONPATH")))
    )
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    for name in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "OMNIAGENT_API_KEY",
    ):
        environment.pop(name, None)
    command = [
        sys.executable, "-u", "-m", "omniagent.cli", "folder-tasks", "web",
        "--host", "127.0.0.1", "--port", "0", "--data-dir", str(directory / "data"),
    ]
    report["cli_command"] = command
    log_path = directory / "server.log"
    with log_path.open("wb") as log_file:
        process = subprocess.Popen(
            command, cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT
        )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            content = log_path.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"http://127\.0\.0\.1:\d+/folder-tasks", content)
            if match:
                base = match.group().removesuffix("/folder-tasks")
                wait_for_server(process, base)
                report["base_url"] = base
                return process, base
            if process.poll() is not None:
                raise AssertionError(f"正式 CLI 提前退出，退出码 {process.returncode}：{content}")
            time.sleep(0.1)
        raise AssertionError(f"正式 CLI 未在 30 秒内启动，请检查：{log_path}")
    except BaseException:
        stop_server(process)
        raise


def chromium_executable(playwright) -> Path:
    override = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if override:
        executable = Path(override).expanduser().resolve()
        assert executable.is_file(), f"指定的 Chromium 不存在：{executable}"
        return executable
    executable = Path(playwright.chromium.executable_path)
    if executable.is_file():
        return executable
    cache = Path(
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / ".cache" / "ms-playwright"
    ).expanduser()
    candidates = sorted(cache.glob("chromium-*/chrome-linux*/chrome"), reverse=True)
    if candidates:
        return candidates[0]
    raise AssertionError(
        "未找到缓存 Chromium；请设置 PLAYWRIGHT_BROWSERS_PATH 或 "
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE。脚本不会下载或安装浏览器。"
    )


def verify_browser(base: str, run: dict, empty_run: dict, directory: Path, report: dict) -> None:
    from playwright.sync_api import expect, sync_playwright
    from smoke_run_output_gallery import display_kind

    run_id = run["run_id"]
    artifacts = {item["path"]: item for item in run["artifacts"]}
    assert set(artifacts) == {"summary.md", "combined.csv", "chart.png", "chart.svg"}, artifacts
    declared_paths = {item["path"] for item in run["declared_artifacts"]}
    assert declared_paths == {"chart.svg"}, "必须同时验证已声明与未声明的真实登记产物。"
    contents = {}
    for name, artifact in artifacts.items():
        content, headers = request(base, artifact["download_url"])
        assert headers["Content-Disposition"].startswith("attachment;"), headers
        assert artifact["size"] == len(content) > 0, artifact
        assert artifact["generated_at"] and artifact["source_step"] == SOURCE_STEP, artifact
        assert request(base, artifact["preview_url"])[0] == content, name
        blob = directory / "data" / "runs" / run_id / "artifacts" / f"{artifact['id']}.blob"
        assert blob.read_bytes() == content, f"接口改变了原始产物字节：{name}"
        contents[name] = content
    assert contents["chart.png"].startswith(PNG_SIGNATURE), "PNG 不包含原始文件签名。"
    summary = contents["summary.md"].decode("utf-8")
    for text in ("CSV 合并摘要", "合并文件数：2", "合并总行数：4", "数量", "金额"):
        assert text in summary, f"中文摘要缺少预期内容：{text}"
    report["checks"].append("真实本地 CSV 执行、中文摘要和全部产物原始字节")

    def verify_packet(path: Path, expected: dict[str, bytes]) -> None:
        with zipfile.ZipFile(path) as archive:
            assert set(archive.namelist()) == {"README_成果说明.md", *expected}, archive.namelist()
            assert run_id in archive.read("README_成果说明.md").decode("utf-8")
            for name, content in expected.items():
                assert archive.read(name) == content, f"ZIP 内产物字节不一致：{name}"

    with sync_playwright() as playwright:
        executable = chromium_executable(playwright)
        report["chromium_executable"] = str(executable)
        browser = playwright.chromium.launch(executable_path=str(executable))
        page = None
        try:
            context = browser.new_context(
                accept_downloads=True, viewport={"width": 1440, "height": 1000}
            )
            page = context.new_page()
            page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
            page.on(
                "console",
                lambda message: report["console_errors"].append(message.text)
                if message.type == "error" else None,
            )
            page.on(
                "response",
                lambda response: report["http_5xx"].append(
                    {"status": response.status, "url": response.url}
                ) if response.status >= 500 else None,
            )

            def open_from_list(target_id: str) -> None:
                with page.expect_response(
                    lambda response: response.url == f"{base}/api/runs"
                    and response.request.method == "GET",
                    timeout=30_000,
                ) as runs_response:
                    page.goto(
                        f"{base}/workflow-schedules#workflow-runs",
                        wait_until="domcontentloaded",
                    )
                payload = runs_response.value.json()
                assert any(item.get("run_id") == target_id for item in payload["runs"]), (
                    f"运行列表 API 未返回目标运行：{target_id}"
                )
                card = page.locator(".workflow-run-card").filter(has_text=target_id)
                expect(card).to_have_count(1, timeout=10_000)
                card.get_by_role("link", name="查看运行详情").click()
                expect(page).to_have_url(
                    re.compile(r"/folder-tasks\?run_id=" + re.escape(target_id) + r"(?:&|$)")
                )
                expect(page.locator("#execution-badge")).to_be_visible()
                expect(page.locator("#execution-badge")).to_contain_text("本地")

            def download_file(card, selector: str, name: str, prefix: str) -> None:
                with page.expect_download() as download_info:
                    card.locator(selector).click()
                download = download_info.value
                assert download.suggested_filename == name, download.suggested_filename
                destination = directory / f"{prefix}-{name}"
                download.save_as(destination)
                assert destination.read_bytes() == contents[name], f"下载字节不一致：{name}"

            def verify_detail(available: dict[str, dict], prefix: str) -> None:
                expect(page.locator("#run-state")).to_contain_text("已完成")
                expect(page.locator(".artifact-step-group")).to_have_count(1)
                expect(page.locator(".artifact-step-heading")).to_have_text(SOURCE_STEP)
                for name, artifact in available.items():
                    card = page.locator(".artifact-item").filter(has_text=name)
                    expect(card).to_have_count(1)
                    expect(card.locator(".artifact-source")).to_have_text(name)
                    kind = display_kind(artifact)
                    if kind == "csv":
                        expect(card.locator(".artifact-csv-table tbody tr")).to_have_count(4)
                        expect(card).to_contain_text("华北")
                        expect(card).to_contain_text("西南")
                    elif kind == "image":
                        image = card.locator(".artifact-preview img")
                        expect(image).to_be_visible()
                        page.wait_for_function(
                            "image => image.complete && image.naturalWidth > 0",
                            arg=image.element_handle(),
                        )
                    else:
                        expect(card.locator(".artifact-preview pre")).to_have_text(
                            contents[name].decode("utf-8")
                        )
                    download_file(card, ".download-link", name, prefix)

            def verify_gallery(available: dict[str, dict], prefix: str) -> None:
                expect(page.locator("#artifact-run-subtitle")).to_contain_text(run_id)
                for name, artifact in available.items():
                    card = page.locator(".artifact-card").filter(has_text=name)
                    expect(card.locator(".artifact-filename")).to_have_text(name)
                    expect(card.locator(".artifact-metadata")).to_contain_text(SOURCE_STEP)
                    expect(card.locator(".artifact-metadata")).to_contain_text("文件大小")
                    expect(card.locator(".artifact-metadata")).to_contain_text("生成时间")
                    card.locator(".artifact-preview-toggle").click()
                    if display_kind(artifact) == "image":
                        image = card.locator(".artifact-preview-image")
                        expect(image).to_be_visible()
                        page.wait_for_function(
                            "image => image.complete && image.naturalWidth > 0",
                            arg=image.element_handle(),
                        )
                    else:
                        expect(card.locator(".artifact-preview-text")).to_have_text(
                            contents[name].decode("utf-8")
                        )
                    download_file(card, ".artifact-download-link", name, prefix)
                with page.expect_download() as download_info:
                    page.locator("#artifact-download-all").click()
                packet = directory / f"{prefix}-all.zip"
                download_info.value.save_as(packet)
                verify_packet(packet, {name: contents[name] for name in available})

            def verify_missing(name: str, selector: str, download: str, preview: str) -> None:
                card = page.locator(selector).filter(has_text=name)
                expect(card).to_have_count(1)
                expect(card).to_contain_text(name)
                expect(card).to_contain_text(MISSING_REASON)
                expect(card.locator(download)).to_have_count(0)
                expect(card.locator(preview)).to_have_count(0)

            open_from_list(run_id)
            expect(page.locator(".artifact-item")).to_have_count(4)
            verify_detail(artifacts, "detail")
            page.screenshot(path=str(directory / "task-detail.png"), full_page=True)
            report["checks"].append("从真实运行列表点击详情，中文预览与逐文件下载字节一致")

            page.get_by_role("link", name=re.compile("查看运行成果")).click()
            expect(page).to_have_url(f"{base}/run-artifacts?run_id={run_id}")
            expect(page.locator(".artifact-card")).to_have_count(4)
            page.locator("#artifact-step-filter").select_option(label=SOURCE_STEP)
            for kind, count in (("markdown", 1), ("image", 2), ("csv", 1)):
                page.locator("#artifact-type-filter").select_option(kind)
                expect(page.locator(".artifact-card:visible")).to_have_count(count)
            page.locator("#artifact-type-filter").select_option("")
            page.locator("#artifact-step-filter").select_option("")
            verify_gallery(artifacts, "gallery")
            page.screenshot(path=str(directory / "output-browser.png"), full_page=True)
            page.locator(".artifact-source-link").first.click()
            expect(page).to_have_url(re.compile(r"/folder-tasks\?run_id=.*#step="))
            assert page.evaluate(
                "new URLSearchParams(location.hash.slice(1)).get('step')"
            ) == SOURCE_STEP, "来源步骤回链没有携带真实步骤。"
            group = page.locator(".artifact-step-group")
            expect(group).to_be_visible()
            expect(group).to_have_attribute("data-source-step", SOURCE_STEP)
            report["checks"].append("旧成果页筛选、预览、逐文件下载、ZIP 字节与来源步骤回链")

            missing_names = {"chart.png", "chart.svg"}
            for name in sorted(missing_names):
                missing = artifacts[name]
                blob = directory / "data" / "runs" / run_id / "artifacts" / f"{missing['id']}.blob"
                blob.replace(directory / f"removed-{name}")
            refreshed = json_request(base, f"/api/runs/{run_id}")
            save_json(directory / "run-after-removal.json", refreshed)
            assert refreshed["status"] == "completed", refreshed
            missing_rows = [item for item in refreshed["artifacts"] if item["status"] == "missing"]
            assert len(missing_rows) == len(missing_names), refreshed
            assert {item["path"] for item in missing_rows} == missing_names, refreshed
            for missing_row in missing_rows:
                missing = artifacts[missing_row["path"]]
                for field in ("id", "path", "size", "source_step", "generated_at", "media_type"):
                    assert missing_row[field] == missing[field], (field, missing_row, missing)
                assert missing_row["missing_reason"] == MISSING_REASON, missing_row
                assert not {"preview_url", "download_url"}.intersection(missing_row), missing_row
                for route in ("preview_url", "download_url"):
                    try:
                        request(base, missing[route])
                    except HTTPError as error:
                        assert error.code == 404, f"文件移走后应返回 404：{error}"
                    else:
                        raise AssertionError(f"文件移走后接口仍可读取：{route}")
            report["missing_cases"] = [
                {"path": name, "declared": name in declared_paths}
                for name in sorted(missing_names)
            ]
            remaining = {
                name: artifact for name, artifact in artifacts.items() if name not in missing_names
            }
            open_from_list(run_id)
            expect(page.locator(".artifact-item")).to_have_count(4)
            expect(page.locator(".artifact-missing")).to_have_count(2)
            for name in sorted(missing_names):
                verify_missing(name, ".artifact-missing", ".download-link", ".artifact-preview")
            verify_detail(remaining, "missing-detail")
            page.screenshot(path=str(directory / "missing-detail.png"), full_page=True)
            page.get_by_role("link", name=re.compile("查看运行成果")).click()
            expect(page.locator(".artifact-card")).to_have_count(4)
            expect(page.locator(".artifact-missing")).to_have_count(2)
            for name in sorted(missing_names):
                verify_missing(
                    name, ".artifact-missing", ".artifact-download-link", ".artifact-preview-toggle"
                )
            verify_gallery(remaining, "missing-gallery")
            page.screenshot(path=str(directory / "missing-output.png"), full_page=True)
            assert json_request(base, f"/api/runs/{run_id}")["status"] == "completed"
            report["checks"].append(
                "移走已声明及未声明登记文件后中文提示、元数据保留、任务完成与其余产物可用"
            )

            for name, artifact in remaining.items():
                blob = directory / "data" / "runs" / run_id / "artifacts" / f"{artifact['id']}.blob"
                blob.replace(directory / f"removed-{name}")
            all_missing = json_request(base, f"/api/runs/{run_id}")
            save_json(directory / "run-after-all-removal.json", all_missing)
            assert all_missing["status"] == "completed", all_missing
            missing_artifacts = all_missing["artifacts"]
            assert {item["path"] for item in missing_artifacts} == set(artifacts), all_missing
            assert all(item["status"] == "missing" for item in missing_artifacts), all_missing
            open_from_list(run_id)
            expect(page.locator("#run-state")).to_contain_text("已完成")
            expect(page.locator(".artifact-item")).to_have_count(len(artifacts))
            expect(page.locator(".artifact-missing")).to_have_count(len(artifacts))
            for name in sorted(artifacts):
                verify_missing(name, ".artifact-missing", ".download-link", ".artifact-preview")
            output_link = page.get_by_role("link", name=re.compile("查看运行成果"))
            expect(output_link).to_be_visible()
            expect(output_link).to_have_attribute("href", f"/run-artifacts?run_id={run_id}")
            page.screenshot(path=str(directory / "all-missing-detail.png"), full_page=True)
            output_link.click()
            expect(page).to_have_url(f"{base}/run-artifacts?run_id={run_id}")
            expect(page.locator("#artifact-run-subtitle")).to_contain_text(run_id)
            expect(page.locator(".artifact-card")).to_have_count(len(artifacts))
            expect(page.locator(".artifact-missing")).to_have_count(len(artifacts))
            expect(page.locator("#artifacts-empty")).to_be_hidden()
            for name in sorted(artifacts):
                verify_missing(
                    name, ".artifact-missing", ".artifact-download-link", ".artifact-preview-toggle"
                )
            expect(page.locator("#artifact-download-all")).to_be_hidden()
            page.screenshot(path=str(directory / "all-missing-output.png"), full_page=True)
            report["checks"].append(
                "全部登记成果移走后仍可从任务详情进入成果页，缺失提示保留且无法逐文件或批量下载"
            )

            empty_id = empty_run["run_id"]
            assert empty_run["artifacts"] == [], empty_run
            open_from_list(empty_id)
            expect(page.locator("#artifact-empty")).to_be_visible()
            expect(page.locator(".artifact-item")).to_have_count(0)
            page.screenshot(path=str(directory / "empty-detail.png"), full_page=True)
            page.goto(f"{base}/run-artifacts?run_id={empty_id}")
            expect(page.locator("#artifacts-empty")).to_have_text("本次运行没有已声明或生成的成果。")
            expect(page.locator(".artifact-card")).to_have_count(0)
            expect(page.locator("#artifact-download-all")).to_be_hidden()
            expect(page.locator("#artifact-step-filter")).to_be_disabled()
            expect(page.locator("#artifact-type-filter")).to_be_disabled()
            page.screenshot(path=str(directory / "empty-output.png"), full_page=True)
            report["checks"].append("真实无产物任务的详情及旧成果页空状态")
            assert not report["console_errors"], f"浏览器控制台报错：{report['console_errors']}"
            assert not report["page_errors"], f"页面脚本报错：{report['page_errors']}"
            assert not report["http_5xx"], f"HTTP 5xx 响应：{report['http_5xx']}"
            report["checks"].append("控制台错误、页面脚本异常和 HTTP 5xx 分别为零")
        except BaseException:
            if page is not None:
                try:
                    page.screenshot(path=str(directory / "failure.png"), full_page=True)
                except Exception as error:
                    report["screenshot_error"] = str(error)
            raise
        finally:
            browser.close()


def main() -> int:
    parser = ChineseArgumentParser(description=__doc__, add_help=False)
    options = parser.add_argument_group("选项")
    options.add_argument("-h", "--help", action="help", help="显示帮助并退出。")
    options.add_argument(
        "--output-dir", "--evidence-dir", dest="output_dir", type=Path, metavar="目录",
        help="证据目录，必须位于 $TMPDIR 下；省略时自动创建临时目录。",
    )
    arguments = parser.parse_args()
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    directory = arguments.output_dir or Path(
        tempfile.mkdtemp(prefix="task-output-browser-", dir=temporary_root)
    )
    directory = directory.expanduser().resolve()
    if not directory.is_relative_to(temporary_root):
        parser.error(f"证据目录必须位于 $TMPDIR（{temporary_root}）下。")
    directory.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(temporary_root)
    tempfile.tempdir = str(temporary_root)
    sys.dont_write_bytecode = True
    report = {
        "status": "running", "output_dir": str(directory), "checks": [],
        "console_errors": [], "page_errors": [], "http_5xx": [],
    }
    process = None
    try:
        attachments = []
        for name, content in (
            ("north.csv", "地区,数量,金额\n华北,2,12.5\n华东,3,30\n"),
            ("south.csv", "地区,数量,金额\n华南,4,40\n西南,1,17.5\n"),
        ):
            source = directory / name
            source.write_text(content, encoding="utf-8")
            attachments.append({
                "path": name, "media_type": "text/csv",
                "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
            })
        process, base = start_server(directory, report)
        run = json_request(base, "/api/runs", {
            "instruction": "合并 CSV，生成中文摘要、图表和合并表格。",
            "execution": "local", "attachments": attachments,
            "declared_artifacts": [{
                "path": "chart.svg", "display_name": "chart.svg", "source_step": SOURCE_STEP,
            }],
        })
        run = wait_for_run(base, run["run_id"], "completed")
        report["run_id"] = run["run_id"]
        save_json(directory / "run-before-removal.json", run)
        empty_run = json_request(base, "/api/runs", {
            "instruction": "验证真实失败任务的无产物状态。",
            "execution": "local", "attachments": attachments[:1],
        })
        empty_run = wait_for_run(base, empty_run["run_id"], "failed")
        report["empty_run_id"] = empty_run["run_id"]
        save_json(directory / "empty-run.json", empty_run)
        verify_browser(base, run, empty_run, directory, report)
        report["status"] = "passed"
        print("通过：真实本地任务、中文预览、原始 PNG、逐文件和 ZIP 下载、来源回链及缺失与空状态。")
        print("控制台错误：0；页面脚本异常：0；HTTP 5xx：0。")
        return 0
    except Exception as error:
        report["status"] = "failed"
        report["error"] = str(error)
        report["traceback"] = traceback.format_exc()
        print(f"失败：产物浏览器冒烟验证未通过：{error}", file=sys.stderr)
        return 1
    finally:
        if process is not None:
            stop_server(process)
        report["screenshots"] = [str(path) for path in sorted(directory.glob("*.png"))
                                 if path.name != "removed-chart.png"]
        save_json(directory / "result.json", report)
        print(f"证据目录：{directory}")
        print(f"验证报告：{directory / 'result.json'}")


if __name__ == "__main__":
    raise SystemExit(main())
