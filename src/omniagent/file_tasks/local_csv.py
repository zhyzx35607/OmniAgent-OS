"""Deterministic local CSV merge used by file task runs."""

from __future__ import annotations

import csv
import io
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
    summary_lines = ["# Combined CSV summary", "", f"Files combined: {len(files)}", ""]
    numeric_totals = {name: Decimal(0) for name in headers}
    numeric_columns = {name: True for name in headers}
    numeric_values = {name: False for name in headers}
    for attachment, rows in parsed_files:
        total_rows += len(rows)
        summary_lines.append(f"- `{attachment.path}`: {len(rows)} rows")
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
        ["", f"Combined rows: {total_rows}", "", "Columns: " + ", ".join(combined_headers), ""]
    )
    summary_lines.append("Numeric totals:")
    if totals:
        summary_lines.extend(f"- `{name}`: {value}" for name, value in totals)
    else:
        summary_lines.append("- None")
    summary_lines.append("")
    return [
        GeneratedFile("summary.md", "text/markdown", "\n".join(summary_lines).encode("utf-8")),
        GeneratedFile("combined.csv", "text/csv", output.getvalue().encode("utf-8")),
    ]


def _format_total(value: Decimal) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return "0" if rendered in {"-0", "-0.0"} else rendered
