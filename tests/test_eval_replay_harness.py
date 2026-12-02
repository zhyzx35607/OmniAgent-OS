import json
from pathlib import Path

import pytest

from omniagent.eval_replay import FixtureError, load_scenario
from omniagent.eval_replay.cli import run_corpus
from omniagent.eval_replay.core import FixtureAdapter


def test_checked_in_replay_is_stable_and_fixture_edits_are_source_located(tmp_path):
    fixture = Path(__file__).parents[1] / "examples/eval-replay/basic.json"
    first = run_corpus([fixture])
    second = run_corpus([fixture])
    assert json.dumps(first, sort_keys=True, separators=(",", ":")) == json.dumps(
        second, sort_keys=True, separators=(",", ":"))
    assert first["summary"]["pass"] == 1

    changed = json.loads(fixture.read_text())
    changed["calls"][0]["response"]["output"] = "Rainy."
    edited = tmp_path / "edited.json"
    edited.write_text(json.dumps(changed))
    report = run_corpus([edited])
    assert report["results"][0]["status"] == "mismatch"
    assert report["results"][0]["mismatches"][0]["source"] == str(edited)
    assert report["results"][0]["mismatches"][0]["path"] == "expected.output"


def test_fixture_adapters_reject_unmatched_calls_and_cli_reports_invalid(tmp_path):
    scenario = load_scenario(Path(__file__).parents[1] / "examples/eval-replay/basic.json")
    adapter = FixtureAdapter("model", scenario["calls"])
    with pytest.raises(FixtureError, match="unmatched model call"):
        adapter.invoke({"prompt": "different"})
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{}")
    report = run_corpus([invalid])
    assert report["results"][0]["status"] == "invalid_fixture"
