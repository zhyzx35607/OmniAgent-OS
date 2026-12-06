"""简体中文 CSV 批次命令。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .core import BatchJobService


def _mapping(items: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise SystemExit("--map 格式为 工作流输入字段=CSV列名")
        field, column = item.split("=", 1)
        if not field or not column or field in result:
            raise SystemExit("--map 字段和列名不能为空，工作流输入字段不能重复")
        result[field] = column
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omniagent batch",
        description="预览 CSV、映射已有工作流输入，并为每一行启动独立任务。",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument("--data-dir", default=".folder_tasks", help="本地任务工作区")

    preview = commands.add_parser("preview", help="预览 CSV 并确认输入列映射")
    preview.add_argument("--recipe", required=True, help="已导入工作流的编号")
    preview.add_argument("--csv", required=True, help="待导入的 CSV 文件")
    preview.add_argument("--map", action="append", default=[], metavar="字段=列名")
    preview.add_argument("--id-column", help="保留在结果导出中的原始行标识列")
    common(preview)

    run = commands.add_parser("run", help="确认映射并启动每一行任务")
    run.add_argument("--recipe", required=True, help="已导入工作流的编号")
    run.add_argument("--csv", required=True, help="待导入的 CSV 文件")
    run.add_argument("--map", action="append", default=[], metavar="字段=列名")
    run.add_argument("--id-column", help="保留在结果导出中的原始行标识列")
    run.add_argument("--provider", default="local-text", help="执行器：local-text 或模型供应商")
    common(run)

    show = commands.add_parser("show", help="查看批次进度和逐行任务链接")
    show.add_argument("batch_id")
    common(show)
    stop = commands.add_parser("stop", help="停止派发尚未启动的行")
    stop.add_argument("batch_id")
    common(stop)
    export = commands.add_parser("export", help="导出每行标识、状态和任务链接")
    export.add_argument("batch_id")
    export.add_argument("--output", required=True, help="导出 CSV 文件路径")
    common(export)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    service = BatchJobService(args.data_dir)
    if args.command == "preview":
        csv_text = Path(args.csv).read_text(encoding="utf-8-sig")
        result = service.preview(
            args.recipe, csv_text, _mapping(args.map), args.id_column
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "run":
        csv_text = Path(args.csv).read_text(encoding="utf-8-sig")
        batch = service.create(
            args.recipe,
            csv_text,
            _mapping(args.map),
            id_column=args.id_column,
            source_name=Path(args.csv).name,
        )
        print(json.dumps(service.run(batch["id"], args.provider), ensure_ascii=False, indent=2))
        return 0
    if args.command == "show":
        print(json.dumps(service.get(args.batch_id), ensure_ascii=False, indent=2))
        return 0
    if args.command == "stop":
        print(json.dumps(service.stop(args.batch_id), ensure_ascii=False, indent=2))
        return 0
    if args.command == "export":
        Path(args.output).write_text(service.export_csv(args.batch_id), encoding="utf-8-sig")
        print(f"批次状态已导出：{args.output}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
