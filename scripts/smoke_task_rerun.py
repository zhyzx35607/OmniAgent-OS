#!/usr/bin/env python3
"""Verify workflow-form reruns preserve inputs, lineage, and separate outputs."""

from __future__ import annotations

import json
import os
import re
import selectors
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "workflow_forms" / "file-summary.json"


def _form_fields() -> list[dict[str, object]]:
    return [
        {
            "variable": "document",
            "label": "待整理内容",
            "kind": "textarea",
            "default": "",
            "required": True,
        },
        {
            "variable": "style",
            "label": "摘要风格",
            "kind": "text",
            "default": "简洁摘要",
            "required": True,
        },
        {
            "variable": "count",
            "label": "要点数量",
            "kind": "number",
            "default": "3",
            "required": True,
        },
        {
            "variable": "title",
            "label": "成果标题",
            "kind": "text",
            "default": "文件摘要",
            "required": True,
        },
    ]


def _request_json(
    url: str, *, method: str = "GET", payload: object | None = None
) -> dict[str, Any]:
    body = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url} returned HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"Could not access {method} {url}: {error.reason}") from error
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{method} {url} returned invalid JSON") from error
    if not isinstance(result, dict):
        raise RuntimeError(f"{method} {url} did not return a JSON object")
    return result


def _request_text(url: str) -> str:
    try:
        with urlopen(url, timeout=30) as response:
            return response.read().decode("utf-8")
    except (HTTPError, URLError) as error:
        raise RuntimeError(f"Could not read result at {url}: {error}") from error


def _start_server(
    data_dir: Path, environment: dict[str, str]
) -> tuple[subprocess.Popen[str], str]:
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
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    output: list[str] = []
    deadline = time.monotonic() + 20
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            events = selector.select(timeout=min(0.5, deadline - time.monotonic()))
            if not events:
                continue
            line = process.stdout.readline()
            if not line:
                break
            output.append(line)
            match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
            if match:
                return process, f"http://127.0.0.1:{match.group(1)}"
    finally:
        selector.close()
    _stop_server(process)
    raise RuntimeError("Local workspace failed to start:\n" + "".join(output))


def _stop_server(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _run_id_from_link(href: str | None) -> str:
    assert href, "Run detail link is missing"
    run_ids = parse_qs(urlsplit(href).query).get("run_id", [])
    assert run_ids, href
    return run_ids[0]


def _clean_provider_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
    ):
        environment.pop(key, None)
    return environment


