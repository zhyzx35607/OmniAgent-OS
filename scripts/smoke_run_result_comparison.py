#!/usr/bin/env python3
"""Exercise saved result comparison using real local CSV runs and Chromium."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
BROWSER_CACHE = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache" / "ms-playwright")
)
LOGGER = logging.getLogger("run-result-comparison-smoke")
SUMMARY_PREFIX = (
    "# CSV 合并摘要\n\n合并文件数：2\n\n"
    "- `part-a.csv`：2 行\n- `part-b.csv`：1 行\n\n"
    "合并总行数：3\n\n列：item、amount、source_file\n\n数值列合计：\n"
)
EXPECTED_TEXT_ARTIFACTS = {
    "baseline": {
        "summary.md": SUMMARY_PREFIX + "- `amount`：35\n",
        "combined.csv": (
            "item,amount,source_file\n"
            "Alpha,10,part-a.csv\n"
            "Beta,20,part-a.csv\n"
            "Gamma,5,part-b.csv\n"
        ),
    },
    "revision": {
        "summary.md": SUMMARY_PREFIX + "- 无\n",
        "combined.csv": (
            "item,amount,source_file\n"
            "Alpha,pending,part-a.csv\n"
            "Beta,revised,part-a.csv\n"
            "Gamma,5,part-b.csv\n"
        ),
    },
}
EXPECTED_CHANGED_LINES = {
    "baseline": {
        "summary.md": ("- `amount`：35",),
        "combined.csv": ("Alpha,10,part-a.csv", "Beta,20,part-a.csv"),
    },
    "revision": {
        "summary.md": ("- 无",),
        "combined.csv": ("Alpha,pending,part-a.csv", "Beta,revised,part-a.csv"),
    },
}


def local_run(
    manager, source_dir: Path, instruction: str, inputs: dict[str, str], fixture: str,
) -> dict:
    source_dir.mkdir()
    attachments = []
    for name, content in inputs.items():
        source = source_dir / name
        source.write_text(content, encoding="utf-8")
        attachments.append({
            "path": name,
            "content_base64": base64.b64encode(source.read_bytes()).decode("ascii"),
        })
    started = manager.start_run(instruction, attachments=attachments, execution="local")
    manager.wait(started["run_id"], timeout=30)
    run = manager.get_run(started["run_id"])
    if run["status"] != "completed" or run["execution"] != "local":
        raise RuntimeError(f"Real local CSV execution failed: {run}")
    if not run.get("completed_at"):
        raise RuntimeError(f"Run {run['run_id']} has no persisted completion time")
    artifacts = {
        artifact["path"]: manager.artifact_content(run["run_id"], artifact["id"])[0]
        for artifact in run["artifacts"]
    }
    for name in ("summary.md", "combined.csv"):
        if not artifacts.get(name):
            raise RuntimeError(f"Run {run['run_id']} did not produce {name}")
        if artifacts[name] != EXPECTED_TEXT_ARTIFACTS[fixture][name].encode("utf-8"):
            raise RuntimeError(f"真实运行 {run['run_id']} 的 {name} 不符合预设完整内容")
    LOGGER.info(
        "Real local run %s completed at %s; artifacts: %s",
        run["run_id"], run["completed_at"], ", ".join(sorted(artifacts)),
    )
    LOGGER.info("已逐字节核对 %s 的 combined.csv 与 summary.md 预设内容", fixture)
    return {
        "run": run, "instruction": instruction, "inputs": inputs,
        "artifacts": artifacts, "fixture": fixture,
    }


def expected_output(run: dict) -> str:
    return "\n\n".join(EXPECTED_TEXT_ARTIFACTS[run["fixture"]].values())


def expected_diff_lines(left: dict, right: dict, path: str) -> tuple[str, ...]:
    paths = ("summary.md", "combined.csv") if path == "output" else (path,)
    return (
        f"--- left/{path}", f"+++ right/{path}",
        *(
            f"{prefix}{line}"
            for prefix, run in (("-", left), ("+", right))
            for name in paths
            for line in EXPECTED_CHANGED_LINES[run["fixture"]][name]
        ),
    )


def verify_diff_view(locator, expect, left: dict, right: dict, path: str) -> None:
    expect(locator).to_be_visible()
    expect(locator).to_contain_text("@@")
    for line in expected_diff_lines(left, right, path):
        expect(locator).to_contain_text(re.compile(rf"^{re.escape(line)}$", re.MULTILINE))


def snapshot_runs(data_dir: Path) -> dict[str, tuple[bytes, int]]:
    return {
        path.relative_to(data_dir).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (data_dir / "runs").rglob("*")
        if path.is_file()
    }


def saved_binary_fixture(data_dir: Path, run_id: str, content: bytes) -> dict:
    artifact_id = hashlib.sha256(b"payload.bin\0" + content).hexdigest()[:16]
    run_dir = data_dir / "runs" / run_id
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "artifacts" / f"{artifact_id}.blob").write_bytes(content)
    (run_dir / "instruction.txt").write_text("二进制边界夹具（非真实执行）。", encoding="utf-8")
    (run_dir / "state.json").write_text(json.dumps({
        "schema_version": 1, "run_id": run_id, "status": "completed", "favorite": False,
        "created_at": time.time(), "completed_at": time.time(), "file_task": True,
        "inputs": [], "documents": [], "artifacts": [{
            "id": artifact_id, "path": "payload.bin", "status": "completed",
            "size": len(content), "media_type": "application/octet-stream",
        }],
    }), encoding="utf-8")
    return {"run_id": run_id, "artifact_id": artifact_id, "content": content}


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def start_server(data_dir: Path, environment: dict[str, str], server_log) -> tuple:
    process = subprocess.Popen(
        [
            sys.executable, "-u", "-m", "omniagent.cli", "folder-tasks", "web",
            "--host", "127.0.0.1", "--port", "0", "--data-dir", str(data_dir),
        ],
        cwd=data_dir.parent,
        env=environment,
        stdout=server_log,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 30
    try:
        while time.monotonic() < deadline:
            output = Path(server_log.name).read_text(encoding="utf-8")
            match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", output)
            if match:
                base = f"http://127.0.0.1:{match.group(1)}"
                with urlopen(f"{base}/folder-tasks", timeout=5) as response:
                    if response.status == 200:
                        LOGGER.info("Temporary server ready: %s", base)
                        return process, base
            if process.poll() is not None:
                raise RuntimeError(f"Temporary server exited:\n{output}")
            time.sleep(0.05)
        raise TimeoutError("Temporary server did not start within 30 seconds")
    except BaseException:
        stop_server(process)
        raise


def verify_payload(comparison: dict, left: dict, right: dict) -> None:
    for side, expected in (("left", left), ("right", right)):
        actual = comparison[side]
        for field in ("run_id", "status", "completed_at"):
            if actual[field] != expected["run"][field]:
                raise RuntimeError(f"Comparison changed {side} {field}: {actual[field]}")
        if actual["instruction"] != expected["instruction"]:
            raise RuntimeError(f"Comparison did not preserve the {side} task body")
        actual_inputs = {item["path"]: item["text"] for item in actual["inputs"]}
        if actual_inputs != expected["inputs"]:
            raise RuntimeError(f"Comparison did not preserve the {side} CSV inputs")
        if actual["summary"] != expected_output(expected):
            raise RuntimeError(f"API 的 {side} 输出正文不符合预设 CSV 汇总与完整内容")
    if left["fixture"] == right["fixture"]:
        if comparison["summary_status"] != "unchanged" or comparison["summary_diff"] is not None:
            raise RuntimeError("Identical real runs must not report an output difference")
        if any(item["status"] != "unchanged" for item in comparison["input_diffs"]):
            raise RuntimeError("Identical real runs must not report an input difference")
        artifacts = {item["path"]: item for item in comparison["artifacts"]}
        if set(artifacts) != set(left["artifacts"]) or set(artifacts) != set(right["artifacts"]):
            raise RuntimeError("Identical real runs must preserve all artifact paths")
        for name, artifact in artifacts.items():
            if artifact["status"] != "unchanged" or artifact["diff"] is not None:
                raise RuntimeError(f"Identical real runs reported a difference for {name}")
            for side, expected in (("left", left), ("right", right)):
                digest = hashlib.sha256(expected["artifacts"][name]).hexdigest()
                if artifact[side]["content_hash"] != digest:
                    raise RuntimeError(f"Identical comparison changed {side} {name} bytes")
        LOGGER.info("API reports unchanged inputs, output, and all four real artifacts")
        return
    if comparison["summary_status"] != "changed" or not comparison["summary_diff"]:
        raise RuntimeError("Real runs did not produce a visible output change")
    for line in expected_diff_lines(left, right, "output"):
        if line not in comparison["summary_diff"].splitlines():
            raise RuntimeError(f"API 输出正文差异缺少预设逐行内容：{line}")
    artifacts = {item["path"]: item for item in comparison["artifacts"]}
    if len(artifacts) != len(comparison["artifacts"]) or set(artifacts) != {
        "summary.md", "combined.csv", "chart.svg", "chart.png",
    }:
        raise RuntimeError("Comparison did not match artifacts uniquely by path")
    for name in ("summary.md", "combined.csv"):
        artifact = artifacts[name]
        if artifact["status"] != "changed" or artifact["kind"] != "text":
            raise RuntimeError(f"Expected a changed text artifact matched by path: {name}")
        for side, expected in (("left", left), ("right", right)):
            if artifact[side]["text"] != EXPECTED_TEXT_ARTIFACTS[expected["fixture"]][name]:
                raise RuntimeError(f"API 同路径产物 {side} {name} 不符合预设完整内容")
        for line in expected_diff_lines(left, right, name):
            if line not in (artifact["diff"] or "").splitlines():
                raise RuntimeError(f"API 同路径产物 {name} 差异缺少预设逐行内容：{line}")
    for name in ("chart.svg", "chart.png"):
        status = "removed" if name in left["artifacts"] else "added"
        if artifacts[name]["status"] != status:
            raise RuntimeError(f"Expected {status} for {name}")
    LOGGER.info("API preserves both task bodies, completion times, inputs, and path matching")


def verify_view(page, expect, comparison: dict, left: dict, right: dict) -> None:
    unchanged = left["fixture"] == right["fixture"]
    view = page.locator("#comparison-view")
    expect(view).to_be_visible()
    expect(view.locator(".comparison-view-heading h2")).to_have_text(
        f"{left['run']['run_id']} 与 {right['run']['run_id']}"
    )
    cards = view.locator(".comparison-run-card")
    expect(cards).to_have_count(2)
    for position, expected in enumerate((left, right)):
        card = cards.nth(position)
        label = "运行一" if position == 0 else "运行二"
        expect(card.locator("h3")).to_have_text(f"{label} · {expected['run']['run_id']}")
        expect(card.locator(".comparison-status")).to_have_text("已完成")
        expect(card).to_contain_text(expected["instruction"])
        output = card.locator(".comparison-run-field").filter(
            has=page.get_by_role("heading", name="运行输出", exact=True)
        )
        expect(output.locator("pre")).to_have_text(expected_output(expected))
        expect(card).to_contain_text("完成时间")
        completion = card.locator(".comparison-completed-at p")
        expect(completion).to_have_count(1)
        expected_time = page.evaluate(
            """timestamp => new Date(timestamp * 1000).toLocaleString("zh-CN", {
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
            })""",
            expected["run"]["completed_at"],
        )
        expect(completion).to_have_text(expected_time)
        inputs = card.locator(".comparison-run-field").filter(has_text="输入摘要（2 项）")
        expect(inputs).to_have_count(1)
        expect(inputs.locator("pre")).to_have_text(list(expected["inputs"].values()))
        for name, content in expected["inputs"].items():
            expect(inputs).to_contain_text(f"{name} · {len(content.encode('utf-8'))} 字节")
    LOGGER.info("UI shows both run IDs, completed statuses/times, task bodies, and input summaries")

    output_differences = view.locator(".comparison-differences").filter(
        has=page.get_by_role("heading", name="输出差异", exact=True)
    )
    expect(output_differences).to_have_count(1)
    output_diff = output_differences.locator(":scope > .comparison-diff")
    if unchanged:
        expect(view).to_contain_text("两次运行的输入内容相同。")
        expect(output_differences).to_contain_text("两次运行的文本输出相同。")
        expect(output_diff).to_have_count(0)
        LOGGER.info("UI explicitly reports identical inputs and text output without a line diff")
    else:
        expect(output_diff).to_have_count(1)
        verify_diff_view(output_diff, expect, left, right, "output")
        LOGGER.info("UI 输出差异已核对 Alpha/Beta 的确定 +/- 内容及数值汇总变化")

    for name in ("summary.md", "combined.csv"):
        artifact = view.locator(".comparison-artifact-card").filter(
            has=page.get_by_role("heading", name=name, exact=True)
        )
        expect(artifact).to_have_count(1)
        expect(artifact.locator(".comparison-artifact-heading .comparison-status")).to_have_text(
            "内容相同" if unchanged else "内容已变化"
        )
        sides = artifact.locator(".comparison-artifact-side")
        expect(sides).to_have_count(2)
        for position, expected in enumerate((left, right)):
            expect(sides.nth(position).locator("pre")).to_have_text(
                EXPECTED_TEXT_ARTIFACTS[expected["fixture"]][name]
            )
        details = artifact.locator("details").filter(
            has=page.locator("summary", has_text="展开逐行差异")
        )
        if unchanged:
            expect(details).to_have_count(0)
            continue
        expect(details).to_have_count(1)
        if details.get_attribute("open") is not None:
            raise RuntimeError(f"{name} line diff should initially be collapsed")
        details.locator("summary").click()
        expect(details).to_have_attribute("open", "")
        verify_diff_view(details.locator("pre"), expect, left, right, name)
        LOGGER.info("UI 同路径产物 %s 已展开并核对预设 +/- 逐行差异", name)

    artifacts = {item["path"]: item for item in comparison["artifacts"]}
    for name in ("chart.svg", "chart.png"):
        artifact = view.locator(".comparison-artifact-card").filter(
            has=page.get_by_role("heading", name=name, exact=True)
        )
        expect(artifact).to_have_count(1)
        status = artifacts[name]["status"]
        expect(artifact.locator(".comparison-artifact-heading .comparison-status")).to_have_text(
            {"removed": "已移除", "added": "新增", "unchanged": "内容相同"}[status]
        )
        sides = artifact.locator(".comparison-artifact-side")
        for position, expected in enumerate((left, right)):
            if name not in expected["artifacts"]:
                expect(sides.nth(position)).to_contain_text("此运行没有该产物。")
                expect(sides.nth(position).locator("img")).to_have_count(0)
                continue
            image = sides.nth(position).get_by_role("img", name=name, exact=True)
            expect(image).to_be_visible()
            expect(image).to_have_js_property("complete", True)
            if image.evaluate("element => element.naturalWidth") <= 0:
                raise RuntimeError(f"Browser did not render the real {name} preview")
        LOGGER.info("UI reports %s %s with a working preview", artifacts[name]["status"], name)


def verify_binary_view(page, expect, comparison: dict, fixtures: tuple[dict, dict]) -> None:
    artifact, = comparison["artifacts"]
    if artifact["kind"] != "binary" or artifact["status"] != "changed" or artifact["diff"]:
        raise RuntimeError("Binary fixture must show a changed artifact without a text diff")
    expect(page.locator("#comparison-view")).to_contain_text("两次运行都没有可比较的文本输出。")
    card = page.locator("#comparison-view .comparison-artifact-card")
    expect(card).to_have_count(1)
    expect(card).to_contain_text("内容已变化")
    expect(card.locator("pre, img, details")).to_have_count(0)
    for position, (side, fixture) in enumerate(zip(("left", "right"), fixtures, strict=True)):
        payload = artifact[side]
        if "text" in payload or "data_url" in payload:
            raise RuntimeError("Binary fixture must not expose an inline text or image preview")
        section = card.locator(".comparison-artifact-side").nth(position)
        expect(section).to_contain_text("此文件格式无法在线预览。")
        download_link = section.get_by_role("link", name="打开或下载产物", exact=True)
        expect(download_link).to_have_attribute("href", payload["download_url"])
        with page.expect_download() as downloading:
            download_link.click()
        download = downloading.value
        if download.suggested_filename != "payload.bin":
            raise RuntimeError(f"Binary download filename changed: {download.suggested_filename}")
        if download.failure() or Path(download.path()).read_bytes() != fixture["content"]:
            raise RuntimeError(f"Browser downloaded incorrect bytes for {side} binary fixture")
    for own, foreign in (fixtures, fixtures[::-1]):
        for action in ("download", "preview"):
            url = f"/api/runs/{own['run_id']}/artifacts/{foreign['artifact_id']}/{action}"
            denied = page.request.get(urljoin(page.url, url))
            if denied.status != 404:
                raise RuntimeError(f"Cross-run binary artifact request was not denied: {url}")
    LOGGER.info(
        "Binary saved-state fixtures (NOT executions): Chinese no-output state and fallback;"
    )
    LOGGER.info("exact browser downloads verified;")
    LOGGER.info("and both cross-run download/preview denials (404) verified")


def verify_browser(
    base: str, left: dict, right: dict, repeated: dict,
    binary_fixtures: tuple[dict, dict], evidence: Path,
) -> list[str]:
    try:
        from playwright.sync_api import Error, expect, sync_playwright
    except ImportError as error:
        raise RuntimeError(
            "This smoke requires the existing Playwright Python dependency"
        ) from error

    browser_errors: list[str] = []
    with sync_playwright() as playwright:
        launch_options = {}
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
        if executable:
            launch_options["executable_path"] = executable
        try:
            browser = playwright.chromium.launch(**launch_options)
        except Error as error:
            raise RuntimeError(
                f"Cached Chromium is required in {BROWSER_CACHE}; no browsers are downloaded"
            ) from error
        page = browser.new_page(viewport={"width": 1440, "height": 1100})
        page.set_default_timeout(15000)
        page.on(
            "console",
            lambda message: browser_errors.append(f"console.error: {message.text}")
            if message.type == "error" else None,
        )
        page.on("pageerror", lambda error: browser_errors.append(f"pageerror: {error}"))
        page.on(
            "response",
            lambda response: browser_errors.append(f"HTTP {response.status}: {response.url}")
            if response.status >= 500 else None,
        )
        try:
            page.goto(
                f"{base}/folder-tasks?run_id={left['run']['run_id']}", wait_until="networkidle"
            )
            entry = page.get_by_role("button", name="与其他运行对比", exact=True)
            expect(entry).to_be_visible()
            expect(entry).to_have_attribute("data-run-id", left["run"]["run_id"])
            page.screenshot(path=str(evidence / "run-detail.png"), full_page=True)
            entry.click()
            expect(page.locator("#compare-left")).to_have_value(left["run"]["run_id"])
            LOGGER.info("Opened the real run detail and clicked 与其他运行对比")
            scenarios = (
                ("forward", left, right), ("reverse", right, left),
                ("unchanged", left, repeated),
                ("binary-fixture", {"run": binary_fixtures[0]}, {"run": binary_fixtures[1]}),
            )
            for label, first, second in scenarios:
                page.locator("#compare-left").select_option(first["run"]["run_id"])
                page.locator("#compare-right").select_option(second["run"]["run_id"])
                with page.expect_response(
                    lambda response: response.url.endswith("/api/result-comparisons")
                    and response.request.method == "POST"
                ) as posted:
                    page.get_by_role("button", name="比较运行", exact=True).click()
                response = posted.value
                if not response.ok:
                    raise RuntimeError(
                        f"Comparison API failed: {response.status} {response.text()}"
                    )
                comparison = response.json()
                (evidence / f"{label}-comparison.json").write_text(
                    json.dumps(comparison, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                if label == "binary-fixture":
                    verify_binary_view(page, expect, comparison, binary_fixtures)
                else:
                    verify_payload(comparison, first, second)
                    verify_view(page, expect, comparison, first, second)
                page.wait_for_load_state("networkidle")
                page.locator("#comparison-view").screenshot(
                    path=str(evidence / f"{label}-comparison.png")
                )
                if label == "forward":
                    page.screenshot(
                        path=str(evidence / "detail-comparison-forward.png"), full_page=True
                    )
                    LOGGER.info("Task detail completed comparison full-page screenshot saved")
                LOGGER.info("%s comparison verified and screenshot saved", label.capitalize())
            if browser_errors:
                raise RuntimeError("Browser errors:\n" + "\n".join(browser_errors))
            LOGGER.info("No console.error, pageerror, or HTTP 5xx responses")
        except BaseException:
            page.screenshot(path=str(evidence / "failure.png"), full_page=True)
            LOGGER.error("Browser diagnostics: %s", browser_errors)
            raise
        finally:
            browser.close()
    return browser_errors


def exercise(evidence: Path) -> None:
    from omniagent.folder_tasks.manager import FolderTaskManager

    data_dir = evidence / "runtime" / "data"
    data_dir.parent.mkdir()
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    manager = FolderTaskManager(data_dir)
    left = local_run(
        manager, evidence / "left-csv",
        "Combine the attached CSV files.\nTask body baseline: retain numeric amounts.",
        {
            "part-a.csv": "item,amount\nAlpha,10\nBeta,20\n",
            "part-b.csv": "item,amount\nGamma,5\n",
        },
        "baseline",
    )
    right = local_run(
        manager, evidence / "right-csv",
        "Combine the attached CSV files.\nTask body revision: review text amounts.",
        {
            "part-a.csv": "item,amount\nAlpha,pending\nBeta,revised\n",
            "part-b.csv": "item,amount\nGamma,5\n",
        },
        "revision",
    )
    repeated = local_run(
        manager, evidence / "repeated-csv", left["instruction"], left["inputs"], "baseline",
    )
    if set(left["artifacts"]) != {"summary.md", "combined.csv", "chart.svg", "chart.png"}:
        raise RuntimeError("Numeric CSV run did not produce both real chart formats")
    if set(right["artifacts"]) != {"summary.md", "combined.csv"}:
        raise RuntimeError("Text CSV run unexpectedly produced charts")
    binary_fixtures = (
        saved_binary_fixture(data_dir, "d" * 16, b"\x00baseline\xff"),
        saved_binary_fixture(data_dir, "e" * 16, b"\x00revision\xfe"),
    )
    LOGGER.info("Created two explicitly synthetic binary saved-state fixtures, NOT real executions")
    before = snapshot_runs(data_dir)
    (evidence / "run-records.json").write_text(json.dumps({
        "real_execution_run_ids": [run["run"]["run_id"] for run in (left, right, repeated)],
        "synthetic_binary_fixture_run_ids": [fixture["run_id"] for fixture in binary_fixtures],
        "saved_states": {
            path.split("/")[1]: json.loads(content)
            for path, (content, _) in sorted(before.items()) if path.endswith("/state.json")
        },
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    LOGGER.info(
        "Saved byte-for-byte and mtime baseline: %d files, %d bytes",
        len(before), sum(len(content) for content, _ in before.values()),
    )
    with (evidence / "server.log").open("w", encoding="utf-8") as server_log:
        process, base = start_server(data_dir, environment, server_log)
        try:
            browser_errors = verify_browser(base, left, right, repeated, binary_fixtures, evidence)
        finally:
            stop_server(process)
            LOGGER.info("临时服务已停止：PID=%s，退出码=%s", process.pid, process.returncode)
            after = snapshot_runs(data_dir)
            if after != before:
                changed = sorted(
                    path for path in before.keys() | after.keys()
                    if before.get(path) != after.get(path)
                )
                raise RuntimeError(f"Comparison modified persisted run files: {changed}")
            LOGGER.info(
                "Read-only check passed: bytes AND mtime_ns unchanged for all %d persisted files",
                len(before),
            )
    summary = {
        "left_run_id": left["run"]["run_id"],
        "right_run_id": right["run"]["run_id"],
        "left_completed_at": left["run"]["completed_at"],
        "right_completed_at": right["run"]["completed_at"],
        "repeated_run_id": repeated["run"]["run_id"],
        "repeated_completed_at": repeated["run"]["completed_at"],
        "execution_entry": "FolderTaskManager.start_run(..., execution='local') + wait",
        "synthetic_binary_fixture_run_ids": [fixture["run_id"] for fixture in binary_fixtures],
        "unchanged_run_files": {
            path: {"size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                   "mtime_ns": mtime}
            for path, (content, mtime) in sorted(before.items())
        },
        "run_file_bytes_and_mtimes_unchanged": before == after,
        "browser_errors": browser_errors,
        "server_pid": process.pid,
        "server_returncode": process.returncode,
        "server_stopped": process.poll() is not None,
        "server_base_url": base,
        "expected_text_artifacts": EXPECTED_TEXT_ARTIFACTS,
        "checks": ["real local CSV execution", "run detail comparison entry", "task body changes",
                   "completion times", "input summaries", "same-path text artifact changes",
                   "exact preset CSV and summary contents", "exact output +/- line differences",
                   "expandable line diffs", "SVG/PNG removal", "SVG/PNG addition after swapping",
                   "identical inputs/output/artifacts from repeated real execution",
                   "binary saved-state fixtures: no inline preview, exact browser downloads",
                   "cross-run binary artifact download/preview returns 404",
                   "byte-for-byte and mtime read-only run history"],
    }
    (evidence / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "src"))
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser().resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    evidence = Path(tempfile.mkdtemp(prefix="run-result-comparison-", dir=temporary_root))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(evidence / "script.log", encoding="utf-8"),
        ],
    )
    LOGGER.info("Evidence directory (retained): %s", evidence)
    temporary = temporary_root
    os.environ.update({
        "TMPDIR": str(temporary), "TMP": str(temporary), "TEMP": str(temporary),
        "XDG_CACHE_HOME": str(evidence / "cache"),
        "PLAYWRIGHT_BROWSERS_PATH": BROWSER_CACHE,
        "PYTHONDONTWRITEBYTECODE": "1",
        "OMNIAGENT_PROVIDER": "local-text",
    })
    tempfile.tempdir = str(temporary)
    try:
        exercise(evidence)
    except Exception:
        LOGGER.exception("Result comparison smoke FAILED; evidence retained at %s", evidence)
        return 1
    LOGGER.info("Result comparison smoke PASSED; evidence retained at %s", evidence)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
