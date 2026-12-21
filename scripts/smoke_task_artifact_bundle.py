#!/usr/bin/env python3
"""Verify real local task archives, including a failed run without artifacts."""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = {"index.html", "任务结果.md", "文件清单.md", "manifest.json"}
ARTIFACTS = {"summary.md", "combined.csv", "chart.svg", "chart.png"}


def run_cli(arguments: list[str], environment: dict[str, str], expected_code: int = 0) -> str:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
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
    if result.returncode != expected_code:
        raise RuntimeError(
            f"CLI 退出码应为 {expected_code}，实际为 {result.returncode}：{' '.join(command)}\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def verify_archive(archive_path: Path, output: Path, run: dict, instruction: str) -> None:
    expected_artifacts = ARTIFACTS if run["status"] == "completed" else set()
    if {item["path"] for item in run["artifacts"]} != expected_artifacts:
        raise RuntimeError("真实任务未生成预期的成果列表")
    state_path = output / ".runtime" / "runs" / run["run_id"] / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        if archive.testzip() is not None:
            raise RuntimeError("ZIP 完整性校验失败")
        if set(names) != DOCUMENTS | expected_artifacts or len(names) != len(set(names)):
            raise RuntimeError(f"归档条目不符合预期：{names}")
        index = archive.read("index.html").decode("utf-8")
        report = archive.read("任务结果.md").decode("utf-8")
        file_list = archive.read("文件清单.md").decode("utf-8")
        manifest = json.loads(archive.read("manifest.json"))
        expected_metadata = {
            "schema_version": 1,
            "run_id": run["run_id"],
            "status": run["status"],
            "execution": "local",
            "instruction": instruction,
        }
        if any(manifest.get(key) != value for key, value in expected_metadata.items()):
            raise RuntimeError("归档清单缺少正确的任务身份、指令或运行状态")
        documents = manifest["documents"]
        if [
            (item["path"], item["status"], item["error"]) for item in documents
        ] != [
            (item["path"], item["status"], item.get("error")) for item in state["documents"]
        ]:
            raise RuntimeError("归档清单未保留真实文档执行结果")
        status_label = "已完成" if expected_artifacts else "失败"
        for expected in (run["run_id"], instruction, f"<strong>{status_label}</strong>"):
            if expected not in index:
                raise RuntimeError(f"离线索引缺少任务身份、指令或状态：{expected}")
        for expected in (
            run["run_id"], instruction, f"运行状态：{status_label}",
            "## 任务摘要", "## 结果摘要", "## 文档执行结果",
        ):
            if expected not in report:
                raise RuntimeError(f"归档任务结果缺少：{expected}")
        artifacts = manifest["artifacts"]
        if {item["path"] for item in artifacts} != expected_artifacts:
            raise RuntimeError("JSON 清单未准确列出实际归档的成果")
        if len(artifacts) != len(expected_artifacts):
            raise RuntimeError("JSON 清单包含重复成果")
        for artifact in artifacts:
            path = artifact["path"]
            content = archive.read(path)
            if content != (output / path).read_bytes() or artifact["size"] != len(content):
                raise RuntimeError(f"归档成果与真实任务输出的字节或大小不一致：{path}")
            if f"`{path}`" not in file_list or f"{len(content)} 字节" not in file_list:
                raise RuntimeError(f"中文文件清单缺少成果路径或大小：{path}")
            if f'href="{path}"' not in index:
                raise RuntimeError(f"离线索引缺少包内相对成果链接：{path}")
        if expected_artifacts:
            if not documents or any(item["status"] != "succeeded" for item in documents):
                raise RuntimeError("成功任务未保存成功的文档执行结果")
            summary = archive.read("summary.md").decode("utf-8").strip()
            if manifest["summary"] != summary or summary not in report:
                raise RuntimeError("归档摘要与真实 CSV 任务摘要不一致")
            if "合并总行数：3" not in summary or "- `amount`：35" not in summary:
                raise RuntimeError("真实 CSV 任务摘要未保留三行数据和金额合计 35")
            rows = list(csv.DictReader(io.StringIO(archive.read("combined.csv").decode("utf-8"))))
            if len(rows) != 3 or sum(int(row["amount"]) for row in rows) != 35:
                raise RuntimeError("归档合并表格内容不正确")
            if not archive.read("chart.png").startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("归档未保留有效的 PNG 图表")
        else:
            if "任务尚未成功完成" not in index or "没有可交付" not in index:
                raise RuntimeError("无产物离线索引缺少未完成状态或无成果提示")
            if not documents or not any(item["error"] for item in documents):
                raise RuntimeError("无产物归档未保留真实失败原因")
            if "## 无产物说明" not in report or "没有可交付" not in report:
                raise RuntimeError("无产物归档缺少明确的任务结果说明")
            if "清单为空" not in file_list or artifacts != []:
                raise RuntimeError("无产物归档未明确保存空清单")


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["TMPDIR"] = str(temporary_root)
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    instruction = "合并 CSV，汇总销售金额并生成图表。"
    with tempfile.TemporaryDirectory(
        prefix="task-artifact-bundle-", dir=temporary_root,
    ) as temporary:
        work = Path(temporary)
        first = work / "first.csv"
        first.write_text("item,amount\nAlpha,10\nBeta,20\n", encoding="utf-8")
        second = work / "second.csv"
        second.write_text("item,amount\nGamma,5\n", encoding="utf-8")
        invalid = work / "invalid.csv"
        invalid.write_text("item,amount\nGamma,5,unexpected\n", encoding="utf-8")
        instruction_path = work / "instruction.md"
        instruction_path.write_text(instruction, encoding="utf-8")
        for label, attachment, status, expected_code in (
            ("成功任务", second, "completed", 0),
            ("无产物失败任务", invalid, "failed", 1),
        ):
            output = work / status
            run = json.loads(run_cli([
                "file-tasks", "run", "--execution", "local",
                "--file", str(first), "--file", str(attachment),
                "--instruction-file", str(instruction_path), "--out", str(output),
            ], environment, expected_code))
            if run["status"] != status or run["execution"] != "local" or not run["run_id"]:
                raise RuntimeError(f"真实本地任务未达到预期状态：{run}")
            data_dir = output / ".runtime"
            state_path = data_dir / "runs" / run["run_id"] / "state.json"
            saved_state = state_path.read_bytes()
            archive_path = work / "exports" / f"{status}.zip"
            exported = run_cli([
                "folder-tasks", "results", "bundle", run["run_id"], str(archive_path),
                "--data-dir", str(data_dir),
            ], environment)
            if "任务成果归档已导出" not in exported or not archive_path.is_file():
                raise RuntimeError("归档 CLI 未明确报告导出成功或未创建 ZIP")
            if state_path.read_bytes() != saved_state:
                raise RuntimeError("归档 CLI 修改了原始运行记录")
            verify_archive(archive_path, output, run, instruction)
            print(f"{label}归档验证通过：run_id={run['run_id']}，status={status}")
    print(
        "真实 CLI 任务、成果字节、任务摘要、执行结果及归档内无产物说明验证通过"
        "（临时数据已清理）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