def main() -> int:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "This browser smoke test requires Playwright and Chromium to be installed; "
            "it will not install or download a browser. Set "
            "PLAYWRIGHT_CHROMIUM_EXECUTABLE to use an existing Chromium binary."
        ) from error

    environment = _clean_provider_environment()
    server: subprocess.Popen[str] | None = None
    with tempfile.TemporaryDirectory(prefix="task-rerun-") as temporary:
        workspace = Path(temporary)
        data_dir = workspace / "workspace"
        environment["TMPDIR"] = temporary
        subprocess.run(
            [
                sys.executable,
                "-m",
                "omniagent.cli",
                "recipe",
                "import",
                str(WORKFLOW),
                "--store",
                str(data_dir / "task-recipes"),
            ],
            cwd=ROOT,
            env=environment,
            check=True,
            stdout=subprocess.DEVNULL,
        )

        try:
            server, base = _start_server(data_dir, environment)
            _request_json(
                base + "/api/workflow-forms/file-summary",
                method="PUT",
                payload={"fields": _form_fields()},
            )

            original_inputs = {
                "document": (
                    "ORIGINAL_MARKER：首轮任务已完成。首轮还记录了预算、进度和风险。"
                ),
                "style": "简洁摘要",
                "count": "3",
                "title": "首轮任务",
            }
            rerun_inputs = {
                "document": (
                    "RERUN_MARKER：复跑任务补充了新的结论。更新后风险已解除，预算保持稳定。"
                ),
                "style": "简洁摘要",
                "count": "5",
                "title": "复跑任务",
            }

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
                )
                try:
                    page = browser.new_page()
                    page_errors: list[str] = []
                    console_errors: list[str] = []
                    server_errors: list[str] = []

                    def record_response(response: Any) -> None:
                        if response.status >= 500:
                            server_errors.append(f"{response.status} {response.url}")

                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.on(
                        "console",
                        lambda message: console_errors.append(message.text)
                        if message.type == "error"
                        else None,
                    )
                    page.on("response", record_response)
                    page.set_default_timeout(10000)

                    page.goto(base + "/workflow-forms/file-summary")
                    for name, value in original_inputs.items():
                        page.locator(f'[name="{name}"]').fill(value)
                    page.locator("#submit-form").click()
                    page.locator("#approve-form-run").wait_for(state="visible")
                    page.locator("#approve-form-run").click()
                    page.locator("#run-link").wait_for(state="visible")
                    original_id = _run_id_from_link(
                        page.locator("#run-link").get_attribute("href")
                    )

                    original = _request_json(base + f"/api/runs/{original_id}")
                    assert original["status"] == "completed", original
                    assert original["workflow_id"] == "file-summary", original
                    assert original["inputs"] == original_inputs, original["inputs"]

                    page.goto(f"{base}/folder-tasks?run_id={original_id}")
                    expect(page.locator("#run-state span:last-child")).to_have_text("已完成")
                    page.get_by_role("link", name="使用原参数重跑").click()
                    page.wait_for_url(
                        f"**/workflow-forms/file-summary?source_run_id={original_id}"
                    )
                    expect(page.locator("#source-run-link")).to_be_visible()
                    expect(page.locator("#source-run-link")).to_have_attribute(
                        "href", f"/folder-tasks?run_id={original_id}"
                    )
                    for name, value in original_inputs.items():
                        expect(page.locator(f'[name="{name}"]')).to_have_value(value)

                    for name, value in rerun_inputs.items():
                        page.locator(f'[name="{name}"]').fill(value)
                    page.locator("#submit-form").click()
                    page.locator("#approve-form-run").wait_for(state="visible")
                    page.locator("#approve-form-run").click()
                    page.locator("#run-link").wait_for(state="visible")
                    rerun_id = _run_id_from_link(
                        page.locator("#run-link").get_attribute("href")
                    )
                    assert rerun_id != original_id, "Rerun reused the original run ID"
                    expect(page.locator("#source-run-result-link")).to_be_visible()
                    expect(page.locator("#source-run-result-link")).to_have_attribute(
                        "href", f"/folder-tasks?run_id={original_id}"
                    )
                    page.goto(f"{base}/folder-tasks?run_id={rerun_id}")
                    expect(page.locator(".run-replay-info")).to_be_visible()
                    expect(
                        page.locator(
                            f'.run-replay-info a[href="/folder-tasks?run_id={original_id}"]'
                        )
                    ).to_be_visible()
                    page.goto(f"{base}/folder-tasks?run_id={original_id}")
                    expect(page.locator(".run-replay-info")).to_be_visible()
                    expect(
                        page.locator(
                            f'.run-replay-info a[href="/folder-tasks?run_id={rerun_id}"]'
                        )
                    ).to_be_visible()
                    page.goto(base + "/folder-tasks")
                    page.get_by_role("button", name=re.compile("本地文件摘要")).click()
                    rerun_history_row = page.locator(
                        f'#recipe-history .recipe-history-row[data-compare-run="{rerun_id}"]'
                    )
                    expect(rerun_history_row).to_be_visible()
                    expect(
                        rerun_history_row.locator(
                            f'.recipe-history-lineage a[href="/folder-tasks?run_id={original_id}"]'
                        )
                    ).to_be_visible()
                    original_history_row = page.locator(
                        f'#recipe-history .recipe-history-row[data-compare-run="{original_id}"]'
                    )
                    expect(
                        original_history_row.locator(
                            f'.recipe-history-lineage a[href="/folder-tasks?run_id={rerun_id}"]'
                        )
                    ).to_be_visible()
                    assert not page_errors, f"Browser page errors: {page_errors}"
                    assert not console_errors, (
                        f"Browser console errors: {console_errors}"
                    )
                    assert not server_errors, f"HTTP 5xx responses: {server_errors}"
                finally:
                    browser.close()

            original = _request_json(base + f"/api/runs/{original_id}")
            rerun = _request_json(base + f"/api/runs/{rerun_id}")
            assert original["status"] == "completed", original
            assert original["workflow_id"] == "file-summary", original
            assert original["inputs"] == original_inputs, original["inputs"]
            assert rerun["status"] == "completed", rerun
            assert rerun["workflow_id"] == "file-summary", rerun
            assert rerun["inputs"] == rerun_inputs, rerun["inputs"]
            assert rerun["source_run_id"] == original_id, rerun
            assert rerun_id in original["replay_run_ids"], original

            original_output = _request_text(base + original["result_url"])
            rerun_output = _request_text(base + rerun["result_url"])
            assert "ORIGINAL_MARKER" in original_output, original_output
            assert "RERUN_MARKER" not in original_output, original_output
            assert "RERUN_MARKER" in rerun_output, rerun_output
            assert "ORIGINAL_MARKER" not in rerun_output, rerun_output

            print(
                "Passed: rerun prefilled and edited original inputs, recorded source lineage, "
                "appeared in history and detail links, and kept both run results independent."
            )
            print(
                json.dumps(
                    {
                        "workflow_id": "file-summary",
                        "original_run_id": original_id,
                        "rerun_id": rerun_id,
                        "rerun_source_run_id": rerun["source_run_id"],
                        "original_inputs_preserved": original["inputs"] == original_inputs,
                        "rerun_inputs_saved": rerun["inputs"] == rerun_inputs,
                        "original_output_has_only_original_marker": (
                            "ORIGINAL_MARKER" in original_output
                            and "RERUN_MARKER" not in original_output
                        ),
                        "rerun_output_has_only_rerun_marker": (
                            "RERUN_MARKER" in rerun_output
                            and "ORIGINAL_MARKER" not in rerun_output
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            if server is not None:
                _stop_server(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
