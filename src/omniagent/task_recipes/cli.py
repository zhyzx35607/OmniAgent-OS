"""Command-line access to the local task recipe library."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..run_rerun import resolve_source_run, safe_input_projection
from . import TaskRecipeStore, submit_recipe


def add_recipe_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("recipe", help="预览并运行可重复使用的任务配方")
    _localize_parser(parser)
    actions = parser.add_subparsers(dest="recipe_command", required=True)

    listing = actions.add_parser("list", help="列出已保存的配方")
    _localize_parser(listing)
    _add_store(listing)

    show = actions.add_parser("show", help="查看配方及其运行状态")
    _localize_parser(show)
    show.add_argument("recipe_id", metavar="配方ID", help="配方 ID")
    _add_store(show)

    imported = actions.add_parser("import", help="导入可移植的配方定义")
    _localize_parser(imported)
    imported.add_argument("file", metavar="文件", help="配方 JSON 定义文件")
    _add_store(imported)

    save_from_run = actions.add_parser("save-from-run", help="从成功的文件任务运行创建配方")
    _localize_parser(save_from_run)
    save_from_run.add_argument("run_id", metavar="运行ID", help="文件任务运行 ID")
    save_from_run.add_argument("document_id", metavar="文档ID", help="成功文档的 ID")
    save_from_run.add_argument("--name", required=True, metavar="名称", help="配方名称")
    save_from_run.add_argument("--description", default="", metavar="说明", help="配方说明")
    save_from_run.add_argument(
        "--variable", action="append", default=[], metavar="名称=指令文本",
        help="将指令中的指定文本替换为运行时变量，可重复使用",
    )
    save_from_run.add_argument(
        "--attachment", action="append", default=[], metavar="名称=标签",
        help="在指令末尾添加文本附件字段，可重复使用",
    )
    save_from_run.add_argument(
        "--data-dir", default=".folder_tasks", metavar="目录", help="文件任务数据目录",
    )
    _add_store(save_from_run)

    preview = actions.add_parser("preview", help="填入新值并预览完整指令")
    _localize_parser(preview)
    preview.add_argument("recipe_id", metavar="配方ID", help="配方 ID")
    _add_inputs(preview)
    _add_store(preview)

    run = actions.add_parser("run", help="根据配方提交新任务")
    _localize_parser(run)
    run.add_argument("recipe_id", metavar="配方ID", help="配方 ID")
    _add_inputs(run)
    _add_run_options(run)
    _add_store(run)

    rerun = actions.add_parser("rerun", help="复用历史运行参数并提交新任务")
    _localize_parser(rerun)
    rerun.add_argument("recipe_id", metavar="配方ID", help="配方 ID")
    rerun.add_argument("run_id", metavar="运行ID", help="要复用参数的历史运行 ID")
    _add_inputs(rerun)
    _add_run_options(rerun)
    _add_store(rerun)


def _add_run_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--trace", default="omniagent.sqlite", metavar="文件", help="运行跟踪数据库"
    )
    parser.add_argument(
        "--scheduler", default="scheduler.jsonl", metavar="文件", help="调度记录文件"
    )
    parser.add_argument(
        "--artifacts", default="omniagent-artifacts", metavar="目录", help="产物目录"
    )
    parser.add_argument("--policy", metavar="文件", help="能力策略文件")
    parser.add_argument("--approve", action="store_true", help="批准受策略控制的任务提交")
    parser.add_argument("--offline", action="store_true", help="使用确定性模拟提供方")


def _add_store(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--store",
        default=str(Path.home() / ".local/share/omniagent/task-recipes"),
        metavar="目录",
        help="配方存储目录",
    )


def _add_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--input", action="append", default=[], metavar="名称=值", help="设置配方输入字段的值"
    )
    parser.add_argument(
        "--file", action="append", default=[], metavar="名称=路径",
        help="将 UTF-8 文本文件读入附件字段",
    )


def _localize_parser(parser: argparse.ArgumentParser) -> None:
    parser._positionals.title = "位置参数"
    parser._optionals.title = "选项"
    parser._option_string_actions["--help"].help = "显示此帮助信息并退出"


def _assignments(items: list[str], option: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise SystemExit(f"{option} expects NAME=VALUE")
        name, value = item.split("=", 1)
        if not name or name in values:
            raise SystemExit(f"{option} names must be non-empty and unique")
        values[name] = value
    return values


def _runtime_values(
    args: argparse.Namespace, recipe, base_values: dict[str, Any] | None = None
) -> dict[str, Any]:
    values = dict(base_values or {})
    values.update(_assignments(args.input, "--input"))
    files = _assignments(args.file, "--file")
    duplicates = set(args.input and _assignments(args.input, "--input")) & set(files)
    if duplicates:
        raise SystemExit(f"fields supplied more than once: {', '.join(sorted(duplicates))}")
    fields = {field.name: field for field in recipe.fields}
    for name, filename in files.items():
        if name not in fields:
            raise SystemExit(f"unknown recipe field: {name}")
        if fields[name].kind != "attachment":
            raise SystemExit(f"recipe field {name!r} is not an attachment field")
        try:
            values[name] = Path(filename).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise SystemExit(f"could not read text attachment {filename!r}: {error}") from error
    for field in recipe.fields:
        if (
            field.kind == "attachment"
            and field.required
            and not values.get(field.name, field.default).strip()
        ):
            raise SystemExit(f"attachment field {field.name!r} needs --file or --input")
    return values


def run_recipe_command(args: argparse.Namespace) -> int:
    store = TaskRecipeStore(args.store)
    if args.recipe_command == "list":
        print(
            json.dumps(
                [
                    {
                        "id": recipe.id,
                        "name": recipe.name,
                        "description": recipe.description,
                        "fields": [field.to_dict() for field in recipe.fields],
                        "run_count": len(store.run_history(recipe.id)),
                    }
                    for recipe in store.list()
                ],
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    if args.recipe_command == "import":
        recipe = store.import_definition(args.file)
        print(json.dumps(recipe.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    if args.recipe_command == "save-from-run":
        from ..folder_tasks.manager import FolderTaskManager
        from ..run_to_workflow import create_recipe_from_run

        variables = _assignments(args.variable, "--variable")
        attachments = _assignments(args.attachment, "--attachment")
        duplicates = set(variables) & set(attachments)
        if duplicates:
            raise SystemExit(f"fields supplied more than once: {', '.join(sorted(duplicates))}")
        try:
            recipe = create_recipe_from_run(
                FolderTaskManager(args.data_dir),
                store,
                run_id=args.run_id,
                document_id=args.document_id,
                name=args.name,
                description=args.description,
                variable_fields=[
                    {
                        "name": name,
                        "source": source,
                        "label": name.replace("_", " ").title(),
                    }
                    for name, source in variables.items()
                ],
                attachment_fields=[
                    {"name": name, "label": label}
                    for name, label in attachments.items()
                ],
            )
        except (KeyError, OSError, UnicodeError, ValueError) as error:
            raise SystemExit(str(error)) from error
        print(json.dumps(recipe.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    recipe = store.get(args.recipe_id)
    if args.recipe_command == "show":
        history = []
        for record in store.run_history(recipe.id):
            safe_record = dict(record)
            if isinstance(safe_record.get("inputs"), dict):
                safe_record["inputs"] = safe_input_projection(safe_record["inputs"])
            history.append(safe_record)
        print(
            json.dumps(
                {"recipe": recipe.to_dict(), "history": history},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    source_run_id = None
    base_values = None
    if args.recipe_command == "rerun":
        source_run_id = args.run_id
        try:
            _, base_values = resolve_source_run(store, recipe.id, source_run_id)
        except KeyError as error:
            raise SystemExit(
                f"配方 {recipe.id!r} 中找不到运行记录 {source_run_id!r}。"
            ) from error
        except ValueError as error:
            raise SystemExit(str(error)) from error

    values = _runtime_values(args, recipe, base_values)
    if args.recipe_command == "preview":
        try:
            print(recipe.render(values))
        except ValueError as error:
            raise SystemExit(str(error)) from error
        return 0

    effective_values = {
        field.name: values.get(field.name, field.default) for field in recipe.fields
    }
    try:
        result = submit_recipe(
            recipe,
            effective_values,
            trace_path=args.trace,
            scheduler_path=args.scheduler,
            artifacts_path=args.artifacts,
            policy_path=args.policy,
            approved=args.approve,
            offline=args.offline,
        )
    except ValueError as error:
        raise SystemExit(str(error)) from error
    if result["status"] != "approval_required":
        record: dict[str, Any] = {
            "run_id": result["run_id"],
            "status": result["status"],
            "inputs": safe_input_projection(effective_values),
        }
        if source_run_id:
            record["source_run_id"] = source_run_id
        store.record_run(recipe.id, record)
    visible: dict[str, Any] = {
        "run_id": result["run_id"],
        "status": result["status"],
        "decision": result.get("decision"),
        "artifacts": result.get("artifacts", []),
    }
    if source_run_id:
        visible["source_run_id"] = source_run_id
    print(json.dumps(visible, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["status"] == "completed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m omniagent.task_recipes")
    _localize_parser(parser)
    commands = parser.add_subparsers(dest="command")
    add_recipe_parser(commands)
    args = parser.parse_args(["recipe", *(sys.argv[1:] if argv is None else argv)])
    return run_recipe_command(args)

