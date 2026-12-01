"""JSONL readers for distributed trace segment envelopes."""

from __future__ import annotations

import json
from pathlib import Path

from .model import TraceSegment


def load_segments(paths: list[str | Path]) -> tuple[list[TraceSegment], list[dict[str, object]]]:
    segments: list[TraceSegment] = []
    diagnostics: list[dict[str, object]] = []
    for path in sorted((Path(item) for item in paths), key=lambda item: str(item)):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            diagnostics.append({"code": "INPUT_READ_ERROR", "path": str(path),
                                "detail": str(error)})
            continue
        for line_number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                segments.append(TraceSegment.from_dict(json.loads(line)))
            except (json.JSONDecodeError, TypeError, ValueError) as error:
                diagnostics.append({"code": "INVALID_SEGMENT", "path": str(path),
                                    "line": line_number, "detail": str(error)})
    return segments, diagnostics
