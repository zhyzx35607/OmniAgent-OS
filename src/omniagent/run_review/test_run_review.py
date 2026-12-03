"""Focused functional checks for portable run-review reports."""

import json
import os
import subprocess
import sys
from pathlib import Path

from omniagent.run_review import compare_runs, load_run, render_html
from omniagent.run_review.cli import main
from omniagent.trace_graph import TraceEvent, dump_jsonl


def _bundle(
    root: Path,
    run_id: str,
    answer: str,
    artifact_text: str,
    *,
    artifact_name: str = "summary.txt",
    measurements: dict[str, int | float] | None = None,
) -> tuple[Path, tuple[TraceEvent, ...]]:
    root.mkdir(parents=True)
    events = (
        TraceEvent.create(
            run_id=run_id,
            sequence=0,
            event_type="run_started",
            wall_time_ns=10,
            monotonic_ns=0,
        ),
        TraceEvent.create(
            run_id=run_id,
            sequence=1,
            event_type="step_started",
            wall_time_ns=11,
            monotonic_ns=1,
            step_id="answer",
        ),
        TraceEvent.create(
            run_id=run_id,
            sequence=2,
            event_type="step_finished",
            wall_time_ns=25,
            monotonic_ns=15,
            step_id="answer",
            terminal_state="succeeded",
        ),
        TraceEvent.create(
            run_id=run_id,
            sequence=3,
            event_type="run_finished",
            wall_time_ns=30,
            monotonic_ns=20,
            terminal_state="succeeded",
        ),
    )
    (root / "trace.jsonl").write_text(dump_jsonl(events), encoding="utf-8")
    artifacts = root / "artifacts"
    artifacts.mkdir()
    (artifacts / "summary.txt").write_text(artifact_text, encoding="utf-8")
    manifest = {
        "run_id": run_id,
        "final_answer": {"text": answer, "event_id": events[2].event_id},
        "artifacts": [
            {
                "name": artifact_name,
                "path": "artifacts/summary.txt",
                "event_id": events[2].event_id,
            }
        ],
        "measurements": measurements or {},
    }
    (root / "run.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root, events


def test_report_shows_answer_artifact_and_metric_differences(tmp_path: Path) -> None:
    path_a, events_a = _bundle(
        tmp_path / "run-a",
        "run-a",
        "answer from A",
        "first line\nold line\n",
        measurements={"input_tokens": 12, "cost_usd": 0.002},
    )
    path_b, events_b = _bundle(
        tmp_path / "run-b",
        "run-b",
        "answer from B",
        "first line\nnew line\n",
        measurements={"input_tokens": 15},
    )

    run_a, run_b = load_run(path_a), load_run(path_b)
    report = render_html(run_a, run_b)
    facts = compare_runs(run_a, run_b)

    assert facts["answer_changed"] is True
    assert facts["changed_artifacts"] == ["summary.txt"]
    assert facts["elapsed_delta_ns"] == 0
    assert facts["measurement_deltas"] == {"input_tokens": 3}
    assert "answer from A" in report and "answer from B" in report
    assert "old line" in report and "new line" in report
    assert f'href="#{events_a[2].event_id}"' in report
    assert f'id="{events_a[2].event_id}"' in report
    assert f'href="#{events_b[2].event_id}"' in report
    assert "Unavailable" in report
    assert run_a.elapsed_ns == run_b.elapsed_ns == 20


def test_report_escapes_answers_artifacts_and_artifact_names(tmp_path: Path) -> None:
    script = "<script>alert('review')</script>"
    image = '<img src=x onerror="alert(1)">'
    path_a, _ = _bundle(
        tmp_path / "run-a",
        "<script>run-a</script>",
        script,
        image,
        artifact_name="<img onerror=alert(1)>.txt",
    )
    path_b, _ = _bundle(tmp_path / "run-b", "run-b", "safe", "safe")

    report = render_html(load_run(path_a), load_run(path_b))

    assert script not in report
    assert image not in report
    assert "<img onerror=alert(1)>.txt" not in report
    assert "&lt;script&gt;alert(&#x27;review&#x27;)&lt;/script&gt;" in report
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in report
    assert "&lt;img onerror=alert(1)&gt;.txt" in report


def test_cli_writes_summary_and_opens_report(tmp_path: Path, monkeypatch, capsys) -> None:
    path_a, _ = _bundle(tmp_path / "run-a", "run-a", "first", "before")
    path_b, _ = _bundle(tmp_path / "run-b", "run-b", "second", "after")
    destination = tmp_path / "reports" / "review.html"
    opened: list[str] = []
    monkeypatch.setattr("omniagent.run_review.cli.webbrowser.open", opened.append)

    result = main(["compare", str(path_a), str(path_b), "--html", str(destination), "--open"])

    assert result == 0
    assert destination.is_file()
    assert "Answers: changed" in capsys.readouterr().out
    assert opened == [destination.resolve().as_uri()]


def test_module_cli_returns_error_status_for_invalid_run(tmp_path: Path) -> None:
    repository = Path(__file__).resolve().parents[3]
    source = repository / "src"
    environment = os.environ | {"PYTHONPATH": str(source)}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.run_review",
            "compare",
            str(tmp_path / "missing-a"),
            str(tmp_path / "missing-b"),
            "--html",
            str(tmp_path / "review.html"),
        ],
        cwd=repository,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "run review:" in result.stderr
