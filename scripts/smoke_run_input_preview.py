#!/usr/bin/env python3
"""通过真实 CLI 验证已保存工作流的输入预览只读。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_ID = "run-input-preview-smoke"


def _tree_snapshot(root: Path) -> dict[str, tuple[str, bytes | None]]:
    snapshot = {".": ("directory", None)}
    for path in sorted(root.rglob("*")):
        relative_path = path.relative_to(root).as_posix()
        if path.is_symlink():
            snapshot[relative_path] = ("symlink", os.fsencode(os.readlink(path)))
        elif path.is_dir():
            snapshot[relative_path] = ("directory", None)
        else:
            snapshot[relative_path] = ("file", path.read_bytes())
    return snapshot


def _run_preview(
    environment: dict[str, str], workspace: Path, data_dir: Path, *arguments: str
) -> subprocess.CompletedProcess[str]:
    before = _tree_snapshot(data_dir)
    command = [
        sys.executable,
        "-m",
        "omniagent.cli",
        "workflow-preview",
        *arguments,
        "--data-dir",
        str(data_dir),
    ]
    result = subprocess.run(
        command,
        cwd=workspace,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    after = _tree_snapshot(data_dir)
    if after != before:
        raise RuntimeError(
            f"Preview changed the data directory for arguments {arguments!r}: "
            f"before={sorted(before)!r}, after={sorted(after)!r}"
        )
    return result


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _require_success(result: subprocess.CompletedProcess[str], label: str) -> str:
    if result.returncode != 0:
        raise RuntimeError(
            f"{label} failed ({result.returncode}): "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result.stdout


def _require_failure(
    result: subprocess.CompletedProcess[str], expected_message: str, label: str
) -> None:
    if result.returncode == 0:
        raise RuntimeError(f"{label} unexpectedly succeeded: {result.stdout!r}")
    if expected_message not in result.stderr:
        raise RuntimeError(
            f"{label} did not report {expected_message!r}: "
            f"{result.stderr.strip() or result.stdout.strip()}"
        )


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)

    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(
        prefix="run-input-preview-smoke-", dir=temporary_root
    ) as temporary:
        workspace = Path(temporary)
        isolated_tmp = workspace / "tmp"
        isolated_tmp.mkdir()
        environment["TMPDIR"] = str(isolated_tmp)

        data_dir = workspace / "data"
        definition = {
            "schema_version": 1,
            "id": WORKFLOW_ID,
            "name": "本地输入预览",
            "description": "验证必填和默认输入的解析结果。",
            "source_run_id": "preview-fixture-run",
            "max_concurrency": 1,
            "tasks": [
                {
                    "id": "collect",
                    "payload": {"operation": "copy", "input": "占位主题"},
                },
                {
                    "id": "polish",
                    "depends_on": ["collect"],
                    "payload": {"operation": "append", "suffix": "！"},
                },
            ],
            "input_fields": [
                {
                    "task_id": "collect",
                    "name": "topic",
                    "label": "主题",
                    "description": "需要整理的主题。",
                    "kind": "text",
                    "required": True,
                    "default": None,
                    "options": [],
                },
                {
                    "task_id": "polish",
                    "name": "audience",
                    "label": "读者",
                    "description": "默认读者。",
                    "kind": "text",
                    "required": False,
                    "default": "普通读者",
                    "options": [],
                },
            ],
        }
        _write_json(
            data_dir / "run-workflows" / "definitions" / f"{WORKFLOW_ID}.json",
            definition,
        )
        _write_json(
            data_dir / "run-replay" / "preview-fixture-run.json",
            {
                "schema_version": 1,
                "run_id": "preview-fixture-run",
                "status": "succeeded",
                "workflow_id": WORKFLOW_ID,
            },
        )
        artifact = data_dir / "run-replay-artifacts" / "preview-fixture-run" / "result.txt"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"fixture artifact\x00bytes\n")

        success = _run_preview(
            environment,
            workspace,
            data_dir,
            WORKFLOW_ID,
            "--input",
            "topic=周末阅读",
        )
        output = _require_success(success, "Valid workflow preview")
        required_lines = {
            "工作流：本地输入预览（run-input-preview-smoke）",
            "说明：验证必填和默认输入的解析结果。",
            "  - topic（主题；已提供）：\"周末阅读\"",
            "  - audience（读者；默认值）：\"普通读者\"",
            "步骤（按依赖顺序）：",
            "  1. collect（操作：复制）",
            "  2. polish（操作：添加后缀；后缀：\"！\"；依赖：collect）",
            "仅供预览；不会启动工作流，也不会创建运行记录。",
        }
        missing_lines = required_lines - set(output.splitlines())
        if missing_lines:
            raise RuntimeError(
                f"Successful preview omitted expected lines: {sorted(missing_lines)!r}\n{output}"
            )

        missing_workflow = _run_preview(
            environment,
            workspace,
            data_dir,
            "unknown-workflow",
        )
        _require_failure(missing_workflow, "找不到工作流", "Unknown workflow preview")

        missing_input = _run_preview(environment, workspace, data_dir, WORKFLOW_ID)
        _require_failure(
            missing_input, "缺少必填工作流输入：topic", "Missing required input preview"
        )

    print("通过：真实 CLI 预览正确解析输入，且所有预览均未修改数据目录。")
    print("覆盖：正常预览、未知工作流、缺少必填输入。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"工作流输入预览冒烟失败：{error}") from error
