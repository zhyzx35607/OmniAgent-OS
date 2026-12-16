import os
import subprocess
import sys
from pathlib import Path


def test_ci_head_recovery_smoke_runs_real_cli_and_cleans_workspace(tmp_path: Path) -> None:
    script = (
        Path(__file__).resolve().parents[1] / "scripts" / "smoke_current_head_ci_recovery.py"
    )
    environment = os.environ.copy()
    environment["TMPDIR"] = str(tmp_path)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"

    completed = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert any(
        line.startswith("真实任务回放通过：head_sha=")
        and "完整重放 3 步、单步边界重放 2 步" in line
        and "成果读取与源数据保护验证通过。" in line
        for line in completed.stdout.splitlines()
    )
    assert list(tmp_path.iterdir()) == []
