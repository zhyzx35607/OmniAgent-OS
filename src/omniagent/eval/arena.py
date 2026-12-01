"""Offline deterministic agent evaluation with baseline comparisons."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class EvalArena:
    """Run JSON scenarios against an agent callable and compute aggregate metrics."""

    def __init__(self, agent: Any) -> None:
        self.agent = agent

    def run(self, suite: dict[str, Any], *, pass_k: int = 1) -> dict[str, Any]:
        if pass_k < 1:
            raise ValueError("pass_k must be positive")
        scenarios = suite.get("scenarios")
        if not isinstance(scenarios, list) or not scenarios:
            raise ValueError("suite must contain a non-empty scenarios list")
        results = []
        for scenario in scenarios:
            started = time.perf_counter()
            attempts = []
            for _ in range(pass_k):
                response = self.agent(scenario)
                attempts.append(
                    response if isinstance(response, dict) else {"output": str(response)}
                )
            elapsed_ms = (time.perf_counter() - started) * 1000
            expected = scenario.get("expected", {})
            passed = any(_matches(attempt.get("output", ""), expected) for attempt in attempts)
            expected_tools = scenario.get("expected_tools", [])
            chosen = next(
                (attempt for attempt in attempts if _matches(attempt.get("output", ""), expected)),
                attempts[0],
            )
            tool_accuracy = _tool_accuracy(expected_tools, chosen.get("tool_calls", []))
            results.append(
                {
                    "id": str(scenario.get("id", len(results))),
                    "passed": passed,
                    "attempts": len(attempts),
                    "tool_call_accuracy": tool_accuracy,
                    "input_tokens": int(chosen.get("input_tokens", 0)),
                    "output_tokens": int(chosen.get("output_tokens", 0)),
                    "latency_ms": round(elapsed_ms, 3),
                    "output": str(chosen.get("output", "")),
                }
            )
        n = len(results)
        return {
            "suite": suite.get("name", "unnamed"),
            "pass_k": pass_k,
            "pass_at_k": sum(item["passed"] for item in results) / n,
            "tool_call_accuracy": sum(item["tool_call_accuracy"] for item in results) / n,
            "input_tokens": sum(item["input_tokens"] for item in results),
            "output_tokens": sum(item["output_tokens"] for item in results),
            "latency_ms": round(sum(item["latency_ms"] for item in results), 3),
            "scenarios": results,
        }


def _matches(output: str, expected: Any) -> bool:
    if isinstance(expected, str):
        return expected.casefold() in output.casefold()
    if isinstance(expected, list):
        return all(str(item).casefold() in output.casefold() for item in expected)
    if isinstance(expected, dict):
        return all(str(value).casefold() in output.casefold() for value in expected.values())
    return not expected


def _tool_accuracy(expected: list[str], actual: list[str]) -> float:
    if not expected and not actual:
        return 1.0
    if not expected:
        return 0.0
    remaining = list(actual)
    matched = 0
    for tool in expected:
        if tool in remaining:
            remaining.remove(tool)
            matched += 1
    return matched / max(len(expected), len(actual))


def load_suite(path: str | Path) -> dict[str, Any]:
    with Path(path).open(encoding="utf-8") as handle:
        suite = json.load(handle)
    if not isinstance(suite, dict):
        raise ValueError("suite root must be a JSON object")
    return suite


def compare_results(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    metrics = ("pass_at_k", "tool_call_accuracy", "input_tokens", "output_tokens", "latency_ms")
    diff = {key: round(current.get(key, 0) - baseline.get(key, 0), 3) for key in metrics}
    baseline_cases = {item["id"]: item for item in baseline.get("scenarios", [])}
    regressions = []
    for scenario in current.get("scenarios", []):
        previous = baseline_cases.get(scenario["id"])
        if previous and previous.get("passed") and not scenario.get("passed"):
            regressions.append(scenario["id"])
    return {"baseline_suite": baseline.get("suite"), "diff": diff, "regressions": regressions}


def render_markdown(result: dict[str, Any], comparison: dict[str, Any] | None = None) -> str:
    lines = [
        f"# Evaluation: {result['suite']}",
        "",
        f"- pass@k (k={result['pass_k']}): {result['pass_at_k']:.3f}",
        f"- Tool-call accuracy: {result['tool_call_accuracy']:.3f}",
        f"- Tokens: {result['input_tokens']} input, {result['output_tokens']} output",
        f"- Total latency: {result['latency_ms']:.3f} ms",
        "",
        "| Scenario | Passed | Tool accuracy | Latency (ms) |",
        "|---|---:|---:|---:|",
    ]
    lines.extend(
        f"| {item['id']} | {'yes' if item['passed'] else 'no'} | "
        f"{item['tool_call_accuracy']:.3f} | {item['latency_ms']:.3f} |"
        for item in result["scenarios"]
    )
    if comparison:
        lines.extend(["", "## Baseline diff", "", f"Baseline: {comparison['baseline_suite']}"])
        lines.extend(f"- {key}: {value:+.3f}" for key, value in comparison["diff"].items())
        lines.append(f"- Regressions: {', '.join(comparison['regressions']) or 'none'}")
    return "\n".join(lines) + "\n"
