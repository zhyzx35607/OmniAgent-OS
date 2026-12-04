"""Portable HTML summaries for saved-run comparisons."""

from __future__ import annotations

import html
from typing import Any


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _run(run: dict[str, Any]) -> str:
    inputs = "".join(
        f'<section><h4>{_e(item.get("path", "Input"))}</h4>'
        f'<pre>{_e(item.get("text", "File content unavailable"))}</pre></section>'
        for item in run.get("inputs", [])
    )
    metrics = run.get("metrics") or {}
    metric_rows = "".join(
        f"<tr><th>{_e(name.replace('_', ' ').title())}</th><td>{_e(value)}</td></tr>"
        for name, value in sorted(metrics.items())
    ) or '<tr><td colspan="2">No execution metrics recorded</td></tr>'
    return (
        '<article class="panel"><h3>' + _e(run.get("run_id", "Run")) + "</h3>"
        f'<p class="status">{_e(run.get("status", ""))}</p>'
        f'<h4>Instruction</h4><pre>{_e(run.get("instruction", "Unavailable"))}</pre>'
        f'<h4>Outcome</h4><pre>{_e(run.get("summary", "Unavailable"))}</pre>'
        f"{inputs}<table><tbody>{metric_rows}</tbody></table></article>"
    )


def _artifact(pair: dict[str, Any]) -> str:
    sides = []
    for label in ("left", "right"):
        side = pair.get(label)
        if not side:
            sides.append(
                '<div class="side missing"><h4>'
                + label.title()
                + "</h4><p>File not present</p></div>"
            )
        elif side.get("kind") == "image" and side.get("data_url"):
            sides.append(
                '<div class="side"><h4>' + label.title() + "</h4>"
                f'<img src="{_e(side["data_url"])}" '
                f'alt="{_e(pair.get("path", "Image artifact"))}"></div>'
            )
        elif side.get("kind") == "text":
            sides.append(
                '<div class="side"><h4>' + label.title() + "</h4>"
                f'<pre>{_e(side.get("text", ""))}</pre></div>'
            )
        else:
            sides.append('<div class="side"><h4>' + label.title() + "</h4><p>Binary file</p></div>")
    return (
        '<section class="panel"><h3>' + _e(pair.get("path", "Artifact"))
        + f' <span class="tag">{_e(pair.get("status", ""))}</span></h3>'
        f'<div class="grid">{"".join(sides)}</div>'
        "<details><summary>Text diff</summary><pre>"
        f'{_e(pair.get("diff") or "No text diff available")}</pre></details>'
        "</section>"
    )


def render_html(comparison: dict[str, Any]) -> str:
    """Render comparison details and supported image data as a standalone document."""
    left, right = comparison["left"], comparison["right"]
    preferred = comparison.get("preferred_run_id")
    artifacts = comparison.get("artifacts", [])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Run comparison · {_e(left['run_id'])} and {_e(right['run_id'])}</title>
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
<h1>Run comparison</h1><p>{_e(left['run_id'])} · {_e(right['run_id'])}</p>
<section class="panel"><h2>Preference and notes</h2>
<p>Preferred run: {_e(preferred or "Not selected")}</p>
<p class="notes">{_e(comparison.get('notes') or "No notes")}</p></section>
<h2>Instructions, outcomes, and inputs</h2><div class="grid">{_run(left)}{_run(right)}</div>
<h2>Produced files</h2>
{''.join(_artifact(item) for item in artifacts) or '<p>No artifacts recorded.</p>'}
</body></html>"""
