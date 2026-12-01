"""Causality-preserving merge for independently emitted trace segments."""

from .io import load_segments
from .merge import MergeResult, merge_segments
from .model import ENVELOPE_VERSION, TraceSegment

__all__ = ["ENVELOPE_VERSION", "TraceSegment", "MergeResult", "merge_segments", "load_segments"]
