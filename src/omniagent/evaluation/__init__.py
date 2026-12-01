"""Budgeted agent evaluation with deterministic scheduling and comparisons."""

from .harness import compare as compare_trace_reports
from .harness import evaluate as evaluate_trace
from .harness import evaluate_jsonl, validate_scenario
from .scheduler import (
    EvaluationCase,
    EvaluationOutcome,
    EvaluationRun,
    ResourceBudget,
    compare_paired,
    load_cases,
    read_jsonl,
    run_cases,
    write_jsonl,
)

__all__ = [
    "EvaluationCase",
    "EvaluationOutcome",
    "EvaluationRun",
    "ResourceBudget",
    "compare_paired",
    "load_cases",
    "read_jsonl",
    "run_cases",
    "write_jsonl",
    "compare_trace_reports",
    "evaluate_trace",
    "evaluate_jsonl",
    "validate_scenario",
]
