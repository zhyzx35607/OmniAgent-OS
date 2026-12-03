"""Self-contained HTML rendering for two run reviews."""

from __future__ import annotations

import difflib
import html

from .compare import Artifact, RunReview


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _event_link(event_id: str | None) -> str:
    if event_id is None:
        return "<span class=\"unavailable\">Unavailable</span>"
    return f'<a href="#{_e(event_id)}">{_e(event_id[:16])}</a>'


def _answer_panel(run: RunReview) -> str:
    answer = "Unavailable" if run.answer is None else _e(run.answer)
    return (
        '<section class="answer panel">'
        f"<h3>{_e(run.run_id)}</h3>"
        f'<p class="source">Answer event: {_event_link(run.answer_event_id)}</p>'
        f'<pre>{answer}</pre></section>'
    )


def _format_measurement(name: str, value: int | float | None) -> str:
    if value is None:
        return "Unavailable"
    if name == "cost_usd":
        return f"${value:.6g}"
    return f"{value:g}"


def _format_elapsed(value: int | None) -> str:
    return "Unavailable" if value is None else f"{value / 1_000_000_000:.6g} s"


def _metrics_row(label: str, a: str, b: str, delta: str) -> str:
    return f"<tr><th>{_e(label)}</th><td>{_e(a)}</td><td>{_e(b)}</td><td>{_e(delta)}</td></tr>"


