#!/usr/bin/env python3
"""在临时工作区验证真实工作流 CLI 的创建、持久化和输入覆盖回放。"""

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

    with tempfile.TemporaryDirectory(
        prefix="omniagent-ci-head-recovery-", dir=temporary_root
    ) as tmp:
        workspace = Path(tmp)
        fixtures = workspace / "fixtures"
        fixtures.mkdir()
        source_input = "原始输入"
        replay_input = "覆盖输入"
        prefix = "验证结果："
        workflow = {
            "schema_version": 1,
            "id": "ci-head-recovery-smoke",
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
                sys.executable, "-m", "omniagent.cli", "run-replay", *arguments,
                "--runs", "runs", "--artifacts", "artifacts",
            ]
            print(f"执行命令：{shlex.join(command)}", flush=True)
            completed = subprocess.run(
                command, cwd=workspace, env=environment, check=True,
                stdout=subprocess.PIPE, text=True, encoding="utf-8",
            )
            return json.loads(completed.stdout)

        source = invoke("create", "--workflow", "fixtures/workflow.json")
        source_id = source["run_id"]
        source_record_path = workspace / "runs" / f"{source_id}.json"
        source_record = source_record_path.read_bytes()
        shown_source = invoke("show", source_id)
        source_path = Path(shown_source["steps"][-1]["output"]["path"])
        source_content = source_path.read_bytes()

        replay = invoke(
            "replay", source_id, "--input", f"source={json.dumps(replay_input, ensure_ascii=False)}"
        )
        replay_id = replay["run_id"]
        shown_replay = invoke("show", replay_id)
        assert replay_id != source_id, "回放必须生成独立运行记录"
        assert replay["source_run_id"] == source_id, "回放未关联源运行"
        assert replay["input_overrides"] == {"source": replay_input}, "输入覆盖未保存"

        step_ids = ["source", "decorate", "publish"]
        for result, shown, expected_input in (
            (source, shown_source, source_input),
            (replay, shown_replay, replay_input),
        ):
            run_id = result["run_id"]
            expected_content = prefix + expected_input
            record = json.loads((workspace / "runs" / f"{run_id}.json").read_text("utf-8"))
            assert record["run_id"] == run_id, "持久运行记录 ID 不匹配"
            assert result["status"] == shown["status"] == record["status"] == "succeeded", (
                "工作流执行失败"
            )
            assert set(record["steps"]) == set(step_ids), "持久运行记录步骤不完整"
            assert [step["step_id"] for step in shown["steps"]] == step_ids, "步骤顺序不匹配"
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

        replay_path = Path(shown_replay["steps"][-1]["output"]["path"])
        assert replay_path != source_path, "回放复用了源成果路径"
        assert source_path.read_bytes() == source_content, "回放覆盖了源成果文件"
        assert source_record_path.read_bytes() == source_record, "回放修改了源运行记录"

    print(
        "真实 CLI 冒烟通过：源运行与输入覆盖回放均完成，"
        "3 个步骤及成果内容验证通过，源文件未被覆盖。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
