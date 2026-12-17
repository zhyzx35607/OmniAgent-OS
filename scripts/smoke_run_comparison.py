"""通过本地 CLI 创建并比较已保存的工作流运行。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def run_cli(*arguments: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "omniagent.cli", "run-replay", *arguments],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def write_workflow(path: Path, workflow_id: str, tasks: list[dict[str, Any]]) -> None:
    workflow = {
        "schema_version": 1,
        "id": workflow_id,
        "objective": "验证本地工作流运行比较",
        "tasks": tasks,
    }
    path.write_text(json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8")


def create_run(
    workflow_path: Path,
    runs: Path,
    artifacts: Path,
    *,
    cwd: Path,
    env: dict[str, str],
) -> str:
    result = run_cli(
        "create",
        "--workflow",
        str(workflow_path),
        "--runs",
        str(runs),
        "--artifacts",
        str(artifacts),
        cwd=cwd,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    run = json.loads(result.stdout)
    assert run["status"] == "succeeded", run
    return run["run_id"]


def normalize_durations(run_ids: list[str], runs: Path) -> None:
    """Remove incidental wall-clock timing from this value-comparison smoke test."""
    for run_id in run_ids:
        record_path = runs / f"{run_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        for step in record["steps"].values():
            step["duration_ms"] = 0
        record_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="omniagent-run-comparison-") as directory:
        workspace = Path(directory)
        fixtures = workspace / "fixtures"
        runs = workspace / "run-replay"
        artifacts = workspace / "run-replay-artifacts"
        environment_tmp = workspace / "tmp"
        fixtures.mkdir()
        environment_tmp.mkdir()

        env = os.environ.copy()
        env.update(
            {
                "PYTHONPATH": str(ROOT / "src"),
                "TMPDIR": str(environment_tmp),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )

        left_workflow = fixtures / "left.json"
        right_workflow = fixtures / "right.json"
        write_workflow(
            left_workflow,
            "comparison-left",
            [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "before"}},
                {"id": "removed", "payload": {"operation": "copy", "input": "gone"}},
            ],
        )
        write_workflow(
            right_workflow,
            "comparison-right",
            [
                {"id": "stable", "payload": {"operation": "copy", "input": "same"}},
                {"id": "changed", "payload": {"operation": "copy", "input": "after"}},
                {"id": "added", "payload": {"operation": "copy", "input": "new"}},
            ],
        )

        left_run_id = create_run(
            left_workflow,
            runs,
            artifacts,
            cwd=workspace,
            env=env,
        )
        right_run_id = create_run(
            right_workflow,
            runs,
            artifacts,
            cwd=workspace,
            env=env,
        )
        normalize_durations([left_run_id, right_run_id], runs)

        text_result = run_cli(
            "compare",
            left_run_id,
            right_run_id,
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
            "--format",
            "text",
            cwd=workspace,
            env=env,
        )
        assert text_result.returncode == 0, text_result.stderr
        assert "运行状态：成功  ↔  成功" in text_result.stdout
        assert "比较摘要：有差异" in text_result.stdout
        assert "步骤总数：4，有变化：1，新增：1，移除：1，未变化：1" in text_result.stdout
        assert "步骤 stable：未变化" in text_result.stdout
        assert "步骤 changed：有变化" in text_result.stdout
        assert "步骤 removed：已移除" in text_result.stdout
        assert "步骤 added：新增" in text_result.stdout

        json_result = run_cli(
            "compare",
            left_run_id,
            right_run_id,
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
            "--format",
            "json",
            cwd=workspace,
            env=env,
        )
        assert json_result.returncode == 0, json_result.stderr
        comparison = json.loads(json_result.stdout)
        steps = {step["step_id"]: step for step in comparison["steps"]}
        assert {
            key: comparison["summary"][key]
            for key in (
                "status",
                "step_count",
                "changed_steps",
                "added_steps",
                "removed_steps",
                "failures",
            )
        } == {
            "status": "changed",
            "step_count": 4,
            "changed_steps": 1,
            "added_steps": 1,
            "removed_steps": 1,
            "failures": 0,
        }, comparison["summary"]

        stable = steps["stable"]
        assert stable["change"] == "unchanged", stable
        assert stable["left"]["input"] == stable["right"]["input"]
        assert stable["left"]["output"] == stable["right"]["output"] == "same"

        changed = steps["changed"]
        assert changed["change"] == "changed", changed
        assert "output" in changed["differences"], changed["differences"]
        assert changed["left"]["input"]["payload"]["input"] == "before"
        assert changed["right"]["input"]["payload"]["input"] == "after"
        assert changed["left"]["output"] == "before"
        assert changed["right"]["output"] == "after"

        assert steps["removed"]["change"] == "removed"
        assert steps["removed"]["right"] is None
        assert steps["added"]["change"] == "added"
        assert steps["added"]["left"] is None

        report_path = workspace / "comparison.md"
        markdown_result = run_cli(
            "compare",
            left_run_id,
            right_run_id,
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
            "--format",
            "markdown",
            "--output",
            str(report_path),
            cwd=workspace,
            env=env,
        )
        assert markdown_result.returncode == 0, markdown_result.stderr
        assert markdown_result.stdout.strip() == f"已保存 Markdown 比较报告：{report_path}"
        exported_report = report_path.read_text(encoding="utf-8")
        assert exported_report.startswith(
            f"# 运行比较：{left_run_id} ↔ {right_run_id}\n"
        )
        assert "运行状态：成功 ↔ 成功" in exported_report
        assert "比较结果：有差异" in exported_report
        assert '"耗时（秒）": 0' in exported_report
        assert "| stable | 未变化 |" in exported_report
        assert "| changed | 有变化 |" in exported_report
        assert "| removed | 已移除 |" in exported_report
        assert "| added | 新增 |" in exported_report
        assert '"输入": {"dependencies": {}, "payload": {"input": "before"' in exported_report
        assert '"输入": {"dependencies": {}, "payload": {"input": "after"' in exported_report

        invalid_result = run_cli(
            "compare",
            "invalid-id",
            right_run_id,
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
            cwd=workspace,
            env=env,
        )
        assert invalid_result.returncode != 0
        assert invalid_result.stdout == ""
        assert json.loads(invalid_result.stderr) == {
            "error": "运行 ID 格式无效，应为 32 位小写十六进制字符串。"
        }

        missing_run_id = "f" * 32
        assert not (runs / f"{missing_run_id}.json").exists()
        missing_result = run_cli(
            "compare",
            missing_run_id,
            right_run_id,
            "--runs",
            str(runs),
            "--artifacts",
            str(artifacts),
            cwd=workspace,
            env=env,
        )
        assert missing_result.returncode != 0
        assert missing_result.stdout == ""
        assert json.loads(missing_result.stderr) == {
            "error": f"未找到运行记录 {missing_run_id}。"
        }

        print(
            f"通过：CLI 比较 {left_run_id} 与 {right_run_id}，"
            "验证了文本/JSON 差异、Markdown 文件导出及中文错误诊断。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