def _metrics(a: RunReview, b: RunReview) -> str:
    rows = [_metrics_row("Elapsed", _format_elapsed(a.elapsed_ns), _format_elapsed(b.elapsed_ns),
                         f"{(b.elapsed_ns - a.elapsed_ns) / 1_000_000_000:+.6g} s")]
    for name, label in (
        ("input_tokens", "Input tokens"),
        ("output_tokens", "Output tokens"),
        ("total_tokens", "Total tokens"),
        ("cost_usd", "Recorded cost"),
    ):
        value_a, value_b = a.measurements.get(name), b.measurements.get(name)
        delta = "Unavailable" if value_a is None or value_b is None else _format_measurement(
            name, value_b - value_a
        )
        if name == "cost_usd" and delta != "Unavailable" and value_b >= value_a:
            delta = "+" + delta
        elif name == "cost_usd" and delta != "Unavailable":
            delta = "-$" + f"{abs(value_b - value_a):.6g}"
        elif name != "cost_usd" and delta != "Unavailable" and value_b > value_a:
            delta = "+" + delta
        rows.append(
            _metrics_row(
                label,
                _format_measurement(name, value_a),
                _format_measurement(name, value_b),
                delta,
            )
        )
    return (
        "<table><thead><tr><th>Measurement</th><th>Run A</th><th>Run B</th>"
        f"<th>Change</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _trace_events(run: RunReview) -> str:
    rows = []
    for event in run.events:
        rows.append(
            "<tr>"
            f'<td id="{_e(event.event_id)}">{_e(event.sequence)}</td>'
            f"<td>{_e(event.event_type)}</td>"
            f"<td>{_e(event.step_id or '—')}</td>"
            f"<td>{_e(event.span_id or '—')}</td>"
            f"<td>{_e(event.tool_name or '—')}</td>"
            f"<td>{_e(event.terminal_state or '—')}</td>"
            f"<td>{_e(event.monotonic_ns)} ns</td>"
            f"<td>{_e(', '.join(event.causal_links) or '—')}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>Sequence</th><th>Event</th><th>Step</th><th>Span</th>"
        "<th>Tool</th><th>State</th><th>Monotonic time</th><th>Causal links</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )


def _artifact_by_name(run: RunReview) -> dict[str, Artifact]:
    return {artifact.name: artifact for artifact in run.artifacts}


def _artifact_diff_lines(text_a: str, text_b: str) -> str:
    lines_a, lines_b = text_a.splitlines(), text_b.splitlines()
    matcher = difflib.SequenceMatcher(a=lines_a, b=lines_b, autojunk=False)
    rows: list[str] = []
    for tag, a_start, a_end, b_start, b_end in matcher.get_opcodes():
        if tag == "equal":
            rows.extend(
                f'<tr><td>{_e(left)}</td><td>{_e(right)}</td></tr>'
                for left, right in zip(lines_a[a_start:a_end], lines_b[b_start:b_end], strict=True)
            )
        elif tag == "replace":
            old_lines, new_lines = lines_a[a_start:a_end], lines_b[b_start:b_end]
            for index in range(max(len(old_lines), len(new_lines))):
                old = old_lines[index] if index < len(old_lines) else ""
                new = new_lines[index] if index < len(new_lines) else ""
                rows.append(
                    f'<tr class="changed"><td>{_e(old)}</td><td>{_e(new)}</td></tr>'
                )
        elif tag == "delete":
            rows.extend(
                f'<tr class="removed"><td>{_e(line)}</td><td></td></tr>'
                for line in lines_a[a_start:a_end]
            )
        elif tag == "insert":
            rows.extend(
                f'<tr class="added"><td></td><td>{_e(line)}</td></tr>'
                for line in lines_b[b_start:b_end]
            )
    if not rows:
        rows.append('<tr><td colspan="2" class="empty">No text changes</td></tr>')
    return f'<table class="diff"><tbody>{"".join(rows)}</tbody></table>'


def _artifact_section(name: str, artifact_a: Artifact | None, artifact_b: Artifact | None) -> str:
    title = _e(name)
    link_a = _event_link(artifact_a.event_id if artifact_a else None)
    link_b = _event_link(artifact_b.event_id if artifact_b else None)
    text_a = artifact_a.text if artifact_a else ""
    text_b = artifact_b.text if artifact_b else ""
    if artifact_a is None:
        status = "Added"
    elif artifact_b is None:
        status = "Removed"
    else:
        status = "Unchanged" if artifact_a.text == artifact_b.text else "Changed"
    return (
        '<section class="artifact panel">'
        f"<h3>{title} <span class=\"tag\">{status}</span></h3>"
        f'<p class="source">Run A event: {link_a} · Run B event: {link_b}</p>'
        '<table class="diff"><thead><tr><th>Run A</th><th>Run B</th></tr></thead></table>'
        f"{_artifact_diff_lines(text_a, text_b)}"
        "</section>"
    )


def _artifacts(a: RunReview, b: RunReview) -> str:
    artifacts_a, artifacts_b = _artifact_by_name(a), _artifact_by_name(b)
    names = sorted(artifacts_a.keys() | artifacts_b.keys())
    if not names:
        return '<p class="unavailable">No text artifacts recorded in either run.</p>'
    return "".join(_artifact_section(name, artifacts_a.get(name), artifacts_b.get(name))
                   for name in names)


def _run_panel(run: RunReview) -> str:
    return (
        "<details><summary>Trace events for "
        f"{_e(run.run_id)} ({len(run.events)})</summary>"
        f"{_trace_events(run)}</details>"
    )


def render_html(run_a: RunReview, run_b: RunReview) -> str:
    """Render a standalone report with all answer, artifact, and trace data embedded."""
    title = f"Run review: {run_a.run_id} vs {run_b.run_id}"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title>
<style>
:root {{ color-scheme: light; font: 16px/1.5 system-ui, sans-serif;
  color: #17212b; background: #f4f6f8; }}
body {{ margin: 0 auto; max-width: 1180px; padding: 2rem 1.25rem 4rem; }}
h1, h2, h3 {{ line-height: 1.2; }} h1 {{ margin-bottom: .25rem; }}
.lede, .source, .unavailable {{ color: #556575; }}
.grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 1rem; }}
.panel {{ background: white; border: 1px solid #d5dde5; border-radius: .6rem;
  padding: 1rem; min-width: 0; }}
pre, .diff td {{ white-space: pre-wrap; overflow-wrap: anywhere;
  font: 14px/1.5 ui-monospace, monospace; }}
pre {{ margin: 0; }} .diff {{ width: 100%; border-collapse: collapse; table-layout: fixed; }}
th, td {{ text-align: left; vertical-align: top; padding: .45rem .6rem;
  border-bottom: 1px solid #e3e8ed; }}
th {{ background: #eef2f5; }} .changed td {{ background: #fff4cc; }}
.removed td:first-child {{ background: #ffe4e1; }} .added td:last-child {{ background: #ddf5df; }}
.tag {{ font-size: .75rem; border-radius: 1rem; padding: .2rem .55rem;
  background: #eef2f5; color: #42566b; }}
details {{ margin: .75rem 0; background: white; border: 1px solid #d5dde5;
  border-radius: .5rem; padding: .75rem; overflow-x: auto; }}
summary {{ cursor: pointer; font-weight: 650; }}
details table {{ margin-top: .75rem; min-width: 800px; }}
a {{ color: #1558a6; }} td[id] {{ scroll-margin-top: 1rem; }}
@media (max-width: 700px) {{ .grid {{ grid-template-columns: 1fr; }}
  body {{ padding: 1rem .75rem 3rem; }} }}
</style>
</head>
<body>
<h1>{_e(title)}</h1>
<p class="lede">A portable comparison of completed traces, final answers,
text artifacts, and recorded measurements.</p>
<h2>Final answers</h2>
<div class="grid">{_answer_panel(run_a)}{_answer_panel(run_b)}</div>
<h2>Measurements</h2>
{_metrics(run_a, run_b)}
<h2>Text artifact changes</h2>
{_artifacts(run_a, run_b)}
<h2>Contributing trace events</h2>
{_run_panel(run_a)}
{_run_panel(run_b)}
</body>
</html>
"""
