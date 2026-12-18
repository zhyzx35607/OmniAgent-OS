#!/usr/bin/env python3
"""通过正式 CLI 验证真实成果的发现、交接及异常提示。"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESCRIPTION_NAME = "运行产物说明.md"


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for name in (
        "OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"
    ):
        environment.pop(name, None)

    with tempfile.TemporaryDirectory(prefix="run-artifact-handoff-") as temporary:
        root = Path(temporary).resolve()
        stores = ["--runs", str(root / "runs"), "--artifacts", str(root / "artifacts")]

        def cli(*arguments: str) -> str:
            command = [
                sys.executable, "-m", "omniagent.cli", "run-replay", *arguments, *stores
            ]
            completed = subprocess.run(
                command, cwd=root, env=environment, capture_output=True,
                text=True, encoding="utf-8", timeout=60, check=False,
            )
            print(
                "$ " + shlex.join(command)
                .replace(str(root), "$DEMO_DIR")
                .replace(str(ROOT), "$REPO_ROOT")
            )
            assert completed.returncode == 0, completed.stderr
            output = completed.stdout.replace(str(root), "$DEMO_DIR")
            if arguments[0] == "show":
                result = json.loads(completed.stdout)
                shown = {
                    "run_id": result["run_id"],
                    "status": result["status"],
                    "已生成成果": result["已生成成果"],
                }
                print(json.dumps(shown, ensure_ascii=False, indent=2).replace(
                    str(root), "$DEMO_DIR"
                ))
            elif arguments[0] == "create":
                result = json.loads(completed.stdout)
                print(json.dumps({
                    "run_id": result["run_id"], "status": result["status"]
                }, ensure_ascii=False))
            else:
                print(output.rstrip())
            return completed.stdout

        def create(name: str, payload: dict[str, str]) -> str:
            workflow = root / f"{name}.json"
            workflow.write_text(json.dumps({
                "schema_version": 1,
                "id": name,
                "tasks": [{"id": "deliver", "payload": payload}],
            }, ensure_ascii=False), encoding="utf-8")
            created = json.loads(cli("create", "--workflow", str(workflow)))
            assert created["status"] == "succeeded", created
            return created["run_id"]

        def export(run_id: str, target: Path) -> str:
            return cli("export-artifacts", run_id, "--output", str(target))

        content = "# 交付报告\n正式入口生成的真实文件。\n"
        filename = "交付报告.md"
        run_id = create("handoff", {
            "operation": "write_file", "filename": filename, "input": content,
        })
        source = root / "workflow-output" / run_id / filename
        assert source.read_bytes() == content.encode("utf-8"), "未生成真实源文件"
        (root / "未登记.txt").write_text("不是成果", encoding="utf-8")
        (source.parent / "未登记.txt").write_text("不是成果", encoding="utf-8")
        shown = json.loads(cli("show", run_id))
        assert shown["已生成成果"] == [{
            "步骤ID": "deliver", "名称": filename,
            "大小（字节）": len(content.encode("utf-8")), "位置": str(source),
        }], "详情名称、大小、位置不符合真实文件或混入未登记文件"
        assert shown["已生成成果路径"] == [str(source)]

        target = root / "exported"
        output = export(run_id, target)
        assert f"已导出运行 {run_id} 的 1 个产物。" in output
        assert {path.name for path in target.iterdir()} == {filename, DESCRIPTION_NAME}
        assert (target / filename).read_bytes() == source.read_bytes()
        description = (target / DESCRIPTION_NAME).read_text(encoding="utf-8")
        assert (
            f"- `{filename}`（步骤 `deliver`），{source.stat().st_size} 字节，"
            f"位置：`{target / filename}`"
        ) in description
        print("PASS：真实文件生成；详情名称/字节数/原位置准确；导出逐字节一致；未扫描目录。")

        original_target = (target / filename).read_bytes()
        original_description = (target / DESCRIPTION_NAME).read_bytes()
        revised = b"Updated on disk, not reconstructed from saved JSON.\n"
        source.write_bytes(revised)
        output = export(run_id, target)
        assert f"目标已存在同名文件，未覆盖：{target / filename}" in output
        assert (target / filename).read_bytes() == original_target
        assert (target / DESCRIPTION_NAME).read_bytes() == original_description
        assert (target / "运行产物说明 (2).md").is_file()
        output = export(run_id, root / "current-source")
        assert f"已导出运行 {run_id} 的 1 个产物。" in output
        assert (root / "current-source" / filename).read_bytes() == revised
        print("PASS：同名成果与说明原样保留；新说明另名生成；导出读取当前源文件而非保存文本。")

        source.unlink()
        (root / filename).write_text("同名诱饵，不应被导出", encoding="utf-8")
        other_run = root / "workflow-output" / "not-this-run"
        other_run.mkdir(parents=True)
        (other_run / filename).write_text("其他运行的诱饵", encoding="utf-8")
        missing_shown = json.loads(cli("show", run_id))
        assert missing_shown["已生成成果"] == []
        assert missing_shown["已生成成果路径"] == []
        missing_target = root / "missing-source"
        output = export(run_id, missing_target)
        assert f"源产物不存在或无法读取，已跳过：{source}" in output
        missing_description = (missing_target / DESCRIPTION_NAME).read_text(encoding="utf-8")
        assert "## 源产物不可用" in missing_description and str(source) in missing_description
        assert {path.name for path in missing_target.iterdir()} == {DESCRIPTION_NAME}
        print("PASS：源文件丢失时详情不虚报成果，导出准确提示且不使用工作目录同名诱饵。")

        empty_id = create("no-files", {"operation": "copy", "input": "没有文件产物"})
        empty_shown = json.loads(cli("show", empty_id))
        assert empty_shown["已生成成果"] == []
        empty_target = root / "no-files"
        output = export(empty_id, empty_target)
        assert f"运行 {empty_id} 没有可导出的产物。" in output
        assert "源产物不存在" not in output
        assert {path.name for path in empty_target.iterdir()} == {DESCRIPTION_NAME}
        empty_description = (empty_target / DESCRIPTION_NAME).read_text(encoding="utf-8")
        assert "本次运行没有可导出的文件产物。" in empty_description
        assert "源产物不可用" not in empty_description
        print("PASS：无文件步骤的运行仅生成说明，并与已登记源文件丢失准确区分。")

    print("run-replay artifact handoff smoke test passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"run-replay artifact handoff smoke failed: {error}") from error
