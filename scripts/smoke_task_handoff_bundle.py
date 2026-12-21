#!/usr/bin/env python3
"""通过正式 CLI 和 Chromium 验证可离线浏览的任务交接包。"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

ROOT = Path(__file__).resolve().parents[1]
INDEX_NAME = "index.html"
NESTED_ARTIFACT = "交付资料/项目总结.md"
MISSING_ARTIFACT = "交付资料/待补充.pdf"
DECLARED_SOURCE_STEP = "交付资料整理"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SECRET_ENV_VARS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OMNIAGENT_API_KEY",
)


def save_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def chromium_executable(playwright) -> Path:
    override = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
    if override:
        executable = Path(override).expanduser().resolve()
        if not executable.is_file():
            raise RuntimeError(f"指定的 Chromium 不存在：{executable}")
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
    raise RuntimeError(
        "未找到缓存 Chromium；请设置 PLAYWRIGHT_BROWSERS_PATH 或 "
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE。脚本不会下载或安装浏览器。"
    )


def run_export_cli(data_dir: Path, archive_path: Path, directory: Path, report: dict) -> None:
    command = [
        sys.executable,
        "-m",
        "omniagent.cli",
        "folder-tasks",
        "results",
        "bundle",
        report["run_id"],
        str(archive_path),
        "--data-dir",
        str(data_dir),
    ]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    canary = "synthetic-handoff-credential-7f93c1"
    for name in SECRET_ENV_VARS:
        environment.pop(name, None)
    environment["OPENAI_API_KEY"] = canary
    environment["OMNIAGENT_API_KEY"] = canary
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
    )
    stdout_path = directory / "cli.stdout.txt"
    stderr_path = directory / "cli.stderr.txt"
    stdout_path.write_text(result.stdout, encoding="utf-8")
    stderr_path.write_text(result.stderr, encoding="utf-8")
    report["cli"] = {
        "command": command,
        "return_code": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "stdout_file": str(stdout_path),
        "stderr_file": str(stderr_path),
    }
    if result.returncode != 0:
        raise RuntimeError(
            f"正式归档 CLI 退出码为 {result.returncode}：\n{result.stdout}\n{result.stderr}"
        )
    if "任务成果归档已导出" not in result.stdout or not archive_path.is_file():
        raise RuntimeError("正式归档 CLI 未明确报告成功或未创建 ZIP。")


def verify_archive(
    archive_path: Path,
    moved_root: Path,
    run: dict,
    instruction: str,
    report: dict,
) -> dict:
    artifacts = {item["path"]: item for item in run["artifacts"]}
    expected_names = {"任务结果.md", "文件清单.md", "manifest.json", INDEX_NAME, *artifacts}
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if archive.testzip() is not None:
            raise RuntimeError("交接包 ZIP 完整性校验失败。")
        if len(names) != len(set(names)) or set(names) != expected_names:
            raise RuntimeError(f"交接包条目不符合预期：{names}")
        manifest = json.loads(archive.read("manifest.json"))
        if manifest.get("run_id") != run["run_id"] or manifest.get("execution") != "local":
            raise RuntimeError("交接包清单没有保留真实任务身份和本地执行方式。")
        if manifest.get("instruction") != instruction:
            raise RuntimeError("交接包清单没有保留原始任务指令。")
        if manifest.get("status") != "failed":
            raise RuntimeError("交接包没有保留合成的未完成任务状态。")
        manifest_artifacts = {item["path"]: item for item in manifest.get("artifacts", [])}
        if set(manifest_artifacts) != set(artifacts):
            raise RuntimeError("JSON 清单未准确列出已登记且可读取的成果。")
        missing_artifacts = {
            item["path"]: item for item in manifest.get("missing_artifacts", [])
        }
        missing = missing_artifacts.get(MISSING_ARTIFACT)
        if missing is None or missing.get("status") != "missing":
            raise RuntimeError("交接包清单没有明确记录声明但缺失的成果。")
        if not missing.get("missing_reason"):
            raise RuntimeError("缺失成果没有提供明确的缺失原因。")
        if MISSING_ARTIFACT in names or MISSING_ARTIFACT in manifest_artifacts:
            raise RuntimeError("已声明但缺失的成果被错误打入交接包。")
        if "未登记/凭据诱饵.txt" in names:
            raise RuntimeError("未登记的诱饵文件被错误打入交接包。")

        contents = {name: archive.read(name) for name in names}
        for name in ("任务结果.md", "文件清单.md", INDEX_NAME):
            text = contents[name].decode("utf-8")
            if MISSING_ARTIFACT not in text or "缺失" not in text:
                raise RuntimeError(f"{name} 没有明确显示缺失成果路径和提示。")
            if missing["missing_reason"] not in text:
                raise RuntimeError(f"{name} 没有显示缺失成果原因。")
        for name in ("任务结果.md", INDEX_NAME):
            if "任务尚未成功完成" not in contents[name].decode("utf-8"):
                raise RuntimeError(f"{name} 没有明确显示任务尚未成功完成。")
        canary = b"synthetic-handoff-credential-7f93c1"
        if any(canary in content for content in contents.values()):
            raise RuntimeError("合成凭据泄漏到了交接包。")
        for path, artifact in artifacts.items():
            content = contents[path]
            target = moved_root.joinpath(*PurePosixPath(path).parts)
            if not target.is_file() or target.read_bytes() != content:
                raise RuntimeError(f"搬移后成果与 ZIP 原始字节不一致：{path}")
            if artifact["size"] != len(content) or manifest_artifacts[path]["size"] != len(content):
                raise RuntimeError(f"清单中的成果大小不正确：{path}")
        if not contents[NESTED_ARTIFACT].decode("utf-8").startswith("# 项目总结"):
            raise RuntimeError("归档内中文嵌套成果内容不正确。")
        if not contents["chart.png"].startswith(PNG_SIGNATURE):
            raise RuntimeError("真实任务 PNG 成果缺少有效的 PNG 文件签名。")

    report["archive_entries"] = names
    report["checks"].extend([
        "正式 CLI ZIP 包含顶层离线索引、真实登记成果和任务说明",
        "中文嵌套成果字节一致，缺失声明及未登记诱饵均未入包",
        "合成凭据未泄漏，清单路径和文件大小与归档内容一致",
    ])
    return contents


def file_target_from_href(href: str, root: Path) -> Path | None:
    parsed = urlparse(href)
    if parsed.scheme != "file":
        return None
    target = Path(url2pathname(unquote(parsed.path))).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def verify_browser(moved_root: Path, run: dict, report: dict) -> None:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    index = moved_root / INDEX_NAME
    if not index.is_file():
        raise RuntimeError(f"搬移后的交接包缺少顶层离线索引：{index}")
    network_requests: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    report["network_requests"] = network_requests
    report["console_errors"] = console_errors
    report["page_errors"] = page_errors

    with sync_playwright() as playwright:
        executable = chromium_executable(playwright)
        report["chromium_executable"] = str(executable)
        browser = playwright.chromium.launch(executable_path=str(executable))
        try:
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            page.on("console", lambda message: console_errors.append(message.text)
                    if message.type == "error" else None)
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("request", lambda request: network_requests.append(request.url)
                    if not request.url.startswith("file:") else None)
            page.goto(index.as_uri(), wait_until="domcontentloaded", timeout=15000)
            if not page.url.startswith("file:"):
                raise RuntimeError(f"Chromium 没有通过 file:// 打开离线索引：{page.url}")
            body_text = page.locator("body").inner_text()
            if run["run_id"] not in body_text or NESTED_ARTIFACT not in body_text:
                raise RuntimeError("离线索引未显示真实运行编号和中文嵌套成果。")
            if (
                "任务尚未成功完成" not in body_text
                or MISSING_ARTIFACT not in body_text
                or "缺失" not in body_text
            ):
                raise RuntimeError("离线索引未明确显示任务未完成状态和缺失成果。")

            anchors = page.locator("a[href]").evaluate_all(
                "nodes => nodes.map(node => ({href: node.href, text: node.innerText.trim()}))"
            )
            local_targets: dict[Path, dict] = {}
            for anchor in anchors:
                target = file_target_from_href(anchor["href"], moved_root)
                if target is not None and target.is_file():
                    local_targets[target] = anchor
            expected_targets = {
                moved_root.joinpath(*PurePosixPath(artifact["path"]).parts).resolve(): artifact[
                    "path"
                ]
                for artifact in run["artifacts"]
            }
            missing_links = [path for target, path in expected_targets.items()
                             if target not in local_targets]
            if missing_links:
                raise RuntimeError(f"离线索引缺少可用的相对成果链接：{missing_links}")

            for target, artifact_path in expected_targets.items():
                linked_page = context.new_page()
                linked_page.on("request", lambda request: network_requests.append(request.url)
                               if not request.url.startswith("file:") else None)
                if target.suffix == ".csv":
                    with linked_page.expect_download(timeout=15000) as pending_download:
                        try:
                            linked_page.goto(target.as_uri(), timeout=15000)
                        except PlaywrightError as error:
                            if "Download is starting" not in str(error):
                                raise
                    download = pending_download.value
                    download_path = download.path()
                    if (
                        download.failure()
                        or download_path is None
                        or Path(download_path).read_bytes() != target.read_bytes()
                    ):
                        raise RuntimeError(f"Chromium 离线成果下载字节不一致：{artifact_path}")
                else:
                    linked_page.goto(target.as_uri(), wait_until="domcontentloaded", timeout=15000)
                    if not linked_page.url.startswith("file:"):
                        raise RuntimeError(
                            f"Chromium 离线成果没有通过 file:// 打开：{artifact_path}"
                        )
                if not target.is_file():
                    raise RuntimeError(f"Chromium 无法打开离线成果链接：{artifact_path}")
                linked_page.close()

            if network_requests:
                raise RuntimeError(f"离线索引或成果触发了网络请求：{network_requests}")
            if console_errors or page_errors:
                raise RuntimeError(
                    f"浏览器错误：console={console_errors}，page={page_errors}"
                )
            screenshot = moved_root.parent / "handoff-index.png"
            page.screenshot(path=str(screenshot), full_page=True)
            report["screenshot"] = str(screenshot)
            report["checks"].extend([
                "真实 Chromium 从搬移后的 file:// 目录打开索引和全部成果链接",
                "离线浏览没有外部网络请求、控制台错误或页面脚本异常",
            ])
        finally:
            browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        metavar="目录",
        help="保留任务数据、CLI 输出、解压目录、截图与 result.json 的证据目录。",
    )
    arguments = parser.parse_args()
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    directory = arguments.output_dir or Path(
        tempfile.mkdtemp(prefix="task-handoff-bundle-", dir=temporary_root)
    )
    directory = directory.expanduser().resolve()
    if not directory.is_relative_to(temporary_root):
        parser.error(f"证据目录必须位于 $TMPDIR（{temporary_root}）下。")
    directory.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(temporary_root)
    tempfile.tempdir = str(temporary_root)
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "src"))

    report = {
        "status": "running",
        "output_dir": str(directory),
        "checks": [],
        "cli": None,
        "network_requests": [],
        "console_errors": [],
        "page_errors": [],
    }
    try:
        from omniagent.file_tasks.local_csv import GeneratedFile
        from omniagent.folder_tasks.manager import FolderTaskManager

        data_dir = directory / "data"
        manager = FolderTaskManager(data_dir)
        attachments = [
            {
                "path": "一月.csv",
                "media_type": "text/csv",
                "content_base64": base64.b64encode(
                    "地区,金额\n华北,12\n".encode()
                ).decode("ascii"),
            },
            {
                "path": "二月.csv",
                "media_type": "text/csv",
                "content_base64": base64.b64encode(
                    "地区,金额\n华南,23\n".encode()
                ).decode("ascii"),
            },
        ]
        instruction = "合并两份 CSV 并交付中文项目总结、汇总表格和图表。"
        run = manager.start_run(
            instruction,
            attachments=attachments,
            execution="local",
            declared_artifacts=[
                {
                    "path": NESTED_ARTIFACT,
                    "display_name": "项目总结",
                    "source_step": DECLARED_SOURCE_STEP,
                },
                {
                    "path": MISSING_ARTIFACT,
                    "display_name": "待补充 PDF",
                    "source_step": DECLARED_SOURCE_STEP,
                },
            ],
        )
        run_id = run["run_id"]
        manager.wait(run_id, timeout=30)
        run = manager.get_run(run_id)
        if run["status"] != "completed" or run["execution"] != "local":
            raise RuntimeError(f"真实本地任务没有成功完成：{run}")
        original_artifacts = []
        for artifact in run["artifacts"]:
            content, _, media_type = manager.artifact_content(run_id, artifact["id"])
            original_artifacts.append(GeneratedFile(artifact["path"], media_type, content))
        nested_content = (
            "# 项目总结\n\n"
            "本次交接包由真实本地任务导出，中文嵌套路径应在解压搬移后保持可用。\n"
        ).encode()
        manager._store_file_artifacts(
            run_id,
            [
                *original_artifacts,
                GeneratedFile(NESTED_ARTIFACT, "text/markdown", nested_content),
            ],
            source_step=DECLARED_SOURCE_STEP,
        )
        run = manager.get_run(run_id)
        if run["declared_artifacts"][0]["status"] != "completed":
            raise RuntimeError("已生成的嵌套成果未完成登记。")
        if run["declared_artifacts"][1]["status"] != "missing":
            raise RuntimeError("预期缺失成果没有保留 missing 状态。")
        manager._set_document(
            run_id,
            run["documents"][0]["id"],
            "failed",
            {
                "type": "synthetic_incomplete",
                "message": "合成交接验证保留已有成果，任务尚未完成",
            },
        )
        run = manager.get_run(run_id)
        if run["status"] != "failed":
            raise RuntimeError(f"合成交接任务没有持久化为未完成状态：{run}")
        report["run_id"] = run_id
        report["run_status"] = run["status"]
        report["data_dir"] = str(data_dir)
        save_json(directory / "run.json", run)

        decoy = data_dir / "runs" / run_id / "workspace" / "未登记" / "凭据诱饵.txt"
        decoy.parent.mkdir(parents=True, exist_ok=True)
        decoy.write_text(
            "OPENAI_API_KEY=synthetic-handoff-credential-7f93c1\n",
            encoding="utf-8",
        )
        report["unregistered_decoy"] = str(decoy)
        archive_path = directory / "handoff.zip"
        run_export_cli(data_dir, archive_path, directory, report)

        extracted_before = directory / "extracted-before-move"
        extracted_after = directory / "relocated" / "交接包"
        extracted_before.mkdir()
        with zipfile.ZipFile(archive_path) as archive:
            archive.extractall(extracted_before)
        extracted_after.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(extracted_before), str(extracted_after))
        report["relocated_bundle"] = str(extracted_after)
        verify_archive(archive_path, extracted_after, run, instruction, report)
        verify_browser(extracted_after, run, report)
        report["status"] = "passed"
        print("通过：真实本地任务、CLI 交接包、中文嵌套成果、移动后离线索引与全部链接。")
        print("外部网络请求：0；合成凭据泄漏：0；未登记诱饵入包：0。")
        return 0
    except Exception as error:
        report["status"] = "failed"
        report["error"] = str(error)
        report["traceback"] = traceback.format_exc()
        print(f"失败：任务交接包冒烟验证未通过：{error}", file=sys.stderr)
        return 1
    finally:
        save_json(directory / "result.json", report)
        print(f"证据目录：{directory}")
        print(f"验证报告：{directory / 'result.json'}")


if __name__ == "__main__":
    raise SystemExit(main())
