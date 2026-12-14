#!/usr/bin/env python3
"""在真实本地工作区中从历史详情复制输入、修改并再次运行。"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples" / "workflow_forms" / "file-summary.json"


def request_json(
    url: str, payload: dict | None = None, *, method: str | None = None
) -> dict:
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"请求失败（HTTP {error.code}）：{body}") from error


def start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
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
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        output, _ = process.communicate(timeout=10)
        raise RuntimeError(f"本地工作区未能启动：{line}{output}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main() -> int:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit(
            "真实浏览器冒烟需要预先准备 Playwright 与 Chromium；"
            "此脚本不会自动安装或下载浏览器。已有 Chromium 可通过 "
            "PLAYWRIGHT_CHROMIUM_EXECUTABLE 指定路径。"
        ) from error

    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
    with tempfile.TemporaryDirectory(prefix="run-rerun-", dir=temporary_root) as temp:
        data_dir = Path(temp) / "workspace"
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
        server, base = start_server(data_dir, environment)
        try:
            request_json(
                base + "/api/workflow-forms/file-summary",
                {
                    "fields": [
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
                            "default": "2",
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
                },
                method="PUT",
            )

            original_inputs = {
                "document": "[[业务失败]]原始周报：第一阶段交付已完成，测试环境待更新。",
                "style": "简洁摘要",
                "count": "2",
                "title": "项目周报",
            }
            revised_inputs = {
                **original_inputs,
                "document": "修订周报：第一阶段交付已完成，测试环境已更新并开始第二阶段。",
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
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.on(
                        "console",
                        lambda message: console_errors.append(message.text)
                        if message.type == "error"
                        else None,
                    )
                    page.on(
                        "response",
                        lambda response: server_errors.append(
                            f"HTTP {response.status} {response.url}"
                        )
                        if response.status >= 500
                        else None,
                    )
                    page.set_default_timeout(10000)
                    page.goto(base + "/workflow-forms/file-summary")
                    for name, value in original_inputs.items():
                        page.locator(f'[name="{name}"]').fill(value)
                    page.locator("#submit-form").click()
                    page.locator("#approve-form-run").wait_for(state="visible")
                    page.locator("#approve-form-run").click()
                    page.locator("#run-link").wait_for(state="visible")
                    original_url = page.locator("#run-link").get_attribute("href")
                    assert original_url and "run_id=" in original_url, original_url
                    original_id = original_url.split("run_id=", 1)[1].split("&", 1)[0]

                    original = request_json(base + f"/api/runs/{original_id}")
                    assert original["status"] == "failed", original
                    assert original["inputs"] == original_inputs, original["inputs"]

                    # The saved run detail is the user's entry point for copying inputs.
                    page.goto(f"{base}/folder-tasks?run_id={original_id}")
                    expect(page.locator("#run-state span:last-child")).to_have_text("运行失败")
                    rerun_link = page.get_by_role("link", name="使用原参数重跑")
                    expect(rerun_link).to_be_visible()
                    rerun_link.click()
                    page.wait_for_url(f"**/workflow-forms/file-summary?source_run_id={original_id}")
                    expect(page.locator("#source-run-link")).to_be_visible()
                    expect(page.locator("#form-message")).to_contain_text(
                        "已载入原运行的输入"
                    )
                    for name, value in original_inputs.items():
                        assert page.locator(f'[name="{name}"]').input_value() == value, name

                    page.locator('[name="document"]').fill(revised_inputs["document"])
                    page.locator("#submit-form").click()
                    page.locator("#approve-form-run").wait_for(state="visible")
                    page.locator("#approve-form-run").click()
                    page.locator("#run-link").wait_for(state="visible")
                    new_url = page.locator("#run-link").get_attribute("href")
                    assert new_url and "run_id=" in new_url, new_url
                    new_id = new_url.split("run_id=", 1)[1].split("&", 1)[0]
                    assert new_id != original_id, "重新运行覆盖了原运行编号"
                    expect(page.locator("#source-run-result-link")).to_be_visible()
                    source_return_url = page.locator("#source-run-result-link").get_attribute(
                        "href"
                    )
                    assert source_return_url and original_id in source_return_url

                    original = request_json(base + f"/api/runs/{original_id}")
                    rerun = request_json(base + f"/api/runs/{new_id}")
                    assert original["status"] == "failed", original
                    assert rerun["status"] == "completed", rerun
                    assert original["workflow_id"] == rerun["workflow_id"] == "file-summary"
                    assert original["inputs"] == original_inputs, original["inputs"]
                    assert rerun["inputs"] == revised_inputs, rerun["inputs"]
                    assert original["run_id"] != rerun["run_id"]
                    assert rerun["source_run_id"] == original_id
                    listed = request_json(base + "/api/runs")["runs"]
                    listed_by_id = {run["run_id"]: run for run in listed}
                    assert listed_by_id[original_id]["inputs"] == original_inputs
                    assert listed_by_id[new_id]["inputs"] == revised_inputs

                    # Exercise the visible return link and confirm the original remains readable.
                    page.locator("#source-run-result-link").click()
                    page.wait_for_url(f"**/folder-tasks?run_id={original_id}")
                    expect(page.locator("#open-run-id")).to_have_value(original_id)

                    # Open the newly saved run and inspect its rendered result.
                    page.goto(f"{base}/folder-tasks?run_id={new_id}")
                    expect(page.locator("#run-state span:last-child")).to_have_text("已完成")
                    result_preview = page.locator(
                        "#document-detail .result-preview .preview-content"
                    )
                    expect(result_preview).to_be_visible()
                    result_text = result_preview.inner_text()
                    assert revised_inputs["document"] in result_text, result_text
                    assert not page_errors, f"页面脚本报错：{page_errors}"
                    assert not console_errors, f"浏览器控制台报错：{console_errors}"
                    assert not server_errors, f"HTTP 5xx 响应：{server_errors}"
                    print("通过：从失败运行复制参数、修正输入、再次运行并查看新结果。")
                    print(
                        json.dumps(
                            {
                                "original_run_id": original_id,
                                "original_status": original["status"],
                                "copied_inputs": original_inputs,
                                "new_run_id": new_id,
                                "new_status": rerun["status"],
                                "source_run_id": rerun["source_run_id"],
                                "revised_inputs": rerun["inputs"],
                                "rendered_result": result_text,
                            },
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                finally:
                    browser.close()
        finally:
            stop_server(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
