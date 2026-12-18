#!/usr/bin/env python3
"""验证模板库导入、创建工作流副本并运行的完整流程。"""

from __future__ import annotations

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
TEMPLATE_PATH = ROOT / "examples" / "batch_workflow_runs" / "local-text-template.json"


def request(
    base: str, path: str, payload: object | None = None
) -> tuple[bytes, str]:
    body = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else None
    )
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.read(), response.headers.get("content-type", "")
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict:
    body, content_type = request(base, path, payload)
    if "json" not in content_type:
        raise RuntimeError(f"{path} 未返回 JSON：{content_type}")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise RuntimeError(f"{path} 未返回 JSON 对象")
    return result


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


def wait_for_run(base: str, progress_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run = json_request(base, progress_url)["run"]
        if run.get("status") != "running":
            return run
        time.sleep(0.05)
    raise TimeoutError("模板工作流未在 30 秒内完成")


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OMNIAGENT_ENDPOINT",
    ):
        environment.pop(name, None)

    with tempfile.TemporaryDirectory(prefix="workflow-templates-") as temporary:
        data_dir = Path(temporary) / "workspace"
        process, base = start_server(data_dir, environment)
        try:
            page, content_type = request(base, "/workflow-templates")
            if "text/html" not in content_type or "模板库" not in page.decode("utf-8"):
                raise RuntimeError("工作流模板库页面没有正确加载")

            source = json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))
            existing = json_request(base, "/api/workflow-templates")["templates"]
            if not any(template["id"] == source["id"] for template in existing):
                raise RuntimeError("内置本地文本模板没有出现在模板库中")

            imported = json_request(
                base, "/api/workflow-templates/import", {"template": source}
            )["template"]
            if imported["id"] == source["id"]:
                raise RuntimeError("导入已有模板时没有创建独立模板编号")
            listed = json_request(base, "/api/workflow-templates")["templates"]
            if not any(template["id"] == imported["id"] for template in listed):
                raise RuntimeError("导入的模板没有出现在模板库中")

            copied = json_request(
                base,
                f"/api/workflow-templates/{imported['id']}/workflows",
                {},
            )["workflow"]
            if copied["id"] == imported["workflow"]["id"]:
                raise RuntimeError("从模板创建的工作流没有使用独立编号")

            document = "模板库 smoke 输入：第一步保留正文，第二步添加整理标记。"
            started = json_request(
                base,
                f"/api/run-workflows/{copied['id']}/runs",
                {"values": {"prepare": document}},
            )
            run = wait_for_run(base, started["progress_url"])
            if run.get("status") != "succeeded":
                raise RuntimeError(f"模板工作流没有成功完成：{run.get('status')}")
            final_step = next(
                step for step in run["steps"] if step["step_id"] == "result"
            )
            expected = f"整理结果：{document}"
            if final_step.get("output") != expected:
                raise RuntimeError(
                    f"模板工作流输出不符：{final_step.get('output')!r}，预期 {expected!r}"
                )

            detail = json_request(base, started["result_url"])
            saved_step = next(
                step for step in detail["steps"] if step["step_id"] == "result"
            )
            if detail.get("status") != "succeeded" or saved_step.get("output") != expected:
                raise RuntimeError("已完成工作流的运行详情没有保存预期结果")
            detail_page, content_type = request(
                base, f"/run-replay/{started['run_id']}"
            )
            if "text/html" not in content_type or 'id="run-steps"' not in detail_page.decode(
                "utf-8"
            ):
                raise RuntimeError("工作流运行详情页面没有正确加载")

            try:
                from playwright.sync_api import Error, expect, sync_playwright
            except ImportError as error:
                raise RuntimeError(
                    "详情页日志验证需要 Playwright 和 Chromium。请安装 `.[browser]`。"
                ) from error

            detail_logs_url = (
                f"{base}/api/run-replay/{started['run_id']}/logs"
            )
            browser_errors: list[str] = []
            failed_responses: list[str] = []
            failed_requests: list[str] = []
            with sync_playwright() as playwright:
                try:
                    browser = playwright.chromium.launch()
                except Error as error:
                    raise RuntimeError(
                        "详情页日志验证需要已安装的 Chromium；脚本不会下载浏览器。"
                    ) from error
                try:
                    page = browser.new_page()
                    page.set_default_timeout(10000)
                    page.on(
                        "console",
                        lambda message: browser_errors.append(
                            f"console.error: {message.text}"
                        )
                        if message.type == "error"
                        else None,
                    )
                    page.on(
                        "pageerror",
                        lambda error: browser_errors.append(f"pageerror: {error}"),
                    )
                    page.on(
                        "response",
                        lambda response: failed_responses.append(
                            f"HTTP {response.status}: {response.url}"
                        )
                        if response.status >= 400
                        else None,
                    )
                    page.on(
                        "requestfailed",
                        lambda failed: failed_requests.append(
                            f"{failed.url}: {failed.failure}"
                        ),
                    )

                    with page.expect_response(
                        lambda response: response.url.split("?", 1)[0]
                        == detail_logs_url
                    ) as initial_logs_info:
                        page.goto(f"{base}/run-replay/{started['run_id']}")
                    initial_logs = initial_logs_info.value
                    if initial_logs.status != 200:
                        raise RuntimeError(
                            f"详情页日志请求失败：HTTP {initial_logs.status} {initial_logs.url}"
                        )
                    initial_payload = initial_logs.json()
                    if initial_payload.get("run_id") != started["run_id"]:
                        raise RuntimeError(f"详情页日志响应运行 ID 不符：{initial_payload}")
                    if initial_payload.get("match_count", 0) < 1:
                        raise RuntimeError(f"详情页日志响应没有匹配步骤：{initial_payload}")
                    expect(page.locator("#run-logs-empty")).to_be_hidden()

                    empty_keyword = "i113-empty-log-sentinel"
                    with page.expect_response(
                        lambda response: response.url.split("?", 1)[0]
                        == detail_logs_url
                        and "keyword=i113-empty-log-sentinel" in response.url
                    ) as empty_logs_info:
                        page.locator("#run-log-keyword-filter").fill(empty_keyword)
                        page.locator("#run-logs-submit").click()
                    empty_logs = empty_logs_info.value
                    empty_payload = empty_logs.json()
                    if empty_logs.status != 200 or empty_payload.get(
                        "match_count"
                    ) != 0 or empty_payload.get("steps") != []:
                        raise RuntimeError(
                            "零匹配日志响应不正确："
                            f"HTTP {empty_logs.status} {empty_logs.url} {empty_payload}"
                        )
                    expect(page.locator("#run-logs-empty")).to_be_visible()
                    expect(page.locator("#run-logs-empty")).to_have_text(
                        "没有符合条件的步骤日志。"
                    )
                    page_text = page.locator("body").inner_text()
                    missing_resource_notices = (
                        "未找到请求的页面或资源",
                        "未找到请求的界面资源",
                        "资源不存在",
                    )
                    if any(notice in page_text for notice in missing_resource_notices):
                        raise RuntimeError("详情页显示资源不存在提示")
                    if browser_errors:
                        raise RuntimeError("浏览器报告错误：" + "; ".join(browser_errors))
                    if failed_responses:
                        raise RuntimeError(
                            "详情页加载了失败资源：" + "; ".join(failed_responses)
                        )
                    if failed_requests:
                        raise RuntimeError(
                            "详情页存在失败请求：" + "; ".join(failed_requests)
                        )
                finally:
                    browser.close()

            print(
                "模板已导入并创建独立副本；工作流运行成功，"
                "进度 API、运行详情 API 与详情页均可查看预期输出。"
            )
            print(
                "详情日志请求记录："
                + json.dumps(
                    {
                        "url": initial_logs.url,
                        "status": initial_logs.status,
                        "response": initial_payload,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            print(
                "空日志验证："
                + json.dumps(
                    {
                        "url": empty_logs.url,
                        "status": empty_logs.status,
                        "response": empty_payload,
                        "empty_state": "没有符合条件的步骤日志。",
                        "console_errors": browser_errors,
                        "failed_responses": failed_responses,
                        "failed_requests": failed_requests,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"工作流模板冒烟验证失败：{error}") from error
