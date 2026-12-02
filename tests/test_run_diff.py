import json
import subprocess
import sys
from pathlib import Path

from omniagent.run_diff import compare_records

DATA = Path(__file__).parent / "data" / "run_diff"


def load(name):
    return json.loads((DATA / name).read_text())


def test_alignment_attributes_result_change_and_reorder():
    baseline = load("baseline.json")
    reordered = load("reordered.json")
    changed = load("changed.json")
    reordered_report = compare_records(baseline, reordered)
    assert reordered_report.score == 0
    assert any(d.classification == "reordered" for d in reordered_report.differences)
    report = compare_records(baseline, changed)
    assert report.earliest_divergence == 1
    assert report.score > 0
    assert any(
        d.classification == "substitution" and d.candidate_index == 1
        for d in report.differences
    )


def test_cli_is_stable_and_threshold_gates():
    command = [
        sys.executable,
        "-m",
        "omniagent.run_diff.cli",
        str(DATA / "baseline.json"),
        str(DATA / "changed.json"),
        "--threshold",
        "0",
    ]
    first = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    second = subprocess.run(
        command,
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    assert first.returncode == second.returncode == 1
    assert first.stdout == second.stdout
    passing = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.run_diff.cli",
            str(DATA / "baseline.json"),
            str(DATA / "reordered.json"),
            "--threshold",
            "0",
        ],
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": "src"},
    )
    assert passing.returncode == 0
