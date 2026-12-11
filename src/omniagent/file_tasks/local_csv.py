"""Deterministic local CSV merge used by file task runs."""

from __future__ import annotations

import binascii
import csv
import html
import io
import struct
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .attachments import FileAttachment


@dataclass(frozen=True)
class GeneratedFile:
    path: str
    media_type: str
    content: bytes


def combine_csv_files(attachments: Iterable[FileAttachment]) -> list[GeneratedFile]:
    files = list(attachments)
    if len(files) < 2 or any(not item.path.lower().endswith(".csv") for item in files):
        raise ValueError("local CSV merge needs at least two attached CSV files")

    headers: list[str] = []
    parsed_files: list[tuple[FileAttachment, list[dict[str, str]]]] = []
    for attachment in files:
        try:
            text = attachment.content.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ValueError(f"{attachment.path} must be UTF-8 CSV") from error
        reader = csv.DictReader(io.StringIO(text, newline=""))
        if not reader.fieldnames or any(not name for name in reader.fieldnames):
            raise ValueError(f"{attachment.path} must have a CSV header row")
        rows = list(reader)
        if any(None in row for row in rows):
            raise ValueError(f"{attachment.path} contains rows wider than its header")
        for name in reader.fieldnames:
            if name not in headers:
                headers.append(name)
        parsed_files.append((attachment, rows))

    source_column = "source_file"
    while source_column in headers:
        source_column = f"_{source_column}"
    combined_headers = [*headers, source_column]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=combined_headers, lineterminator="\n")
    writer.writeheader()
    total_rows = 0
    summary_lines = ["# CSV 合并摘要", "", f"合并文件数：{len(files)}", ""]
    numeric_totals = {name: Decimal(0) for name in headers}
    numeric_columns = {name: True for name in headers}
    numeric_values = {name: False for name in headers}
    for attachment, rows in parsed_files:
        total_rows += len(rows)
        summary_lines.append(f"- `{attachment.path}`：{len(rows)} 行")
        for row in rows:
            writer.writerow({**row, source_column: attachment.path})
            for name in headers:
                value = (row.get(name) or "").strip()
                if not value:
                    continue
                try:
                    number = Decimal(value)
                except InvalidOperation:
                    numeric_columns[name] = False
                    continue
                if not number.is_finite():
                    numeric_columns[name] = False
                    continue
                numeric_totals[name] += number
                numeric_values[name] = True
    totals = [
        (name, _format_total(numeric_totals[name]))
        for name in headers
        if numeric_columns[name] and numeric_values[name]
    ]
    summary_lines.extend(
        ["", f"合并总行数：{total_rows}", "", "列：" + "、".join(combined_headers), ""]
    )
    summary_lines.append("数值列合计：")
    if totals:
        summary_lines.extend(f"- `{name}`：{value}" for name, value in totals)
    else:
        summary_lines.append("- 无")
    summary_lines.append("")
    generated = [
        GeneratedFile("summary.md", "text/markdown", "\n".join(summary_lines).encode("utf-8")),
        GeneratedFile("combined.csv", "text/csv", output.getvalue().encode("utf-8")),
    ]
    if totals:
        generated.append(GeneratedFile("chart.svg", "image/svg+xml", _totals_chart(totals)))
        generated.append(GeneratedFile("chart.png", "image/png", _totals_chart_png(totals)))
    return generated


def _totals_chart(totals: list[tuple[str, str]]) -> bytes:
    parsed_totals = [(name, Decimal(value)) for name, value in totals]
    scale = max(abs(value) for _, value in parsed_totals)
    scale = scale or Decimal(1)
    width = 680
    row_height = 42
    height = 72 + row_height * len(parsed_totals)
    bars = []
    for index, (name, value) in enumerate(parsed_totals):
        y = 54 + index * row_height
        bar_width = max(2, int(float(abs(value / scale)) * 360))
        bars.append(
            f'<text x="16" y="{y + 18}" class="label">{html.escape(name)}</text>'
            f'<rect x="210" y="{y}" width="{bar_width}" height="26" rx="4" '
            'fill="#3976d2" />'
            f'<text x="{220 + bar_width}" y="{y + 18}" class="value">'
            f'{html.escape(_format_total(value))}</text>'
        )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" '
        f'aria-labelledby="title description" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        '<title id="title">CSV 数值汇总</title>'
        '<desc id="description">合并表格中各数值列的总和</desc>'
        '<rect width="100%" height="100%" rx="12" fill="#f7f9fc" />'
        '<text x="16" y="30" class="heading">数值列汇总</text>'
        '<style>text{font-family:system-ui,sans-serif;fill:#20324a}'
        '.heading{font-size:16px;font-weight:700}.label,.value{font-size:13px}'
        '.value{font-variant-numeric:tabular-nums}</style>'
        + "".join(bars)
        + "</svg>"
    )
    return svg.encode("utf-8")


def _totals_chart_png(totals: list[tuple[str, str]]) -> bytes:
    parsed_totals = [(name, Decimal(value)) for name, value in totals]
    scale = max(abs(value) for _, value in parsed_totals) or Decimal(1)
    width = 680
    row_height = 36
    height = 32 + row_height * len(parsed_totals)
    background = bytes((247, 249, 252))
    pixels = bytearray(background * (width * height))
    bar_color = bytes((57, 118, 210))
    for index, (_, value) in enumerate(parsed_totals):
        bar_width = max(2, int(float(abs(value / scale)) * 560))
        top = 16 + index * row_height
        row = bar_color * bar_width
        for y in range(top, top + 20):
            start = (y * width + 16) * 3
            pixels[start : start + len(row)] = row

    scanlines = b"".join(
        b"\x00" + pixels[row * width * 3 : (row + 1) * width * 3]
        for row in range(height)
    )
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        _png_chunk(name, payload)
        for name, payload in (
            (b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
            (b"IDAT", zlib.compress(scanlines)),
            (b"IEND", b""),
        )
    )


def _png_chunk(name: bytes, payload: bytes) -> bytes:
    chunk_data = name + payload
    return (
        struct.pack(">I", len(payload))
        + chunk_data
        + struct.pack(">I", binascii.crc32(chunk_data) & 0xFFFFFFFF)
    )


def _format_total(value: Decimal) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return "0" if rendered in {"-0", "-0.0"} else rendered
