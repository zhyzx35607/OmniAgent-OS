#!/usr/bin/env python3
"""通过真实 CLI 验证已保存运行产物的导出。"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DESCRIPTION_NAME = "运行产物说明.md"
EXPECTED_ARTIFACTS = {
    "brief.txt": "Launch is scheduled for 18 June.\n",
    "release.md": "# Release update\nReady to publish.\n",
}


def _environment() -> dict[str, str]:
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
    ):
        environment.pop(name, None)
    return environment


def _invoke_cli(
    arguments: list[str], environment: dict[str, str], cwd: Path
) -> tuple[subprocess.CompletedProcess[str], str]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    return completed, shlex.join(command)


def _run_cli(
    arguments: list[str], environment: dict[str, str], cwd: Path
) -> str:
    completed, command = _invoke_cli(arguments, environment, cwd)
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令失败（退出码 {completed.returncode}）：{command}\n"
            f"{completed.stderr.strip() or completed.stdout.strip()}"
        )
    return completed.stdout


def _parse_json_object(value: str | bytes, source: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AssertionError(f"{source} 未包含有效 JSON") from error
    assert isinstance(parsed, dict), f"{source} 未包含 JSON 对象"
    return parsed


def _write_workflow(path: Path, workflow: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(workflow, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _create_run(
    workflow_path: Path,
    *,
    stores: list[str],
    environment: dict[str, str],
    cwd: Path,
) -> str:
    output = _run_cli(
        [
            "run-replay",
            "create",
            "--workflow",
            str(workflow_path),
            *stores,
        ],
        environment,
        cwd,
    )
    created = _parse_json_object(output, "创建命令输出")
    run_id = created.get("run_id")
    assert isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id), (
        "创建命令未返回有效的运行 ID"
    )
    assert created.get("status") == "succeeded", "冒烟工作流未成功完成"
    return run_id


def _listed_files(output: str) -> list[str]:
    lines = output.splitlines()
    try:
        inventory_index = lines.index("文件清单：")
    except ValueError as error:
        raise AssertionError("CLI 输出缺少文件清单") from error
    return [line[2:] for line in lines[inventory_index + 1 :] if line.startswith("- ")]


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    environment = _environment()

    with tempfile.TemporaryDirectory(
        prefix="run-artifact-export-", dir=temporary_root
    ) as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"
        stores = ["--runs", str(runs), "--artifacts", str(artifacts)]

        artifact_workflow = temporary_dir / "artifacts-workflow.json"
        _write_workflow(
            artifact_workflow,
            {
                "schema_version": 1,
                "id": "artifact-export-smoke",
                "name": "产物导出冒烟测试",
                "max_concurrency": 1,
                "tasks": [
                    {
                        "id": "write_brief",
                        "payload": {
                            "operation": "write_file",
                            "filename": "brief.txt",
                            "input": EXPECTED_ARTIFACTS["brief.txt"],
                        },
                    },
                    {
                        "id": "write_release_notes",
                        "payload": {
                            "operation": "write_file",
                            "filename": "release.md",
                            "input": EXPECTED_ARTIFACTS["release.md"],
                        },
                    },
                ],
            },
        )
        run_id = _create_run(
            artifact_workflow,
            stores=stores,
            environment=environment,
            cwd=temporary_dir,
        )

        output_directory = temporary_dir / "exported-artifacts"
        export_result, export_command = _invoke_cli(
            [
                "run-replay",
                "export-artifacts",
                run_id,
                "--output",
                str(output_directory),
                *stores,
            ],
            environment,
            temporary_dir,
        )
        if export_result.returncode:
            raise RuntimeError(
                f"CLI 命令失败（退出码 {export_result.returncode}）：{export_command}\n"
                f"{export_result.stderr.strip() or export_result.stdout.strip()}"
            )
        export_output = export_result.stdout
        assert f"已导出运行 {run_id} 的 2 个产物。" in export_output, (
            f"CLI 未报告正确的产物导出数量：{export_output.strip()}"
        )
        expected_file_names = [*EXPECTED_ARTIFACTS, DESCRIPTION_NAME]
        assert _listed_files(export_output) == expected_file_names, (
            "CLI 输出的文件清单不匹配"
        )
        for filename, expected_content in EXPECTED_ARTIFACTS.items():
            exported_path = output_directory / filename
            assert exported_path.is_file(), f"导出文件未生成：{filename}"
            assert exported_path.read_bytes() == expected_content.encode("utf-8"), (
                f"导出文件内容不匹配：{filename}"
            )

        description_path = output_directory / DESCRIPTION_NAME
        assert description_path.is_file(), "产物说明文件未生成"
        description = description_path.read_text(encoding="utf-8")
        assert description.startswith("# 任务运行产物说明\n"), "产物说明标题不正确"
        assert f"- 运行 ID：{run_id}" in description, "产物说明运行 ID 不匹配"
        assert "- 任务：产物导出冒烟测试" in description, "产物说明工作流名称不匹配"
        assert "- 运行状态：成功" in description, "产物说明运行状态不正确"
        assert "- 可导出产物数量：2" in description, "产物说明产物数量不正确"
        for filename, task_id in (
            ("brief.txt", "write_brief"),
            ("release.md", "write_release_notes"),
        ):
            assert f"- `{filename}`（步骤 `{task_id}`）" in description, (
                f"产物说明清单缺少 {filename}"
            )
        assert set(path.name for path in output_directory.iterdir()) == set(
            expected_file_names
        ), "导出目录中包含非预期文件"

        no_artifact_workflow = temporary_dir / "no-artifacts-workflow.json"
        _write_workflow(
            no_artifact_workflow,
            {
                "schema_version": 1,
                "id": "artifact-export-empty-smoke",
                "tasks": [
                    {
                        "id": "plain_result",
                        "payload": {"operation": "copy", "input": "No files here."},
                    }
                ],
            },
        )
        no_artifact_run_id = _create_run(
            no_artifact_workflow,
            stores=stores,
            environment=environment,
            cwd=temporary_dir,
        )
        empty_output_directory = temporary_dir / "empty-export"
        empty_export_output = _run_cli(
            [
                "run-replay",
                "export-artifacts",
                no_artifact_run_id,
                "--output",
                str(empty_output_directory),
                *stores,
            ],
            environment,
            temporary_dir,
        )
        assert f"运行 {no_artifact_run_id} 没有可导出的产物。" in empty_export_output, (
            "无产物运行缺少清晰提示"
        )
        assert _listed_files(empty_export_output) == [DESCRIPTION_NAME], (
            "无产物运行的 CLI 文件清单不正确"
        )
        empty_description = empty_output_directory / DESCRIPTION_NAME
        assert empty_description.is_file(), "无产物运行未生成说明文件"
        empty_text = empty_description.read_text(encoding="utf-8")
        assert "- 可导出产物数量：0" in empty_text, "无产物说明数量不正确"
        assert "- 本次运行没有可导出的文件产物。" in empty_text, (
            "无产物说明缺少清晰提示"
        )
        assert list(empty_output_directory.iterdir()) == [empty_description], (
            "无产物运行导出了非预期文件"
        )

        missing_run_id = "f" * 32
        missing_output_directory = temporary_dir / "missing-run-export"
        missing_result, command = _invoke_cli(
            [
                "run-replay",
                "export-artifacts",
                missing_run_id,
                "--output",
                str(missing_output_directory),
                *stores,
            ],
            environment,
            temporary_dir,
        )
        assert missing_result.returncode != 0, f"缺失运行导出意外成功：{command}"
        error_payload = _parse_json_object(missing_result.stderr, "缺失运行导出的错误提示")
        assert "未找到运行记录" in error_payload.get("error", ""), (
            "缺失运行导出缺少清晰的中文提示"
        )
        assert not missing_output_directory.exists(), "缺失运行导出错误地创建了输出目录"

        print(f"实际导出命令：{export_command}")
        print(f"实际导出输出：\n{export_output.rstrip()}")

    print("run-replay artifact export smoke test passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"run-replay artifact export smoke failed: {error}") from error
