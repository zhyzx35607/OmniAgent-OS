"""无浏览器、无模型服务地验证 OmniAgent 本地任务与选择性交付。"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "task_delivery"
SELECTED = {"summary.md", "combined.csv"}
EXPECTED_ARTIFACTS = {"summary.md", "combined.csv", "chart.svg", "chart.png"}
PACKAGE_NAME = "本地商品汇总交付包"
NOTE = "本包仅交付汇总摘要与合并表格，不含图表、凭据和日志。"


def _run_cli(arguments: list[str], cwd: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "omniagent.cli", *arguments],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"CLI 命令失败（{result.returncode}）：{result.stderr or result.stdout}"
        )
    return result.stdout


def _json_output(output: str, command: str) -> object:
    try:
        return json.loads(output)
    except json.JSONDecodeError as error:
        raise AssertionError(f"{command} 未返回有效 JSON：{output}") from error


def _run(output: Path) -> list[str]:
    output.mkdir(parents=True, exist_ok=True)
    inputs = sorted(FIXTURES.glob("*.csv"))
    instruction = FIXTURES / "instruction.md"
    assert len(inputs) == 2 and instruction.is_file(), "示例必须包含两份 CSV 和 instruction.md"

    env = os.environ.copy()
    for variable in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "OMNIAGENT_API_KEY", "OMNIAGENT_POLICY",
    ):
        env.pop(variable, None)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(ROOT / "src"), env.get("PYTHONPATH")))
    )

    workspace = output / "workspace"
    task = _json_output(_run_cli([
        "file-tasks", "run", "--execution", "local",
        *[argument for path in inputs for argument in ("--file", str(path))],
        "--instruction-file", str(instruction), "--out", str(workspace),
    ], output, env), "file-tasks run")
    assert task["execution"] == "local" and task["status"] == "completed", task
    run_id = task["run_id"]
    task_artifacts = {item["path"] for item in task["artifacts"]}
    assert task_artifacts == EXPECTED_ARTIFACTS, task_artifacts

    runtime = workspace / ".runtime"
    state_path = runtime / "runs" / run_id / "state.json"
    state_bytes = state_path.read_bytes()
    state = json.loads(state_bytes)
    assert state["run_id"] == run_id
    assert state["status"] == "completed" and state["execution"] == "local"
    registered = {item["path"]: item for item in state["artifacts"]}
    assert set(registered) == EXPECTED_ARTIFACTS
    for path, artifact in registered.items():
        generated = workspace / path
        blob = runtime / "runs" / run_id / "artifacts" / f"{artifact['id']}.blob"
        assert generated.is_file(), f"任务未生成成果文件：{path}"
        generated_bytes = generated.read_bytes()
        assert len(generated_bytes) == artifact["size"], path
        assert blob.read_bytes() == generated_bytes, f"登记内容与生成文件不一致：{path}"

    decoys = {
        ".env": "SMOKE_UNREGISTERED_FAKE_SECRET=never-deliver\n",
        "credentials.json": '{"fake_secret":"never-deliver"}\n',
        "debug.log": "SMOKE_UNREGISTERED_DEBUG_LOG never-deliver\n",
    }
    for name, content in decoys.items():
        (workspace / name).write_text(content, encoding="utf-8")

    listed = _json_output(_run_cli([
        "delivery", "list", run_id, "--data-dir", str(runtime),
    ], output, env), "delivery list")
    by_path = {item["path"]: item for item in listed}
    assert set(by_path) == EXPECTED_ARTIFACTS
    for path, item in registered.items():
        row = by_path[path]
        assert row["artifact_id"] == item["id"]
        assert row["size"] == item["size"]
        assert row["source_step"] == item["source_step"] == "CSV 本地汇总"

    selected_rows = {path: by_path[path] for path in sorted(SELECTED)}
    archive_path = output / "本地商品汇总交付包.zip"
    exported = _json_output(_run_cli([
        "delivery", "export", run_id, str(archive_path),
        *[argument for item in selected_rows.values()
          for argument in ("--artifact-id", item["artifact_id"])],
        "--package-name", PACKAGE_NAME, "--note", NOTE, "--data-dir", str(runtime),
    ], output, env), "delivery export")
    assert exported["运行编号"] == run_id
    assert set(exported["所选成果"]) == SELECTED
    assert state_path.read_bytes() == state_bytes, "导出不应更改 state.json"

    members = ["交付说明.md", "文件清单.md", *sorted(SELECTED)]
    extracted = output / "extracted"
    extracted.mkdir()
    with zipfile.ZipFile(archive_path) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names)) and set(names) == set(members), names
        assert archive.testzip() is None
        for name in names:
            member = PurePosixPath(name)
            assert not member.is_absolute() and ".." not in member.parts and "\\" not in name
        archive.extractall(extracted)

    for path in SELECTED:
        original = (workspace / path).read_bytes()
        artifact = registered[path]
        blob = runtime / "runs" / run_id / "artifacts" / f"{artifact['id']}.blob"
        assert blob.read_bytes() == original
        assert (extracted / path).read_bytes() == original

    summary = (extracted / "summary.md").read_text(encoding="utf-8")
    assert "合并总行数：3" in summary and "`金额`：35" in summary
    with (extracted / "combined.csv").open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source)
        rows = list(reader)
    assert len(rows) == 3 and sum(int(row["金额"]) for row in rows) == 35
    assert reader.fieldnames == ["商品", "数量", "金额", "source_file"]
    assert sum(int(row["数量"]) for row in rows) == 6
    assert rows == [
        {"商品": "铅笔", "数量": "2", "金额": "12", "source_file": "一月.csv"},
        {"商品": "便签", "数量": "1", "金额": "8", "source_file": "一月.csv"},
        {"商品": "文件夹", "数量": "3", "金额": "15", "source_file": "二月.csv"},
    ]

    delivery_note = (extracted / "交付说明.md").read_text(encoding="utf-8")
    file_list = (extracted / "文件清单.md").read_text(encoding="utf-8")
    assert PACKAGE_NAME in delivery_note and NOTE in delivery_note
    assert run_id in delivery_note and "运行状态：已完成" in delivery_note
    assert "执行方式：本地执行" in delivery_note and "本包成果：2 个" in delivery_note
    assert "# 文件清单" in file_list and "相对路径" in file_list
    for path in SELECTED:
        assert f"`{path}`" in file_list
        assert f"{registered[path]['size']} 字节" in file_list
    excluded_artifacts = EXPECTED_ARTIFACTS - SELECTED
    assert not any(
        path in file_list or path in delivery_note for path in excluded_artifacts
    )
    assert not any(content.strip() in delivery_note + file_list for content in decoys.values())

    report = {
        "run_id": run_id,
        "execution": "local",
        "status": "completed",
        "listed_artifacts": [
            {"artifact_id": row["artifact_id"], "path": path}
            for path, row in sorted(by_path.items())
        ],
        "selected_paths": sorted(SELECTED),
        "excluded_paths": sorted((EXPECTED_ARTIFACTS - SELECTED) | set(decoys)),
        "zip_members": members,
        "checks": [
            "registered ownership",
            "generated files and registered bytes",
            "unmodified state",
            "original bytes",
            "Chinese docs",
            "CSV totals, source column, and row order",
        ],
    }
    (output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    return members


def main() -> int:
    parser = argparse.ArgumentParser(
        description="运行本地 CSV 文件任务，检查仅含显式所选成果的 ZIP 交付包。",
        add_help=False,
    )
    parser._optionals.title = "选项"
    parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    parser.add_argument(
        "--output-dir", type=Path, metavar="目录",
        help="保留工作区、交付 ZIP、解压文件和验证记录。",
    )
    args = parser.parse_args()
    if args.output_dir:
        output = args.output_dir.expanduser().resolve()
        if output.exists() and any(output.iterdir()):
            parser.error("--output-dir 必须不存在或为空，以免覆盖现有文件。")
        output.mkdir(parents=True, exist_ok=True)
        members = _run(output)
    else:
        with tempfile.TemporaryDirectory(prefix="omni-task-delivery-") as directory:
            members = _run(Path(directory))
    print("通过：本地运行与选择性交付均已验证。ZIP 成员：" + "、".join(members))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
