#!/usr/bin/env python3
"""在真实浏览器中配置表单并提交两次本地工作流。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "examples/workflow_forms/file-summary.json"
sys.path.insert(0, str(ROOT / "src"))


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise SystemExit(
            "浏览器冒烟需要 Playwright 和 Chromium。请安装 `.[dev,browser]`，"
            "再运行 `python3 -m playwright install chromium`。"
        ) from error

    temporary_root = ROOT / ".tmp"
    temporary_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="workflow-forms-", dir=temporary_root) as temp:
        data_dir = Path(temp) / "workspace"
        environment = os.environ.copy()
        environment["TMPDIR"] = str(temporary_root.resolve())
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
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                page.set_default_timeout(10000)

                page.goto(base + "/folder-tasks")
                recipe = page.locator("#recipe-library .recipe-choice-button").filter(
                    has_text="本地文件摘要"
                )
                recipe.wait_for()
                recipe.click()
                page.locator("#recipe-form-configure").click()
                page.wait_for_url("**/workflow-forms/file-summary/configure")

                configure_field(
                    page,
                    "document",
                    "多行文本",
                    "待整理文件",
                    "粘贴文件正文。",
                    "默认正文：请替换后启动。",
                    True,
                )
                configure_field(
                    page, "style", "选项", "摘要风格", "选择整理风格。", "brief", True
                )
                page.locator(
                    '.configure-field[data-variable="style"] [data-options]'
                ).fill("简洁摘要 = brief\n要点清单 = bullets")
                configure_field(page, "count", "数字", "要点数量", "控制要点数。", "3", True)
                configure_field(
                    page, "title", "单行文本", "成果标题", "用于说明本次摘要。", "文件摘要", False
                )
                page.locator("#save-form").click()
                page.get_by_text("表单配置已保存。", exact=False).wait_for()
                page.reload()
                page.locator(
                    '.configure-field[data-variable="style"] .field-kind'
                ).wait_for()
                assert page.locator(
                    '.configure-field[data-variable="style"] [data-property="default"]'
                ).input_value() == "brief"
                assert "要点清单 = bullets" in page.locator(
                    '.configure-field[data-variable="style"] [data-options]'
                ).input_value()
                assert page.locator(
                    '.configure-field[data-variable="count"] .field-kind'
                ).input_value() == "number"

                page.locator("#preview-link").click()
                page.wait_for_url("**/workflow-forms/file-summary")
                assert page.locator('[name="document"]').input_value() == "默认正文：请替换后启动。"
                assert page.locator('[name="count"]').input_value() == "3"
                assert "粘贴文件正文。" in page.locator("body").inner_text()

                document = page.locator('[name="document"]')
                document.fill("")
                page.locator("#submit-form").click()
                assert document.evaluate("element => element.validity.valueMissing")
                assert document.evaluate("element => Boolean(element.validationMessage)")

                runs = []
                groups = [
                    {
                        "document": "第一组输入的独特文件正文。第一组补充事实。",
                        "style": "bullets",
                        "count": "4",
                        "title": "甲组成果",
                        "expected": "第一组输入的独特文件正文。",
                    },
                    {
                        "document": "第二组输入的独特文件正文。第二组补充说明。",
                        "style": "brief",
                        "count": "2",
                        "title": "乙组成果",
                        "expected": "第二组输入的独特文件正文。",
                    },
                ]
                for group in groups:
                    page.goto(base + "/workflow-forms/file-summary")
                    page.locator('[name="document"]').fill(group["document"])
                    page.locator('[name="style"]').select_option(group["style"])
                    page.locator('[name="count"]').fill(group["count"])
                    page.locator('[name="title"]').fill(group["title"])
                    page.locator("#submit-form").click()
                    page.locator("#approve-form-run").wait_for(state="visible")
                    assert "审批" in page.locator("#approval-note").inner_text()
                    assert page.locator("#run-id-line").is_hidden()
                    page.locator("#approve-form-run").click()
                    page.wait_for_url(re.compile(r".*/folder-tasks\?run_id=[a-f0-9]{32}(?:&.*)?"))
                    run_id = page.url.split("run_id=", 1)[1].split("&", 1)[0]
                    preview = page.locator("#document-detail .preview-content")
                    preview.wait_for()
                    assert group["expected"] in preview.inner_text()
                    runs.append((run_id, group))

                assert runs[0][0] != runs[1][0]
                for run_id, group in runs:
                    detail = get_json(base + f"/api/runs/{run_id}")
                    assert detail["status"] == "completed"
                    assert len(detail["documents"]) == 1
                    assert group["expected"] in detail["documents"][0]["output"]

                from omniagent.task_recipes import TaskRecipeStore
                from omniagent.trace import EventLedger

                history = TaskRecipeStore(data_dir / "task-recipes").run_history("file-summary")
                assert {record["run_id"] for record in history} == {run[0] for run in runs}
                assert len(history) == 2
                trace = EventLedger(data_dir / "task-recipe-traces.sqlite")
                for run_id, group in runs:
                    completed = next(
                        event for event in trace.events(run_id) if event.kind == "llm.completed"
                    )
                    prompt = completed.payload["prompt"]
                    assert group["style"] in prompt
                    assert group["count"] in prompt
                    assert group["title"] in prompt

                browser.close()
                print("浏览器冒烟通过：四类字段已保存并重开，必填校验、默认值、选项映射、审批和两条真实运行均符合预期。")
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    return 0


def configure_field(page, variable, kind, label, description, default, required):
    field = page.locator(f'.configure-field[data-variable="{variable}"]')
    field.locator(".field-kind").select_option(label=kind)
    field.locator('[data-property="label"]').fill(label)
    field.locator('[data-property="description"]').fill(description)
    field.locator('[data-property="default"]').fill(default)
    required_input = field.locator('[data-property="required"]')
    if required:
        required_input.check()
    else:
        required_input.uncheck()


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
        raise RuntimeError(f"文件任务工作区未能启动：{line}{output}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def get_json(url: str) -> dict:
    request = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            return json.loads(response.read())
    except HTTPError as error:
        raise RuntimeError(f"读取真实运行详情失败（HTTP {error.code}）。") from error


if __name__ == "__main__":
    raise SystemExit(main())
