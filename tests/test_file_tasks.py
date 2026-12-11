from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path


def test_cli_combines_attached_csv_files_and_writes_downloadable_outputs(tmp_path):
    root = Path(__file__).resolve().parents[1]
    north = tmp_path / "north.csv"
    south = tmp_path / "south.csv"
    instruction = tmp_path / "instruction.md"
    output = tmp_path / "output"
    north.write_text("region,revenue\nNorth,12\nNorth,8\n", encoding="utf-8")
    south.write_text("region,revenue\nSouth,11\nSouth,8\n", encoding="utf-8")
    instruction.write_text("Combine the attached sales files.", encoding="utf-8")
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (str(root / "src"), environment.get("PYTHONPATH", "")) if item
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniagent.cli",
            "file-tasks",
            "run",
            "--execution",
            "local",
            "--file",
            str(north),
            "--file",
            str(south),
            "--instruction-file",
            str(instruction),
            "--out",
            str(output),
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["status"] == "completed"
    assert report["execution"] == "local"
    assert {item["path"] for item in report["artifacts"]} == {
        "summary.md", "combined.csv", "chart.svg", "chart.png"
    }
    assert "39" in (output / "summary.md").read_text(encoding="utf-8")
    assert "<svg" in (output / "chart.svg").read_text(encoding="utf-8")
    assert (output / "chart.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    with zipfile.ZipFile(output / "results.zip") as bundle:
        assert set(bundle.namelist()) == {"summary.md", "combined.csv", "chart.svg", "chart.png"}
