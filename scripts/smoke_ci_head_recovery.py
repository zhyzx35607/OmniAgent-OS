#!/usr/bin/env python3
"""Exercise the offline CLI end to end from an isolated temporary workspace."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser()
    temporary_root.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(
        prefix="omniagent-ci-head-recovery-", dir=temporary_root
    ) as tmp:
        workspace = Path(tmp)
        cwd = workspace / "cwd"
        fixtures = workspace / "fixtures"
        cwd.mkdir()
        fixtures.mkdir()

        prompt_path = fixtures / "request.txt"
        prompt = "CI head recovery offline smoke"
        prompt_path.write_text(prompt, encoding="utf-8")
        artifacts = cwd / "artifacts"
        command = [
            sys.executable,
            "-m",
            "omniagent.cli",
            "run",
            prompt_path.read_text(encoding="utf-8"),
            "--offline",
            "--trace",
            str(cwd / "trace.sqlite"),
            "--scheduler",
            str(cwd / "scheduler.jsonl"),
            "--artifacts",
            str(artifacts),
        ]
        environment = os.environ.copy()
        environment["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(ROOT / "src"), environment.get("PYTHONPATH", "")) if part
        )
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )

        result = json.loads(completed.stdout)
        assert result["status"] == "completed", result
        assert result["provider"] == "mock", result
        assert result["request"] == prompt, result
        expected_output = json.dumps({"seed": 0, "response": prompt}, sort_keys=True)
        assert result["output"] == expected_output, result

        references = result["artifacts"]
        assert len(references) == 1, references
        reference = references[0]
        digest = reference["digest"]
        assert digest.startswith("sha256:") and len(digest) == 71, reference
        assert reference["producer_run"] == result["run_id"], reference
        assert reference["run_scope"] == result["run_id"], reference
        assert reference["media_type"] == "text/plain; charset=utf-8", reference

        digest_hex = digest.removeprefix("sha256:")
        artifact_path = artifacts / "objects" / digest_hex[:2] / digest_hex[2:]
        artifact = artifact_path.read_bytes()
        assert len(artifact) == reference["size"], reference
        assert f"sha256:{hashlib.sha256(artifact).hexdigest()}" == digest, reference
        assert artifact.decode("utf-8") == result["output"], reference

    print("offline CLI smoke passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
