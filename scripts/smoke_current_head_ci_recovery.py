#!/usr/bin/env python3
"""在临时工作区验证真实工作流 CLI 的完整及单步边界重放。"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()

    with tempfile.TemporaryDirectory(
        prefix="omniagent-current-head-recovery-", dir=temporary_root
    ) as temporary_directory:
        workspace = Path(temporary_directory)
        fixtures = workspace / "fixtures"
        fixtures.mkdir()
        source_input = "原始输入"
        replay_input = "完整回放输入"
        step_input = "单步边界输入"
        prefix = "验证结果："
        workflow = {
            "schema_version": 1,
            "id": "current-head-ci-recovery",
            "tasks": [
                {"id": "source", "payload": {"operation": "copy", "input": source_input}},
                {
                    "id": "decorate",
                    "depends_on": ["source"],
                    "payload": {"operation": "prefix", "prefix": prefix},
                },
                {
                    "id": "publish",
                    "depends_on": ["decorate"],
                    "payload": {"operation": "write_file", "filename": "result.txt"},
                },
            ],
        }
        (fixtures / "workflow.json").write_text(
            json.dumps(workflow, ensure_ascii=False), encoding="utf-8"
        )
        environment = os.environ.copy()
        environment["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
        )

        def invoke(*arguments: str) -> dict:
            command = [
                sys.executable,
                "-m",
                "omniagent.cli",
                "run-replay",
                *arguments,
                "--runs",
                "runs",
                "--artifacts",
                "artifacts",
            ]
            print(f"执行命令：{shlex.join(command)}", flush=True)
            completed = subprocess.run(
                command,
                cwd=workspace,
                env=environment,
                check=True,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            return json.loads(completed.stdout)

        source = invoke("create", "--workflow", "fixtures/workflow.json")
        source_id = source["run_id"]
        source_record_path = workspace / "runs" / f"{source_id}.json"
        source_record = source_record_path.read_bytes()
        shown_source = invoke("show", source_id)
        source_path = Path(shown_source["steps"][-1]["output"]["path"])
        source_content = source_path.read_bytes()

        full_replay = invoke(
            "replay",
            source_id,
            "--input",
            f"source={json.dumps(replay_input, ensure_ascii=False)}",
        )
        full_replay_id = full_replay["run_id"]
        shown_full_replay = invoke("show", full_replay_id)
        assert full_replay_id != source_id, "完整回放必须生成独立运行记录"
        assert full_replay["source_run_id"] == source_id, "完整回放未关联源运行"
        assert full_replay["input_overrides"] == {"source": replay_input}, "输入覆盖未保存"

        step_replay = invoke(
            "replay",
            source_id,
            "--step",
            "decorate",
            "--input",
            json.dumps(step_input, ensure_ascii=False),
        )
        step_replay_id = step_replay["replay_run_id"]
        shown_step_replay = invoke("show", step_replay_id)
        step_record = json.loads(
            (workspace / "runs" / f"{step_replay_id}.json").read_text(encoding="utf-8")
        )
        assert step_replay["status"] == "succeeded", "单步边界回放未成功"
        assert step_replay["original_run_id"] == source_id, "单步回放未关联源运行"
        assert step_replay_id != source_id, "单步回放必须生成独立运行记录"
        assert step_replay["executed_steps"] == ["decorate", "publish"], "下游步骤未重新执行"
        assert step_replay["reused_steps"] == ["source"], "上游成功步骤未复用"
        assert step_record["status"] == "succeeded", "单步回放记录未持久化成功状态"
        assert step_record["executed_steps"] == ["decorate", "publish"]
        assert step_record["reused_steps"] == ["source"]
        assert step_replay["boundary"]["original_output"] == prefix + source_input
        assert step_replay["boundary"]["replay_output"] == prefix + step_input
        assert shown_step_replay["steps"][0]["output_artifact"] == (
            shown_source["steps"][0]["output_artifact"]
        ), "单步回放未复用上游成果"
        assert shown_step_replay["steps"][1]["output"] == prefix + step_input

        for result, shown, expected_input in (
            (source, shown_source, source_input),
            (full_replay, shown_full_replay, replay_input),
        ):
            run_id = result["run_id"]
            expected_content = prefix + expected_input
            record = json.loads((workspace / "runs" / f"{run_id}.json").read_text("utf-8"))
            assert record["run_id"] == run_id, "持久运行记录 ID 不匹配"
            assert result["status"] == shown["status"] == record["status"] == "succeeded", (
                "工作流执行失败"
            )
            assert set(record["steps"]) == {"source", "decorate", "publish"}, (
                "持久运行记录步骤不完整"
            )
            assert [step["step_id"] for step in shown["steps"]] == [
                "source",
                "decorate",
                "publish",
            ], "步骤顺序不匹配"
            for step in shown["steps"]:
                assert step["status"] == "succeeded", f"步骤未成功：{step['step_id']}"
                for artifact_key in ("input_artifact", "output_artifact"):
                    reference = step[artifact_key]
                    assert reference["size"] > 0, "步骤产物为空"
                    assert reference["producer_run"] == reference["run_scope"] == run_id, (
                        "步骤产物未归属当前运行"
                    )
            assert shown["steps"][0]["output"] == expected_input, "copy 输出不匹配"
            assert shown["steps"][1]["output"] == expected_content, "prefix 输出不匹配"
            output = shown["steps"][2]["output"]
            assert output["content"] == expected_content, "write_file 输出不匹配"
            output_path = Path(output["path"])
            assert output_path.is_file() and output_path.stat().st_size > 0, "成果文件缺失或为空"
            assert output_path.read_text("utf-8") == expected_content, "成果文件内容不匹配"
            assert shown["已生成成果路径"] == [str(output_path)], "成果路径未持久化"

        step_output_path = Path(shown_step_replay["steps"][-1]["output"]["path"])
        assert step_output_path.is_file(), "单步回放成果文件缺失"
        assert step_output_path.read_text("utf-8") == prefix + step_input, (
            "单步回放成果内容不匹配"
        )
        full_output_path = Path(shown_full_replay["steps"][-1]["output"]["path"])
        assert source_path not in (step_output_path, full_output_path), "回放复用了源成果路径"
        assert source_path.read_bytes() == source_content, "回放覆盖了源成果文件"
        assert source_record_path.read_bytes() == source_record, "回放修改了源运行记录"

    print(
        f"真实任务回放通过：head_sha={head_sha}；完整重放 3 步、单步边界重放 2 步；"
        "成果读取与源数据保护验证通过。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
