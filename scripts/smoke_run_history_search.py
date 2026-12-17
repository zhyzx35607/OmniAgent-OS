#!/usr/bin/env python3
"""通过真实 CLI 验证已保存工作流运行的历史搜索。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ROOT / "examples" / "run-replay" / "workflow.json"
TARGET_NAME = "run-history-search-target-7f3a"
DISTRACTOR_NAME = "run-history-search-distractor-9c2b"


def run_cli(environment: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "omniagent.cli", *arguments]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"CLI 执行失败（{result.returncode}）：{' '.join(command)}\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    return result


def create_run(
    environment: dict[str, str], workflow: Path, runs: Path, artifacts: Path
) -> str:
    result = run_cli(
        environment,
        "run-replay",
        "create",
        "--workflow",
        str(workflow),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
    )
    try:
        run = json.loads(result.stdout)
        run_id = run["run_id"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise RuntimeError(f"创建运行返回了意外输出：{result.stdout!r}") from error
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise RuntimeError(f"创建运行返回了无效 run_id：{run_id!r}")
    if run.get("status") != "succeeded":
        raise RuntimeError(f"冒烟工作流未成功完成：{run.get('status')!r}")
    return run_id


def write_workflow(path: Path, *, query: str, workflow_id: str) -> None:
    workflow = json.loads(WORKFLOW_PATH.read_text(encoding="utf-8"))
    workflow["id"] = workflow_id
    workflow["objective"] = f"运行历史搜索冒烟 {query}"
    path.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(prefix="run-history-search-") as temporary:
        temporary_dir = Path(temporary)
        runs = temporary_dir / "runs"
        artifacts = temporary_dir / "artifacts"
        target_workflow = temporary_dir / "target-workflow.json"
        distractor_workflow = temporary_dir / "distractor-workflow.json"
        write_workflow(target_workflow, query=TARGET_NAME, workflow_id=TARGET_NAME)
        write_workflow(
            distractor_workflow,
            query=DISTRACTOR_NAME,
            workflow_id=DISTRACTOR_NAME,
        )

        target_id = create_run(environment, target_workflow, runs, artifacts)
        distractor_id = create_run(environment, distractor_workflow, runs, artifacts)
        store_args = ("--runs", str(runs))

        filtered = run_cli(
            environment,
            "run-replay",
            "history",
            "--name",
            TARGET_NAME,
            "--status",
            "succeeded",
            "--format",
            "text",
            *store_args,
        )
        summary = filtered.stdout
        if target_id not in summary or distractor_id in summary:
            raise RuntimeError(
                "历史搜索没有只返回匹配运行："
                f"预期包含 {target_id} 且不包含 {distractor_id}，实际为 {summary!r}"
            )
        if "succeeded" not in summary and "成功" not in summary:
            raise RuntimeError(f"历史摘要没有显示运行状态：{summary!r}")
        if not (
            f"/run-replay/{target_id}" in summary
            or f"run-replay show {target_id}" in summary
        ):
            raise RuntimeError(f"历史摘要没有提供详情链接或 show 入口：{summary!r}")

        detail = run_cli(
            environment,
            "run-replay",
            "show",
            target_id,
            *store_args,
            "--artifacts",
            str(artifacts),
        )
        if len(summary) >= len(detail.stdout):
            raise RuntimeError("历史摘要不够简洁，输出长度不小于运行详情")
        try:
            detail_run: dict[str, Any] = json.loads(detail.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"show 返回了非 JSON 详情：{detail.stdout!r}") from error
        if detail_run.get("run_id") != target_id or detail_run.get("status") != "succeeded":
            raise RuntimeError(f"show 未能打开搜索结果对应的运行详情：{detail.stdout!r}")

        no_match = run_cli(
            environment,
            "run-replay",
            "history",
            "--name",
            "run-history-search-no-match-4e1d",
            "--format",
            "text",
            *store_args,
        )
        no_match_output = no_match.stdout.strip()
        if target_id in no_match_output or distractor_id in no_match_output:
            raise RuntimeError(f"无匹配搜索意外返回了运行记录：{no_match_output!r}")
        no_match_message = r"没有|无匹配|未找到|no (?:matching )?runs?"
        if not re.search(no_match_message, no_match_output, re.IGNORECASE):
            raise RuntimeError(f"无匹配搜索没有清楚提示结果为空：{no_match_output!r}")

        print(f"运行历史搜索 smoke 通过：过滤出 {target_id}，详情可由 show 查看，无匹配提示正常。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
