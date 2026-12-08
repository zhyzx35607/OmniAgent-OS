"""CSV 表格运行界面命令。"""

from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omniagent table-runs",
        description="启动表格运行工作区，上传 CSV 并逐行运行已有工作流。",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("web", help="启动本地表格运行界面")
    web.add_argument("--host", default="127.0.0.1", help="本地监听地址")
    web.add_argument("--port", default=8765, type=int, help="本地监听端口")
    web.add_argument("--data-dir", default=".folder_tasks", help="运行数据目录")
    web.add_argument("--policy", help="工作流执行策略文件")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "web":
        from ..folder_tasks.runner import load_policy
        from ..folder_tasks.webapp import serve
        from ..workflow_schedules import WorkflowScheduleRunner

        schedules = WorkflowScheduleRunner(args.data_dir)
        schedules.start()
        try:
            serve(
                args.host,
                args.port,
                args.data_dir,
                policy=load_policy(args.policy),
                landing_path="table-runs",
            )
        finally:
            schedules.stop()
        return 0
    return 2
