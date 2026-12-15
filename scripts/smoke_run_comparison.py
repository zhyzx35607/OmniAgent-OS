"""通过真实 CLI 和浏览器验证 CSV 比较、工作流最终结果与比较前后的数据只读性。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "delivery_bundles" / "image" / "一月.csv"
TEXT_TEMPLATE = ROOT / "examples" / "batch_workflow_runs" / "local-text-template.json"
HUMAN_TEMPLATE = ROOT / "examples" / "human_input" / "local-human-input-template.json"
LEFT_TEXT = "海滨图书馆周六开放阅读区。"
RIGHT_TEXT = "山城图书馆周日开放儿童阅读区，并新增中文绘本。"


def request(url: str, payload: dict | None = None) -> tuple[bytes, dict[str, str]]:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    try:
        with urlopen(Request(url, data=data, headers=headers), timeout=15) as response:
            return response.read(), dict(response.headers.items())
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{url} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {url}：{error.reason}") from error


def json_request(base: str, path: str, payload: dict | None = None) -> dict:
    body, _ = request(base + path, payload)
    return json.loads(body)


def save_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def stop_app(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def start_app(
    data_dir: Path, environment: dict[str, str], log_path: Path
) -> tuple[subprocess.Popen, str]:
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-m",
                "omniagent.cli",
                "folder-tasks",
                "web",
                "--host",
                "127.0.0.1",
                "--port",
                "0",
                "--data-dir",
                str(data_dir),
            ],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        output = log_path.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", output)
        if match and process.poll() is None:
            return process, f"http://127.0.0.1:{match.group(1)}"
        if process.poll() is not None:
            break
        time.sleep(0.05)
    stop_app(process)
    raise RuntimeError(f"真实 CLI 未能启动；日志：{log_path}\n{output[-2000:]}")


def start_csv_run(base: str, source: bytes, companion: bytes) -> str:
    created = json_request(base, "/api/runs", {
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
    run_id = created["run_id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        detail = json_request(base, f"/api/runs/{run_id}")
        if detail["status"] in {"completed", "failed"}:
            assert detail["status"] == "completed", detail
            return run_id
        time.sleep(0.05)
    raise RuntimeError(f"CSV 运行未在 20 秒内完成：{run_id}")


def check_csv_api(base: str, left_id: str, right_id: str) -> None:
    listed = {
        item["run_id"] for item in json_request(base, "/api/result-comparisons/runs")["runs"]
    }
    assert {left_id, right_id} <= listed, listed
    comparison = json_request(base, "/api/result-comparisons", {
        "left_run_id": left_id,
        "right_run_id": right_id,
    })
    left, right = comparison["left"], comparison["right"]
    assert left["status"] == right["status"] == "completed"
    assert left["metrics"]["elapsed_seconds"] >= 0
    assert right["metrics"]["elapsed_seconds"] >= 0
    assert left["inputs"][0]["text"] != right["inputs"][0]["text"]
    assert left["summary"] != right["summary"]
    assert any(item["status"] == "changed" for item in comparison["input_diffs"])
    assert comparison["summary_status"] == "changed"
    assert comparison["summary_diff"]
    assert any(item["status"] == "changed" for item in comparison["artifacts"])
    for artifact in comparison["artifacts"]:
        for side in (artifact["left"], artifact["right"]):
            if side is None or side.get("missing"):
                continue
            for key in ("preview_url", "download_url"):
                url = side.get(key)
                if url:
                    body, _ = request(base + url)
                    assert body, (artifact["path"], key)


def check_csv_browser(page, base: str, left_id: str, right_id: str) -> None:
    from playwright.sync_api import expect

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
    text_previews = view.locator(".comparison-artifact-side pre")
    expect(text_previews.first).to_be_visible()
    assert text_previews.evaluate_all(
        "nodes => nodes.some(node => node.textContent.trim().length > 0)"
    ), "CSV 比较页没有显示文本产物预览"
    image_previews = view.locator(".comparison-artifact-side img")
    expect(image_previews.first).to_be_visible()
    for index in range(image_previews.count()):
        image = image_previews.nth(index)
        expect(image).to_be_visible()
        assert image.evaluate("element => element.complete && element.naturalWidth > 0"), (
            f"图片产物预览未加载：{image.get_attribute('alt')}"
        )
    detail_links = view.locator('a[href*="run_id="]')
    hrefs = detail_links.evaluate_all("links => links.map(link => link.href)")
    assert any(f"run_id={left_id}" in href for href in hrefs), hrefs
    assert any(f"run_id={right_id}" in href for href in hrefs), hrefs
    artifact_links = view.locator('a[href*="/artifacts/"][href$="/download"]')
    expect(artifact_links.first).to_be_visible()
    with page.expect_download() as artifact_download:
        artifact_links.first.click()
    download = artifact_download.value
    assert download.suggested_filename, "产物链接没有触发下载"
    assert download.failure() is None, download.failure()
    first_detail = next(href for href in hrefs if f"run_id={left_id}" in href)
    with page.expect_navigation():
        detail_links.nth(hrefs.index(first_detail)).click()
    expect(page.locator("#open-run-id")).to_have_value(left_id)
    expect(page.locator("#run-state")).to_contain_text("已完成")


def wait_workflow(base: str, run_id: str, expected_status: str) -> dict:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        result = json_request(base, f"/api/run-workflows/runs/{run_id}/progress")
        run = result.get("run", result)
        if run["status"] == expected_status:
            return run
        assert run["status"] not in {"failed", "cancelled", "rejected", "timed_out"}, run
        time.sleep(0.05)
    raise RuntimeError(f"工作流未在 20 秒内进入 {expected_status} 状态：{run_id}")


def run_from_form(
    page, base: str, workflow_id: str, expected_status: str, text: str | None = None
) -> dict:
    from playwright.sync_api import Error, expect

    page.goto(f"{base}/run-workflows/{workflow_id}")
    submit = page.locator("#execute-submit")
    expect(submit).to_be_enabled()
    if text is not None:
        field = page.locator('#execute-fields .rt-execute-value[data-task-id="prepare"]')
        expect(field).to_be_visible()
        field.fill(text)
    run_url = f"{base}/api/run-workflows/{workflow_id}/runs"
    with page.expect_response(
        lambda response: response.url == run_url and response.request.method == "POST"
    ) as started:
        submit.click()
    response = started.value
    status = response.status
    if status not in {201, 202}:
        try:
            response_body = response.text()
        except Error as error:
            response_body = f"<导航后无法读取响应正文：{error}>"
        raise AssertionError(
            f"启动工作流返回 HTTP {status}；响应正文：{response_body!r}"
        )
    page.wait_for_url(re.compile(rf"^{re.escape(base)}/run-replay/[a-f0-9]{{32}}$"))
    run_match = re.search(r"/run-replay/([a-f0-9]{32})$", page.url)
    assert run_match is not None, f"工作流提交后未导航到运行详情页：{page.url}"
    run_id = run_match.group(1)
    return wait_workflow(base, run_id, expected_status)


def open_workflow_comparison(page, base: str, left_id: str, right_id: str) -> dict:
    from playwright.sync_api import expect

    page.goto(f"{base}/run-replay")
    history_link = page.locator(f'#runs-list a[href="/run-replay/{left_id}"]')
    expect(history_link).to_be_visible()
    history_link.click()
    expect(page).to_have_url(f"{base}/run-replay/{left_id}")
    expect(page.locator("#run-compare-panel")).to_be_visible()
    run_select = page.locator("#compare-run-select")
    expect(run_select.locator(f'option[value="{right_id}"]')).to_have_count(1)
    run_select.select_option(value=right_id)
    with page.expect_response(
        lambda response: response.url.startswith(f"{base}/api/run-replay/compare?")
    ) as compared:
        page.locator("#compare-run-button").click()
    assert compared.value.status == 200, compared.value.text()
    result = compared.value.json()
    comparison = result.get("comparison", result)
    assert comparison["left"]["run_id"] == left_id, comparison
    assert comparison["right"]["run_id"] == right_id, comparison
    expect(page.locator("#compare-results")).to_be_visible()
    for side, run_id in (("left", left_id), ("right", right_id)):
        run_card = page.locator(f'#compare-runs [data-side="{side}"]')
        expect(run_card).to_contain_text(run_id)
        expect(run_card.locator("a")).to_have_attribute("href", f"/run-replay/{run_id}")
    return comparison


def data_snapshot(data_dir: Path) -> dict[str, str]:
    return {
        path.relative_to(data_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(data_dir.rglob("*"))
        if path.is_file()
    }


def capture_comparison(page, path: Path) -> str:
    panel = page.locator("#run-compare-panel")
    private_text = re.compile(
        r"\b[a-f0-9]{32,64}\b|/(?:data|tmp|home|root|private|var)/|[A-Za-z]:[\\/]"
    )
    panel.screenshot(
        path=str(path),
        animations="disabled",
        mask=[
            panel.locator("#compare-run-select, .rt-compare-run-id"),
            panel.locator("pre, code, .rt-compare-side-heading, #compare-summary")
            .filter(has_text=private_text),
        ],
        mask_color="#cbd5e1",
    )
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_workflow_comparisons(page, base: str, evidence_dir: Path, runs: dict) -> dict:
    from playwright.sync_api import expect

    left_id = runs["left"]["run_id"]
    screenshots = {}
    complete = open_workflow_comparison(page, base, left_id, runs["right"]["run_id"])
    assert complete["parameters"]["left"]["prepare"]["input"] == LEFT_TEXT
    assert complete["parameters"]["right"]["prepare"]["input"] == RIGHT_TEXT
    assert complete["parameters"]["differences"]
    assert complete["objective"]["left"] == complete["objective"]["right"]
    assert complete["objective"]["left"], complete["objective"]
    for side, text in (("left", LEFT_TEXT), ("right", RIGHT_TEXT)):
        final = complete["final_result"][side]
        assert final == {"status": "succeeded", "outputs": {"result": f"整理结果：{text}"}}, final
        objective = page.locator(f'#compare-objective [data-side="{side}"]')
        expect(objective).to_contain_text(complete["objective"][side])
        final_side = page.locator(f'#compare-final-result [data-side="{side}"]')
        expect(final_side).to_have_attribute("data-status", "succeeded")
        expect(final_side.locator(".rt-step-state")).to_have_text("已完成")
        expect(final_side.locator('.rt-compare-terminal-output[data-step-id="result"] pre'))\
            .to_have_text(f"整理结果：{text}")
        expect(final_side.locator('.rt-compare-terminal-output[data-step-id="prepare"]'))\
            .to_have_count(0)
        expect(page.locator("#compare-parameters")).to_contain_text(text)
    assert complete["final_result"]["changed"] is True
    for step in complete["steps"]:
        assert step["left"]["status"] == step["right"]["status"] == "succeeded", step
    name = "01-comparison-complete.png"
    screenshots[name] = capture_comparison(page, evidence_dir / name)

    pending = open_workflow_comparison(page, base, left_id, runs["pending"]["run_id"])
    assert pending["final_result"]["right"] == {"status": "awaiting_input", "outputs": {}}
    pending_side = page.locator('#compare-final-result [data-side="right"]')
    expect(pending_side).to_have_attribute("data-status", "awaiting_input")
    expect(pending_side.locator(".rt-step-state")).to_have_text("等待填写")
    expect(pending_side.locator(".rt-compare-result-message")).to_contain_text("尚未完成")
    expect(pending_side.locator(".rt-compare-terminal-output")).to_have_count(0)
    name = "02-comparison-in-progress.png"
    screenshots[name] = capture_comparison(page, evidence_dir / name)

    empty = open_workflow_comparison(page, base, left_id, runs["empty"]["run_id"])
    assert empty["final_result"]["right"] == {"status": "succeeded", "outputs": {"result": ""}}
    empty_side = page.locator('#compare-final-result [data-side="right"]')
    expect(empty_side).to_have_attribute("data-status", "succeeded")
    expect(empty_side.locator(".rt-step-state")).to_have_text("已完成")
    empty_message = empty_side.locator(".rt-compare-result-message")
    expect(empty_message).to_contain_text("已完成")
    expect(empty_message).to_contain_text(re.compile(r"空文本|无文本|没有.*文本|未生成最终结果"))
    expect(empty_message).not_to_contain_text("尚未完成")
    name = "03-comparison-no-text.png"
    screenshots[name] = capture_comparison(page, evidence_dir / name)
    return screenshots


def main() -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from omniagent.cli_help import ChineseArgumentParser

    parser = ChineseArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-dir", type=Path, metavar="证据目录",
        help="保存日志、脱敏截图与 SHA256 快照；必须位于 $TMPDIR 下，且尚不存在",
    )
    args = parser.parse_args()
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "浏览器冒烟需要已有的 Playwright 与 Chromium；本脚本不会下载或安装依赖。"
            "请使用已配置的 Python 环境，并将 PLAYWRIGHT_BROWSERS_PATH 或 "
            "PLAYWRIGHT_CHROMIUM_EXECUTABLE 指向已有浏览器。"
        ) from error

    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(temporary_root)
    if args.evidence_dir is None:
        evidence_dir = Path(tempfile.mkdtemp(prefix="run-comparison-evidence-", dir=temporary_root))
    else:
        evidence_dir = args.evidence_dir.resolve()
        if not evidence_dir.is_relative_to(temporary_root):
            parser.error("证据目录必须位于 $TMPDIR 下")
        evidence_dir.mkdir(parents=True, exist_ok=False)
    print(f"证据目录：{evidence_dir}", flush=True)

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)
    browser_errors: list[str] = []

    def track_errors(page) -> None:
        page.on("console", lambda message: browser_errors.append(f"console.error: {message.text}")
                if message.type == "error" else None)
        page.on("pageerror", lambda error: browser_errors.append(f"pageerror: {error}"))
        page.on("response", lambda response: browser_errors.append(
            f"HTTP {response.status}: {response.url}"
        ) if response.status >= 500 else None)

    with tempfile.TemporaryDirectory(
        prefix="run-comparison-workspace-", dir=temporary_root
    ) as work:
        data_dir = Path(work) / "workspace"
        process, base = start_app(data_dir, environment, evidence_dir / "server.log")
        try:
            original = FIXTURE.read_bytes()
            companion = "类别,金额\n视频,140\n".encode()
            csv_left = start_csv_run(base, original, companion)
            csv_right = start_csv_run(base, original.rstrip() + "\n新增行,42\n".encode(), companion)
            check_csv_api(base, csv_left, csv_right)
            text_workflow = json.loads(TEXT_TEMPLATE.read_text(encoding="utf-8"))["workflow"]
            human_workflow = json.loads(HUMAN_TEMPLATE.read_text(encoding="utf-8"))["workflow"]
            empty_workflow = {
                "schema_version": 1,
                "id": "comparison-empty-output",
                "name": "成功但无文本结果",
                "description": "验证成功运行的真实空文本终端输出。",
                "source_run_id": "comparison-smoke-empty-source",
                "max_concurrency": 1,
                "tasks": [{"id": "result", "payload": {"operation": "copy", "input": ""}}],
                "input_fields": [],
            }
            for workflow in (text_workflow, human_workflow, empty_workflow):
                saved = json_request(base, "/api/run-workflows", {"workflow": workflow})
                assert saved["workflow"]["id"] == workflow["id"], saved

            with sync_playwright() as playwright:
                try:
                    browser = playwright.chromium.launch(
                        executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
                        downloads_path=str(evidence_dir / "downloads"),
                    )
                except Error as error:
                    raise RuntimeError(
                        "无法启动已有 Chromium；本脚本不会下载浏览器。请检查 "
                        "PLAYWRIGHT_BROWSERS_PATH 或 PLAYWRIGHT_CHROMIUM_EXECUTABLE。"
                    ) from error
                try:
                    context = browser.new_context(viewport={"width": 1440, "height": 1000})
                    context.on("page", track_errors)
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    check_csv_browser(page, base, csv_left, csv_right)
                    runs = {
                        "left": run_from_form(
                            page, base, text_workflow["id"], "succeeded", LEFT_TEXT
                        ),
                        "right": run_from_form(
                            page, base, text_workflow["id"], "succeeded", RIGHT_TEXT
                        ),
                        "pending": run_from_form(
                            page, base, human_workflow["id"], "awaiting_input"
                        ),
                        "empty": run_from_form(page, base, empty_workflow["id"], "succeeded"),
                    }
                    assert runs["left"]["run_id"] != runs["right"]["run_id"]
                    save_json(evidence_dir / "actual-runs.json", runs)
                    before = data_snapshot(data_dir)
                    assert any(path.startswith("run-replay/") for path in before), before
                    assert any(path.startswith("run-replay-artifacts/") for path in before), before
                    save_json(evidence_dir / "data-before.sha256.json", before)
                    screenshots = check_workflow_comparisons(page, base, evidence_dir, runs)
                    after = data_snapshot(data_dir)
                    save_json(evidence_dir / "data-after.sha256.json", after)
                    changed = sorted(path for path in before.keys() | after.keys()
                                     if before.get(path) != after.get(path))
                    assert not changed, f"比较修改了工作区文件：{changed}"
                    assert not browser_errors, f"浏览器出现错误：{browser_errors}"
                    save_json(evidence_dir / "result.json", {
                        "csv_comparison": "passed",
                        "workflow_form_runs": len(runs),
                        "states": {name: run["status"] for name, run in runs.items()},
                        "readonly_files": len(before),
                        "browser_errors": browser_errors,
                        "screenshots_sha256": screenshots,
                    })
                    print(
                        f"通过：CSV/API 与真实工作流比较；{len(before)} 个工作区文件 SHA256 不变。"
                    )
                    print("浏览器检查：console.error=0，pageerror=0，HTTP 5xx=0。")
                    for name, digest in screenshots.items():
                        print(f"SHA256 {digest}  {evidence_dir / name}")
                finally:
                    browser.close()
        finally:
            save_json(evidence_dir / "browser-errors.json", browser_errors)
            stop_app(process)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
