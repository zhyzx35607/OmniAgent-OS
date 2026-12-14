#!/usr/bin/env bash
set -euo pipefail
umask 077

ROOT=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
PYTHON=${PYTHON:-python3}
TMPDIR=${TMPDIR:-/tmp}
mkdir -p -- "$TMPDIR"
TMPDIR=$(CDPATH= cd -- "$TMPDIR" && pwd)
export TMPDIR
RUN_DIR=$(mktemp -d "$TMPDIR/ruff-recovery.XXXXXX")
PRIVATE_DIR="$RUN_DIR/private"
mkdir -p -- "$PRIVATE_DIR"
WORKER_PID=

cleanup() {
    local status=$?
    trap - EXIT INT TERM
    if [[ -n "$WORKER_PID" ]]; then
        kill -TERM "$WORKER_PID" 2>/dev/null || true
        wait "$WORKER_PID" 2>/dev/null || true
    fi
    rm -rf -- "$PRIVATE_DIR"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

export PYTHONDONTWRITEBYTECODE=1
export PYTHONPYCACHEPREFIX="$PRIVATE_DIR/pycache"
export XDG_CACHE_HOME="$PRIVATE_DIR/cache"
export XDG_CONFIG_HOME="$PRIVATE_DIR/config"
export XDG_DATA_HOME="$PRIVATE_DIR/data"
export XDG_STATE_HOME="$PRIVATE_DIR/state"
export NO_PROXY=127.0.0.1,localhost,::1
export no_proxy="$NO_PROXY"
printf '脱敏验证日志：%s/evidence.json\n' "$RUN_DIR"

"$PYTHON" -B - "$ROOT" "$RUN_DIR" <<'PY' &
import json
import os
import re
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.request import urlopen

root = Path(sys.argv[1])
run_dir = Path(sys.argv[2])
private_dir = run_dir / "private"
evidence = {
    "status": "failed",
    "provider": "local-text",
    "interface": "HTTP API",
    "raw_input_logged": False,
    "artifact_body_logged": False,
}
server = None
phase = "准备真实本地工作区"
exit_code = 1


def interrupt(signum, frame):
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, interrupt)
signal.signal(signal.SIGINT, interrupt)

