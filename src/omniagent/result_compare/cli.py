"""Command-line comparison of two saved folder-task runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .core import ComparisonStore
from .report import render_html

_STATUS_LABELS = {
    "completed": "已完成",
    "failed": "失败",
    "added": "新增",
    "removed": "已删除",
    "changed": "内容已变化",
    "unchanged": "内容未变化",
    "missing": "缺失",
    "unknown": "未知",
}
_KIND_LABELS = {"text": "文本", "image": "图片", "binary": "二进制"}


class _ChineseArgumentParser(argparse.ArgumentParser):
    def format_usage(self) -> str:
        return super().format_usage().replace("usage:", "用法：", 1)

    def format_help(self) -> str:
        return (
            super()
            .format_help()
            .replace("usage:", "用法：", 1)
            .replace("positional arguments:", "位置参数：")
            .replace("options:", "选项：")
            .replace("optional arguments:", "可选参数：")
        )

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: 错误：{_argument_error(message)}", file=sys.stderr)
        raise SystemExit(2)


def _argument_error(message: str) -> str:
    if message.startswith("the following arguments are required:"):
        missing = message.partition(":")[2].strip()
        names = {
            "left_run_id": "左侧运行 ID",
            "right_run_id": "右侧运行 ID",
            "左侧运行ID": "左侧运行 ID",
            "右侧运行ID": "右侧运行 ID",
        }
        translated = "、".join(names.get(name.strip(), name.strip()) for name in missing.split(","))
        return f"缺少必填参数：{translated}。"
    if message.startswith("unrecognized arguments:"):
        return f"无法识别的参数：{message.partition(':')[2].strip()}。"
    if message.startswith("argument ") and message.endswith(": expected one argument"):
        option = message[len("argument ") :].partition(":")[0]
        return f"参数 {option} 缺少对应的值。"
    if message.startswith("argument --format: invalid choice:"):
        value = message.partition("invalid choice:")[2].partition("(choose from")[0].strip()
        return f"输出格式 {value} 无效；请选择 json 或 text。"
    return "命令参数无效。请使用 --help 查看用法。"


def _status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status or "未知")


def _file_availability(side: dict[str, Any] | None, label: str) -> str:
    if side is None:
        return f"此运行没有该{label}"
    if side.get("missing"):
        return f"{label}文件缺失（有记录，但无法读取实际文件）"
    return f"{label}存在"


def _comparison_error(error: Exception) -> str:
    if isinstance(error, KeyError):
        run_id = error.args[0] if error.args else "未知"
        return f"找不到运行记录：{run_id}。请检查运行 ID 和数据目录。"
    if isinstance(error, FileNotFoundError):
        return "找不到比较数据或运行产物文件。请检查数据目录是否正确。"
    if isinstance(error, PermissionError):
        return "没有权限读取或写入比较数据。"
    messages = {
        "run IDs must be text": "运行 ID 必须是文本。",
        "choose two different runs": "左右运行 ID 必须不同。",
        "both runs must be finished": "左右运行都必须已结束（完成或失败）。",
        "recipe run has not finished": "该运行尚未结束，暂时无法比较。",
        "preferred run must belong to this comparison": (
            "优先运行必须是本次比较中的左侧或右侧运行。"
        ),
        "notes must be text": "备注必须是文本。",
        "saved comparison is invalid": "已保存的比较记录无效。",
    }
    if isinstance(error, ValueError):
        return messages.get(str(error), f"比较数据无效：{error}")
    if isinstance(error, OSError):
        return "读取或写入比较数据失败。请检查数据目录及文件权限。"
    return f"比较失败：{error}"


def _file_details(side: dict[str, Any] | None) -> dict[str, Any] | None:
    if side is None:
        return None
    return {key: value for key, value in side.items() if key != "data_url"}


def _json_file_diffs(items: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    result = []
    for item in items:
        result.append(
            {
                **item,
                "left": _file_details(item.get("left")),
                "right": _file_details(item.get("right")),
                "状态说明": _status_label(item["status"]),
                f"{label}类型": _KIND_LABELS.get(item["kind"], item["kind"]),
                "左侧": _file_availability(item.get("left"), label),
                "右侧": _file_availability(item.get("right"), label),
                "文本差异": item.get("diff"),
            }
        )
    return result


def _json_output(comparison: dict[str, Any]) -> dict[str, Any]:
    left, right = comparison["left"], comparison["right"]
    return {
        "comparison_id": comparison["id"],
        "left_run_id": left["run_id"],
        "right_run_id": right["run_id"],
        "left_status": left["status"],
        "right_status": right["status"],
        "left_instruction": left.get("instruction", ""),
        "right_instruction": right.get("instruction", ""),
        "left_summary": left["summary"],
        "right_summary": right["summary"],
        "summary_status": comparison["summary_status"],
        "summary_diff": comparison["summary_diff"],
        "preferred_run_id": comparison["preferred_run_id"],
        "notes": comparison["notes"],
        "运行状态": {
            "左侧": {"运行 ID": left["run_id"], "状态": _status_label(left["status"])},
            "右侧": {"运行 ID": right["run_id"], "状态": _status_label(right["status"])},
        },
        "摘要对比": {
            "状态": _status_label(comparison["summary_status"]),
            "左侧摘要": left["summary"],
            "右侧摘要": right["summary"],
            "差异": comparison["summary_diff"],
        },
        "input_diffs": _json_file_diffs(comparison["input_diffs"], "输入"),
        "artifacts": _json_file_diffs(comparison["artifacts"], "产物"),
    }


def _file_description(side: dict[str, Any] | None, label: str) -> str:
    details = [_file_availability(side, label)]
    if side is not None:
        details.append(f"媒体类型：{side['media_type']}")
        size = side.get("size")
        details.append(f"大小：{size} 字节" if size is not None else "大小：未知")
        if side.get("content_hash"):
            details.append(f"SHA-256：{side['content_hash']}")
    return "；".join(details)


def _text_file_diffs(
    items: list[dict[str, Any]], label: str, *, show_text: bool = False
) -> list[str]:
    counts = {
        status: sum(item["status"] == status for item in items)
        for status in ("added", "removed", "changed", "unchanged", "missing")
    }
    lines = ["；".join(f"{_status_label(status)} {count}" for status, count in counts.items())]
    if not items:
        lines.append(f"左右运行都没有记录{label}。")
    for item in items:
        kind = _KIND_LABELS.get(item["kind"], item["kind"])
        lines.append(f"[{_status_label(item['status'])}] {item['path']}（{kind}）")
        for key, side_label in (("left", "左侧"), ("right", "右侧")):
            side = item[key]
            lines.append(f"  {side_label}：{_file_description(side, label)}")
            if show_text and side is not None and "text" in side:
                lines.extend([f"  {side_label}文本：", side["text"] or "（空文本）"])
        if item["diff"]:
            lines.extend(["  文本差异（- 为左侧，+ 为右侧）：", item["diff"].rstrip("\n")])
    return lines


def _text_output(output: dict[str, Any]) -> str:
    lines = [
        f"运行结果比较：{output['comparison_id']}",
        f"左侧运行 ID：{output['left_run_id']} | 右侧运行 ID：{output['right_run_id']}",
        f"左侧状态：{_status_label(output['left_status'])}"
        f" | 右侧状态：{_status_label(output['right_status'])}",
        "",
        f"摘要对比：{_status_label(output['summary_status'])}",
        "左侧摘要：",
        output["left_summary"] or "（无摘要）",
        "右侧摘要：",
        output["right_summary"] or "（无摘要）",
    ]
    if output["summary_diff"]:
        lines.extend(["摘要差异（- 为左侧，+ 为右侧）：", output["summary_diff"].rstrip("\n")])
    lines.extend(
        [
            "",
            "输入对比（按路径匹配，以左侧为基准）：",
            "左侧任务说明：",
            output["left_instruction"] or "（无任务说明）",
            "右侧任务说明：",
            output["right_instruction"] or "（无任务说明）",
        ]
    )
    lines.extend(_text_file_diffs(output["input_diffs"], "输入", show_text=True))
    lines.extend(["", "产物对比（按路径匹配，以左侧为基准）："])
    lines.extend(_text_file_diffs(output["artifacts"], "产物"))
    lines.extend(
        [
            "",
            f"首选运行：{output['preferred_run_id'] or '（未选择）'}",
            f"备注：{output['notes'] or '（无）'}",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = _ChineseArgumentParser(
        prog="omniagent compare",
        description="比较两个已保存且已结束的运行，显示任务说明、输入、摘要和实际产物差异。",
        add_help=False,
    )
    parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    parser.add_argument("left_run_id", metavar="左侧运行ID", help="要比较的左侧运行 ID")
    parser.add_argument("right_run_id", metavar="右侧运行ID", help="要比较的右侧运行 ID")
    parser.add_argument(
        "--data-dir",
        default=".folder_tasks",
        metavar="目录",
        help="运行数据目录（默认：.folder_tasks）",
    )
    parser.add_argument("--html", metavar="文件", help="另存为便携式 HTML 比较报告")
    parser.add_argument("--notes", metavar="文本", help="为本次比较保存备注")
    parser.add_argument("--prefer", metavar="运行ID", help="首选运行 ID，也可填 left 或 right")
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="输出格式：json 为兼容的结构化数据（默认），text 为中文可读对照",
    )
    args = parser.parse_args(argv)
    try:
        store = ComparisonStore(args.data_dir)
        comparison = store.create(args.left_run_id, args.right_run_id)
        preferred = args.prefer
        if preferred in {"left", "right"}:
            preferred = comparison[preferred]["run_id"]
        updates = {}
        if args.notes is not None:
            updates["notes"] = args.notes
        if preferred is not None:
            updates["preferred_run_id"] = preferred
        if updates:
            comparison = store.update(comparison["id"], **updates)
        html_file = None
        if args.html:
            destination = Path(args.html)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(render_html(comparison), encoding="utf-8")
            html_file = str(destination.resolve())
        output = _json_output(comparison)
        if html_file is not None:
            output["html_file"] = html_file
        if args.format == "text":
            text = _text_output(output)
            if html_file is not None:
                text += f"\nHTML 报告：{html_file}"
            print(text)
        else:
            print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError) as error:
        print(f"比较失败：{_comparison_error(error)}", file=sys.stderr)
        return 2
    return 0
