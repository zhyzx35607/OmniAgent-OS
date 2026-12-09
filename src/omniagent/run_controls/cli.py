"""命令行运行控制入口。"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

_ACTIONS = {
    "状态": None,
    "暂停": "pause",
    "继续": "resume",
    "取消": "cancel",
}

_ACTION_LABELS = {
    "pause": "暂停运行",
    "resume": "继续运行",
    "cancel": "取消运行",
}

_STATUS_LABELS = {
    "queued": "排队中",
    "running": "运行中",
    "paused": "已暂停",
    "cancelling": "正在取消",
    "cancelled": "已取消",
    "completed": "已完成",
    "failed": "失败",
    "awaiting_answer": "等待答复",
    "awaiting_approval": "等待审批",
    "succeeded": "已完成",
}


def add_run_control_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        "运行控制",
        help="查看运行状态，并暂停、继续或取消代理任务",
        description="按运行编号查看进度，或暂停、继续、取消代理任务。",
    )
    parser._positionals.title = "位置参数"
    parser._optionals.title = "选项"
    parser._option_string_actions["--help"].help = "显示此帮助信息并退出"
    actions = parser.add_subparsers(dest="run_control_action", required=True)
    help_text = {
        "状态": "查看运行状态、任务进度和最近控制日志",
        "暂停": "暂停正在执行的运行",
        "继续": "继续已暂停的运行",
        "取消": "取消仍在执行的运行",
    }
    for name in _ACTIONS:
        command = actions.add_parser(name, help=help_text[name], description=help_text[name])
        command._positionals.title = "位置参数"
        command._optionals.title = "选项"
        command.add_argument("run_id", metavar="运行编号", help="要查看或控制的运行编号")
        command.add_argument(
            "--服务地址",
            dest="service_url",
            default="http://127.0.0.1:8765",
            metavar="网址",
            help="文件任务服务地址（默认：http://127.0.0.1:8765）",
        )
        command._option_string_actions["--help"].help = "显示此帮助信息并退出"
        command.set_defaults(func=run_command)


def _status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status)


def _format_timestamp(value: Any) -> str:
    try:
        if isinstance(value, (int, float)):
            timestamp = datetime.fromtimestamp(value, tz=UTC)
        elif isinstance(value, str):
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            return "时间未知"
    except (OverflowError, OSError, ValueError):
        return "时间未知"
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _print_run(run: dict[str, Any]) -> None:
    documents = run.get("documents", [])
    if not isinstance(documents, list):
        documents = []
    succeeded = sum(
        isinstance(document, dict)
        and document.get("status") in {"succeeded", "success", "completed"}
        for document in documents
    )
    run_id = run.get("run_id", run.get("id", "未知"))
    status = run.get("status", "unknown")
    print(f"运行编号 {run_id}")
    print(f"运行状态 {_status_label(status)}（{status}）")
    print(f"任务进度 {succeeded}/{len(documents)} 项已完成")
    if documents:
        print("任务明细")
        for document in documents:
            if not isinstance(document, dict):
                continue
            path = document.get("path") or document.get("id", "未知任务")
            status = document.get("status", "unknown")
            print(f"  {path}  {_status_label(status)}（{status}）")

    logs = run.get("control_log", [])
    if not isinstance(logs, list):
        logs = []
    if logs:
        print("最近控制日志")
        for record in logs[-5:]:
            if not isinstance(record, dict):
                continue
            action = record.get("action", "控制")
            status = record.get("status")
            message = (
                f"  {_format_timestamp(record.get('timestamp'))}  "
                f"{_ACTION_LABELS.get(action, action)}"
            )
            if status:
                message += f"，状态 {_status_label(status)}（{status}）"
            print(message)
    else:
        print("暂无控制日志")


def _request_run(service_url: str, run_id: str, action: str | None) -> dict[str, Any]:
    url = f"{service_url.rstrip('/')}/api/runs/{quote(run_id, safe='')}"
    body = None
    headers = {}
    method = "GET"
    if action is not None:
        url += "/control"
        body = json.dumps({"action": action}).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        try:
            details = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            details = {}
        message = details.get("error") if isinstance(details, dict) else None
        if error.code == 404:
            raise SystemExit(message or f"未找到运行记录 {run_id}") from error
        raise SystemExit(message or f"运行服务返回错误（HTTP {error.code}）") from error
    except (URLError, TimeoutError) as error:
        reason = getattr(error, "reason", error)
        raise SystemExit(
            f"无法连接运行服务 {service_url}：{reason}。请先启动文件任务网页服务。"
        ) from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SystemExit("运行服务返回了无效的 JSON 数据。") from error
    if not isinstance(payload, dict):
        raise SystemExit("运行服务返回的数据格式无效。")
    if isinstance(payload.get("run"), dict):
        payload = payload["run"]
    return payload


def run_command(args: argparse.Namespace) -> int:
    action = _ACTIONS[args.run_control_action]
    run = _request_run(args.service_url, args.run_id, action)

    if action:
        feedback = {"pause": "已暂停运行", "resume": "已继续运行", "cancel": "已取消运行"}
        if action == "cancel" and run.get("status") == "cancelling":
            print("已提交取消请求，等待当前步骤停止")
        else:
            print(feedback[action])
    _print_run(run)
    return 0