try:
    sys.path.insert(0, str(root / "scripts"))
    from smoke_run_rerun import request_json, start_server, stop_server

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(root / "src")
    environment["OMNIAGENT_PROVIDER"] = "local-text"
    for key in (
        "OMNIAGENT_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
    ):
        environment.pop(key, None)
    data_dir = private_dir / "workspace"
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "omniagent.cli",
            "recipe",
            "import",
            str(root / "examples/workflow_forms/file-summary.json"),
            "--store",
            str(data_dir / "task-recipes"),
        ],
        cwd=private_dir,
        env=environment,
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    server, base = start_server(data_dir, environment)
    fields = [
        ("document", "待整理内容", "textarea", ""),
        ("style", "摘要风格", "text", "简洁摘要"),
        ("count", "要点数量", "number", "2"),
        ("title", "成果标题", "text", "文件摘要"),
    ]
    request_json(
        base + "/api/workflow-forms/file-summary",
        {
            "fields": [
                {
                    "variable": name,
                    "label": label,
                    "kind": kind,
                    "default": default,
                    "required": True,
                }
                for name, label, kind, default in fields
            ]
        },
        method="PUT",
    )

    phase = "从本地文件读取输入并验证业务失败"
    fixture = private_dir / "待整理.txt"
    original_fact = f"初始计划编号{uuid.uuid4().hex}，交付状态为待确认。"
    revised_fact = f"修订计划编号{uuid.uuid4().hex}，交付状态为已验收。"
    fixture.write_text("[[业务失败]]" + original_fact, encoding="utf-8")
    original_inputs = {
        "document": fixture.read_text(encoding="utf-8"),
        "style": "简洁摘要",
        "count": "2",
        "title": "恢复验证",
    }
    failed = request_json(
        base + "/api/workflow-forms/file-summary/runs",
        {"values": original_inputs, "approved": True},
    )
    assert failed.get("status") == "failed", "未产生预期的业务失败运行"
    original_id = failed["run_id"]
    assert re.fullmatch(r"[a-f0-9]{32}", original_id), "失败运行编号无效"
    original = request_json(base + f"/api/runs/{original_id}")
    assert original["status"] == "failed", "失败状态未保存"
    assert original["inputs"] == original_inputs, "原始输入未保存"
    assert original.get("error") == "RuntimeError", "缺少预期的失败信息"
    assert not original.get("result_url"), "失败运行不应声明成功产物"
    evidence["original_run"] = {
        "run_id": original_id,
        "status": original["status"],
        "error_type": original["error"],
    }

    phase = "重启服务并读取原失败运行"
    stop_server(server)
    server = None
    server, base = start_server(data_dir, environment)
    restored = request_json(base + f"/api/runs/{original_id}")
    assert restored["status"] == "failed", "重启后失败运行不可读"
    assert restored["inputs"] == original_inputs, "重启后原输入发生变化"
    evidence["failed_run_survived_restart"] = True

    phase = "修订同一本地文件并通过恢复入口提交关联重跑"
    fixture.write_text(revised_fact, encoding="utf-8")
    revised_document = fixture.read_text(encoding="utf-8")
    assert "[[业务失败]]" not in revised_document, "修订文件仍包含失败标记"
    recovered = request_json(
        base + "/api/workflow-forms/file-summary/runs",
        {
            "values": {"document": revised_document},
            "approved": True,
            "source_run_id": original_id,
        },
    )
    assert recovered.get("status") == "completed", "修订输入未成功完成"
    rerun_id = recovered["run_id"]
    assert re.fullmatch(r"[a-f0-9]{32}", rerun_id), "重跑编号无效"
    assert rerun_id != original_id, "重跑覆盖了原运行"
    rerun = request_json(base + f"/api/runs/{rerun_id}")
    unchanged = request_json(base + f"/api/runs/{original_id}")
    revised_inputs = {**original_inputs, "document": revised_document}
    assert rerun["status"] == "completed", "重跑成功状态未保存"
    assert rerun["inputs"] == revised_inputs, "恢复入口未继承原参数或重读修订内容"
    assert rerun["source_run_id"] == original_id, "新旧运行没有关联"
    assert unchanged["status"] == "failed", "原失败状态被覆盖"
    assert unchanged["inputs"] == original_inputs, "原输入被覆盖"
    assert unchanged["replay_run_ids"] == [rerun_id], "原运行未关联新运行"
    assert [item["field"] for item in rerun["input_differences"]] == ["document"], (
        "参数差异未记录文件内容的修改"
    )
    listed = request_json(base + "/api/runs")["runs"]
    listed_by_id = {item["run_id"]: item for item in listed}
    assert listed_by_id[original_id]["status"] == "failed", "历史缺少原失败运行"
    assert listed_by_id[rerun_id]["status"] == "completed", "历史缺少成功重跑"

    phase = "从正式产物 API 回读并验证修订事实"
    result_url = rerun.get("result_url")
    assert result_url == f"/api/task-recipes/file-summary/runs/{rerun_id}/artifact", (
        "重跑未返回正式产物地址"
    )
    with urlopen(base + result_url, timeout=30) as response:
        assert response.status == 200, "正式产物不可读取"
        artifact = response.read().decode("utf-8")
    assert revised_fact in artifact, "正式产物未包含修订文件中的唯一事实"
    assert original_fact not in artifact, "正式产物仍使用旧输入"
    assert "[[业务失败]]" not in artifact, "正式产物包含失败标记"
    assert artifact == rerun["output"], "下载产物与运行输出不一致"
    evidence.update(
        {
            "status": "completed",
            "rerun": {
                "run_id": rerun_id,
                "status": rerun["status"],
                "source_run_id": rerun["source_run_id"],
                "inherited_inputs_verified": True,
            },
            "original_run_preserved": True,
            "input_difference_fields": ["document"],
            "artifact": {
                "read_from_result_url": True,
                "revised_fact_verified": True,
                "old_fact_absent": True,
                "matches_run_output": True,
            },
        }
    )
    exit_code = 0
except BaseException as error:
    evidence["phase"] = phase
    evidence["error_type"] = type(error).__name__
    print(f"恢复冒烟失败：{phase}（{type(error).__name__}；详情已脱敏）", file=sys.stderr)
finally:
    if server is not None:
        stop_server(server)
        if server.stdout is not None:
            server.stdout.close()
    (run_dir / "evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
if exit_code == 0:
    print("恢复冒烟通过：失败记录保留，修订文件已关联重跑，真实产物回读一致。")
raise SystemExit(exit_code)
PY
WORKER_PID=$!
wait "$WORKER_PID"
WORKER_PID=
