"""Portable HTML summaries for saved-run comparisons."""

from __future__ import annotations

import html
from typing import Any
from urllib.parse import urlsplit


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _localized_status(value: object) -> str:
    status = str(value or "").lower()
    return {
        "completed": "已完成",
        "complete": "已完成",
        "succeeded": "已完成",
        "success": "已完成",
        "failed": "失败",
        "error": "失败",
        "blocked": "已阻止",
        "cancelled": "已取消",
        "canceled": "已取消",
        "paused": "已暂停",
        "running": "运行中",
        "pending": "排队中",
        "queued": "排队中",
        "retrying": "重试中",
        "unknown": "状态未知",
        "added": "新增",
        "removed": "已移除",
        "changed": "内容已变化",
        "unchanged": "内容相同",
        "missing": "文件缺失",
    }.get(status, str(value or "状态未知"))


def _run(run: dict[str, Any]) -> str:
    inputs = "".join(
        f'<section><h4>{_e(item.get("path", "输入"))}</h4>'
        f'<pre>{_e(item.get("text", "文件内容不可用"))}</pre></section>'
        for item in run.get("inputs", [])
    )
    metrics = run.get("metrics") or {}
    metric_rows = "".join(
        f"<tr><th>{_e({'elapsed_seconds': '耗时（秒）'}.get(name, name))}</th>"
        f"<td>{_e(value)}</td></tr>"
        for name, value in sorted(metrics.items())
    ) or '<tr><td colspan="2">未记录运行指标</td></tr>'
    return (
        '<article class="panel"><h3>' + _e(run.get("run_id", "运行记录")) + "</h3>"
        f'<p class="status">{_e(_localized_status(run.get("status")))}</p>'
        f'<p>{_link(run.get("detail_url"), "打开运行详情")} '
        f'{_link(run.get("download_url"), "下载运行结果")}</p>'
        f'<h4>工作流指令</h4><pre>{_e(run.get("instruction", "未保存指令"))}</pre>'
        f'<h4>运行输出</h4><pre>{_e(run.get("summary", "没有生成文本输出"))}</pre>'
        f"{inputs}<table><tbody>{metric_rows}</tbody></table></article>"
    )


def _link(url: object, label: str) -> str:
    if not isinstance(url, str) or not url.startswith("/") or "\\" in url:
        return ""
    if any(ord(char) < 0x20 for char in url):
        return ""
    parsed = urlsplit(url)
    if url.startswith("//") or parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        return ""
    return f'<a href="{_e(url)}">{_e(label)}</a>'


def _artifact_side(label: str, pair: dict[str, Any], side: dict[str, Any] | None) -> str:
    if not side:
        return f'<div class="side missing"><h4>{label}</h4><p>此运行没有该产物</p></div>'
    content = f'<div class="side"><h4>{label}</h4>'
    if side.get("kind") == "image" and side.get("data_url"):
        content += (
            f'<img src="{_e(side["data_url"])}" '
            f'alt="{_e(pair.get("path", "图片产物"))}">'
        )
    elif side.get("kind") == "text":
        content += f'<pre>{_e(side.get("text", ""))}</pre>'
    else:
        content += "<p>二进制文件</p>"
    link = _link(side.get("download_url"), "打开或下载产物")
    return content + link + "</div>"


def _artifact(pair: dict[str, Any]) -> str:
    sides = [
        _artifact_side(label, pair, pair.get(key))
        for key, label in (("left", "运行一"), ("right", "运行二"))
    ]
    return (
        '<section class="panel"><h3>' + _e(pair.get("path", "产物"))
        + f' <span class="tag">{_e(_localized_status(pair.get("status")))}</span></h3>'
        f'<div class="grid">{"".join(sides)}</div>'
        "<details><summary>文本差异</summary><pre>"
        f'{_e(pair.get("diff") or "没有文本差异")}</pre></details>'
        "</section>"
    )


def render_html(comparison: dict[str, Any]) -> str:
    """Render comparison details and supported image data as a standalone document."""
    left, right = comparison["left"], comparison["right"]
    preferred = comparison.get("preferred_run_id")
    artifacts = comparison.get("artifacts", [])
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>工作流运行比较 · {_e(left['run_id'])} 与 {_e(right['run_id'])}</title>
<style>
:root {{ color-scheme: light; font: 15px/1.5 system-ui,sans-serif;
  color:#18283b; background:#f4f6f9 }}
body {{ max-width:1200px; margin:0 auto; padding:2rem 1.2rem }}
h1,h2,h3,h4 {{ line-height:1.25 }}
.grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:1rem }}
.panel {{ background:white; border:1px solid #dce3ec; border-radius:.6rem;
  padding:1rem; margin:1rem 0 }}
.side {{ min-width:0; padding:.6rem; background:#f8f9fb; border-radius:.4rem }}
pre {{ overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere;
  font:13px/1.5 ui-monospace,monospace }}
img {{ display:block; max-width:100%; max-height:600px; margin:auto }}
table {{ border-collapse:collapse }}
th,td {{ text-align:left; padding:.4rem .6rem; border-bottom:1px solid #e3e8ed }}
.tag {{ color:#315fe8; background:#eef3ff; padding:.2rem .5rem;
  border-radius:1rem; font-size:.8rem }}
.notes {{ white-space:pre-wrap }}
@media(max-width:700px) {{ .grid {{ grid-template-columns:1fr }} }}
</style></head><body>
<h1>工作流运行比较</h1><p>{_e(left['run_id'])} · {_e(right['run_id'])}</p>
<section class="panel"><h2>优先选择与备注</h2>
<p>优先采用的运行：{_e(preferred or "未选择")}</p>
<p class="notes">{_e(comparison.get('notes') or "没有备注")}</p></section>
<h2>指令、输出与输入</h2><div class="grid">{_run(left)}{_run(right)}</div>
<h2>生成的产物</h2>
{''.join(_artifact(item) for item in artifacts) or '<p>没有记录产物。</p>'}
</body></html>"""
