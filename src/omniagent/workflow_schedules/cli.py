"""简体中文的本地工作流定时任务命令。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..task_recipes import TaskRecipeStore


def _data_dir(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--data-dir", default=".folder_tasks", help="文件任务工作区目录（默认：.folder_tasks）"
    )


def _pairs(items: list[str], option: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"{option} 格式应为 NAME=VALUE")
        name, value = item.split("=", 1)
        if not name or name in values:
            raise SystemExit(f"{option} 中的字段名必须非空且不能重复。")
        values[name] = value
    return values


def _input_values(
    recipe_store: TaskRecipeStore,
    workflow_id: str,
    args,
    existing: dict[str, str] | None = None,
) -> dict[str, str]:
    recipe = recipe_store.get(workflow_id)
    supplied = _pairs(args.input, "--input")
    files = _pairs(args.file, "--file")
    duplicates = set(supplied) & set(files)
    if duplicates:
        names = ", ".join(sorted(duplicates))
        raise SystemExit(f"字段不能同时通过 --input 和 --file 提供：{names}")
    values = dict(existing or {})
    values.update(supplied)
    fields = {field.name: field for field in recipe.fields}
    for name, filename in files.items():
        field = fields.get(name)
        if field is None:
            raise SystemExit(f"工作流中没有字段：{name}")
        if field.kind != "attachment":
            raise SystemExit(f"字段 {name!r} 不是附件字段，不能使用 --file。")
        try:
            values[name] = Path(filename).expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise SystemExit(f"无法读取附件 {filename!r}：{error}") from error
    try:
        recipe.render(values)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    return values


def _emit(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omniagent workflow-schedules",
        description="为已保存的工作流设置一次、每天或每周自动运行。",
    )
    actions = parser.add_subparsers(dest="action", required=True)

    listing = actions.add_parser("list", help="列出定时任务及下三次运行时间")
    _data_dir(listing)

    showing = actions.add_parser("show", help="查看定时任务、时区和历史成果")
    showing.add_argument("schedule_id", help="定时任务编号")
    _data_dir(showing)

    creating = actions.add_parser("create", help="为已保存的工作流新建定时任务")
    creating.add_argument("workflow_id", help="任务模板编号")
    creating.add_argument("--frequency", required=True, choices=("once", "daily", "weekly"),
                          help="运行频率：一次、每天或每周")
    creating.add_argument("--at", required=True, metavar="本地日期时间",
                          help="首次运行时间，格式为 YYYY-MM-DDTHH:MM")
    creating.add_argument("--timezone", required=True, help="IANA 时区，例如 Asia/Shanghai")
    creating.add_argument("--input", action="append", default=[], metavar="名称=内容",
                          help="保存工作流文本字段，可重复指定")
    creating.add_argument("--file", action="append", default=[], metavar="名称=路径",
                          help="保存 UTF-8 附件字段，可重复指定")
    creating.add_argument("--provider", help="此任务使用的执行服务商，例如 local-text")
    _data_dir(creating)

    updating = actions.add_parser("update", help="修改频率、下次运行时间、时区或保存的输入")
    updating.add_argument("schedule_id", help="定时任务编号")
    updating.add_argument("--frequency", choices=("once", "daily", "weekly"), help="运行频率")
    updating.add_argument("--at", dest="start_at", metavar="本地日期时间",
                          help="新的首次或下次运行时间，格式为 YYYY-MM-DDTHH:MM")
    updating.add_argument("--timezone", help="新的 IANA 时区")
    updating.add_argument("--input", action="append", default=[], metavar="名称=内容",
                          help="替换保存的文本字段，可重复指定")
    updating.add_argument("--file", action="append", default=[], metavar="名称=路径",
                          help="替换保存的 UTF-8 附件字段，可重复指定")
    updating.add_argument("--provider", help="更换执行服务商")
    _data_dir(updating)

    for action, help_text in (("pause", "暂停定时任务"), ("resume", "恢复定时任务"),
                              ("delete", "删除定时任务")):
        command = actions.add_parser(action, help=help_text)
        command.add_argument("schedule_id", help="定时任务编号")
        _data_dir(command)

    args = parser.parse_args(argv)
    from . import WorkflowScheduleStore

    root = Path(args.data_dir).expanduser()
    store = WorkflowScheduleStore(root / "workflow-schedules.sqlite")
    recipes = TaskRecipeStore(root / "task-recipes")

    try:
        if args.action == "list":
            _emit(store.list())
            return 0
        if args.action == "show":
            _emit(store.get(args.schedule_id))
            return 0
        if args.action == "create":
            recipe = recipes.get(args.workflow_id)
            values = _input_values(recipes, args.workflow_id, args)
            _emit(store.create(
                args.workflow_id, values, args.frequency, args.timezone, args.at,
                provider=args.provider, workflow_name=recipe.name,
            ))
            return 0
        if args.action == "update":
            current = store.get(args.schedule_id)
            changes = {}
            for name in ("frequency", "timezone", "start_at", "provider"):
                value = getattr(args, name)
                if value is not None:
                    changes[name] = value
            if args.input or args.file:
                changes["values"] = _input_values(
                    recipes, current["workflow_id"], args, current["values"]
                )
            _emit(store.update(args.schedule_id, **changes))
            return 0
        if args.action in {"pause", "resume"}:
            _emit(getattr(store, args.action)(args.schedule_id))
            return 0
        store.delete(args.schedule_id)
        _emit({"deleted": True, "schedule_id": args.schedule_id})
        return 0
    except (FileNotFoundError, KeyError) as error:
        raise SystemExit("未找到指定的工作流或定时任务。") from error
    except (TypeError, ValueError) as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    raise SystemExit(main())
