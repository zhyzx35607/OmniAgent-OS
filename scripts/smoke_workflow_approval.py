#!/usr/bin/env python3
"""通过真实本地应用验证工作流暂停、人工确认和后续步骤恢复。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def request(base: str, path: str, payload: object | None = None) -> tuple[bytes, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=30) as response:
            return response.read(), response.headers.get("content-type", "")
    except HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise RuntimeError(f"{path} 返回 HTTP {error.code}：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法访问 {path}：{error.reason}") from error


def json_request(base: str, path: str, payload: object | None = None) -> dict:
    body, content_type = request(base, path, payload)
    if "json" not in content_type:
        raise RuntimeError(f"{path} 未返回 JSON：{content_type}")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise RuntimeError(f"{path} 未返回 JSON 对象")
    return result.get("run", result)


def start_server(data_dir: Path, environment: dict[str, str]) -> tuple[subprocess.Popen, str]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-u",
            "-m",
            "omniagent.cli",
            "folder-tasks",
            "web",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--data-dir",
            str(data_dir),
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        raise RuntimeError(f"文件任务应用未能启动：{line.strip()}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def workflow_file(path: Path, workflow_id: str = "approval-smoke") -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "id": workflow_id,
                "max_concurrency": 1,
                "tasks": [
                    {
                        "id": "prepare",
                        "payload": {
                            "operation": "copy",
                            "input": "待审核结果：本次变更影响 3 个服务。",
                        },
                    },
                    {
                        "id": "review",
                        "depends_on": ["prepare"],
                        "payload": {
                            "type": "approval",
                            "prompt": "请核对影响范围后确认继续。",
                        },
                    },
                    {
                        "id": "continue",
                        "depends_on": ["review"],
                        "payload": {
                            "operation": "append",
                            "suffix": " 已获人工确认并继续执行。",
                        },
                    },
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def create_run(workflow: Path, data_dir: Path, environment: dict[str, str]) -> dict:
    created = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.cli",
            "run-replay",
            "create",
            "--workflow",
            str(workflow),
            "--runs",
            str(data_dir / "run-replay"),
            "--artifacts",
            str(data_dir / "run-replay-artifacts"),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if created.returncode:
        raise RuntimeError(f"真实工作流创建失败：{created.stderr.strip()}")
    return json.loads(created.stdout)


def check_pending(run: dict) -> None:
    if run.get("status") != "awaiting_approval":
        raise RuntimeError(f"运行没有在确认步骤暂停：{run.get('status')}")
    approval = run.get("approval")
    if not approval or approval.get("status") != "pending":
        raise RuntimeError(f"运行详情缺少待确认信息：{approval}")
    if approval.get("result") != "待审核结果：本次变更影响 3 个服务。":
        raise RuntimeError(f"待确认结果与工作流输出不符：{approval.get('result')}")
    states = {step["step_id"]: step.get("status") for step in run.get("steps", [])}
    if states != {"prepare": "succeeded", "review": "awaiting_approval", "continue": "pending"}:
        raise RuntimeError(f"确认前的步骤状态不符：{states}")


def main() -> int:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
    )
    scratch = ROOT / ".tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="workflow-approval-smoke-", dir=scratch) as temporary:
        work = Path(temporary)
        data_dir = work / "workspace"
        workflow = work / "approval.json"
        workflow_file(workflow)
        initial = create_run(workflow, data_dir, environment)
        run_id = initial["run_id"]
        if initial.get("status") != "awaiting_approval":
            raise RuntimeError(f"CLI 创建的运行没有暂停：{initial}")
        rejected_workflow = work / "approval-reject.json"
        workflow_file(rejected_workflow, "approval-reject-smoke")
        rejected_initial = create_run(rejected_workflow, data_dir, environment)
        rejected_run_id = rejected_initial["run_id"]
        if rejected_initial.get("status") != "awaiting_approval":
            raise RuntimeError(f"拒绝流程没有在确认步骤暂停：{rejected_initial}")

        process, base = start_server(data_dir, environment)
        try:
            page, content_type = request(base, f"/run-replay/{run_id}")
            page_text = page.decode("utf-8")
            if "text/html" not in content_type or not all(
                text in page_text for text in ("待确认结果", "记录意见", "确认继续", "拒绝并结束")
            ):
                raise RuntimeError("运行详情页没有展示人工确认结果和审核操作")

            api_path = f"/api/run-replay/{run_id}"
            current = json_request(base, api_path)
            check_pending(current)

            approval_path = f"/api/run-replay/{run_id}/approval"
            note = "已核对变更范围，影响服务数量合理。"
            after_note = json_request(
                base, approval_path, {"decision": "comment", "comment": note}
            )
            check_pending(after_note)
            if not any(item.get("comment") == note for item in after_note["approval"]["comments"]):
                raise RuntimeError("审核意见没有保存在运行详情中")

            completed = json_request(
                base,
                approval_path,
                {"decision": "approve", "comment": "已确认，可以继续。"},
            )
            if completed.get("status") != "succeeded":
                raise RuntimeError(f"确认后工作流未成功结束：{completed.get('status')}")
            steps = {step["step_id"]: step for step in completed.get("steps", [])}
            required_steps = ("prepare", "review", "continue")
            if any(
                steps.get(step_id, {}).get("status") != "succeeded"
                for step_id in required_steps
            ):
                raise RuntimeError(f"确认后步骤没有全部恢复并完成：{steps}")
            expected = "待审核结果：本次变更影响 3 个服务。 已获人工确认并继续执行。"
            if steps["continue"].get("output") != expected:
                raise RuntimeError(f"确认后的后续步骤输出不符：{steps['continue'].get('output')}")

            rejected = json_request(
                base,
                f"/api/run-replay/{rejected_run_id}/approval",
                {"decision": "reject", "comment": "影响范围不符合要求，停止执行。"},
            )
            if rejected.get("status") != "rejected":
                raise RuntimeError(f"拒绝后工作流没有结束：{rejected.get('status')}")
            if not rejected.get("approval") or rejected["approval"].get("status") != "rejected":
                raise RuntimeError(f"拒绝后的确认状态不符：{rejected.get('approval')}")
            rejected_steps = {
                step["step_id"]: step.get("status") for step in rejected.get("steps", [])
            }
            if rejected_steps != {
                "prepare": "succeeded",
                "review": "rejected",
                "continue": "pending",
            }:
                raise RuntimeError(f"拒绝后不应执行确认步骤之后的任务：{rejected_steps}")

            print(
                f"运行 {run_id} 已暂停，记录意见后确认并恢复后续步骤。"
                f"运行 {rejected_run_id} 被拒绝后结束，后续步骤未执行。"
            )
            return 0
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        raise SystemExit(f"工作流人工确认冒烟验证失败：{error}") from error
