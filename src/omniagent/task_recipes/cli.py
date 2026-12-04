"""Command-line access to the local task recipe library."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import TaskRecipeStore, submit_recipe


def add_recipe_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser("recipe", help="preview and run reusable task recipes")
    actions = parser.add_subparsers(dest="recipe_command", required=True)

    listing = actions.add_parser("list", help="show saved recipes")
    _add_store(listing)

    show = actions.add_parser("show", help="show a recipe and its run statuses")
    show.add_argument("recipe_id")
    _add_store(show)

    imported = actions.add_parser("import", help="add a portable recipe definition")
    imported.add_argument("file")
    _add_store(imported)

    preview = actions.add_parser("preview", help="preview full instructions with new values")
    preview.add_argument("recipe_id")
    _add_inputs(preview)
    _add_store(preview)

    run = actions.add_parser("run", help="submit a fresh task from a recipe")
    run.add_argument("recipe_id")
    _add_inputs(run)
    run.add_argument("--trace", default="omniagent.sqlite")
    run.add_argument("--scheduler", default="scheduler.jsonl")
    run.add_argument("--artifacts", default="omniagent-artifacts")
    run.add_argument("--policy", help="capability policy document")
    run.add_argument("--approve", action="store_true", help="approve a policy-gated submission")
    run.add_argument("--offline", action="store_true", help="use the deterministic mock provider")
    _add_store(run)


def _add_store(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--store", default=str(Path.home() / ".local/share/omniagent/task-recipes")
    )


def _add_inputs(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument(
        "--file", action="append", default=[], metavar="NAME=PATH",
        help="read a UTF-8 text file into an attachment field",
    )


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


def _runtime_values(args: argparse.Namespace, recipe) -> dict[str, str]:
    values = _assignments(args.input, "--input")
    files = _assignments(args.file, "--file")
    duplicates = set(values) & set(files)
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

    recipe = store.get(args.recipe_id)
    if args.recipe_command == "show":
        print(
            json.dumps(
                {"recipe": recipe.to_dict(), "history": store.run_history(recipe.id)},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return 0

    values = _runtime_values(args, recipe)
    if args.recipe_command == "preview":
        try:
            print(recipe.render(values))
        except ValueError as error:
            raise SystemExit(str(error)) from error
        return 0

    result = submit_recipe(
        recipe,
        values,
        trace_path=args.trace,
        scheduler_path=args.scheduler,
        artifacts_path=args.artifacts,
        policy_path=args.policy,
        approved=args.approve,
        offline=args.offline,
    )
    if result["status"] != "approval_required":
        store.record_run(recipe.id, {"run_id": result["run_id"], "status": result["status"]})
    visible: dict[str, Any] = {
        "run_id": result["run_id"],
        "status": result["status"],
        "decision": result.get("decision"),
        "artifacts": result.get("artifacts", []),
    }
    print(json.dumps(visible, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result["status"] == "completed" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m omniagent.task_recipes")
    commands = parser.add_subparsers(dest="command")
    add_recipe_parser(commands)
    args = parser.parse_args(["recipe", *(sys.argv[1:] if argv is None else argv)])
    return run_recipe_command(args)

