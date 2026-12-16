import os
import subprocess
import sys
from pathlib import Path


def test_ci_head_recovery_smoke_runs_real_cli_and_cleans_workspace(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "smoke_ci_head_recovery.py"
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
    assert (
        "真实 CLI 冒烟通过：源运行与输入覆盖回放均完成，3 个步骤及成果内容验证通过，"
        "源文件未被覆盖。"
    ) in completed.stdout.splitlines()
    assert list(tmp_path.iterdir()) == []
