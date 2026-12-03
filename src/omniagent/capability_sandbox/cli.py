"""Command-line verification for the capability-scoped execution boundary."""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .filesystem import (
    CapabilityFilesystem,
    FilesystemDeniedError,
    UnsafePathError,
)
from .policy import Capability, CapabilityKind, Policy, PolicyRequest, PolicyRule
from .process import ProcessLimits, SubprocessRunner


def verify(seed: int) -> dict[str, Any]:
    """Exercise deterministic decisions, confinement, limits, and cleanup."""
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32 - 1:
        raise ValueError("seed must be an integer between 0 and 2^32-1")
    rng = random.Random(seed)
    executable = SubprocessRunner.resolve_executable(sys.executable)
    root_rules = (
        PolicyRule(
            "workspace-access",
            "allow",
            Capability(
                CapabilityKind.FILESYSTEM,
                "workspace/**",
                ("read", "write", "list", "stat"),
            ),
        ),
        PolicyRule(
            "python-process",
            "allow",
            Capability(CapabilityKind.PROCESS, executable, ("execute",)),
        ),
    )
    policy = Policy(root_rules)
    request = PolicyRequest(
        "read", CapabilityKind.FILESYSTEM, "workspace/private.txt", "verify-policy"
    )
    deny_policy_a = Policy(
        (
            root_rules[0],
            PolicyRule(
                "private-deny",
                "deny",
                Capability(CapabilityKind.FILESYSTEM, "workspace/private.txt", ("read",)),
                "private files are denied",
            ),
        )
    )
    deny_policy_b = Policy(tuple(reversed(deny_policy_a.rules)))
    decision_a = deny_policy_a.evaluate(request)
    decision_b = deny_policy_b.evaluate(request)
    if decision_a.to_json() != decision_b.to_json() or decision_a.allowed:
        raise RuntimeError("policy decisions are not deterministic with deny precedence")

    checks: dict[str, bool] = {"policy_determinism": True}
    # Keep all verification files inside the current workspace and remove them
    # on both success and failure.
    with tempfile.TemporaryDirectory(prefix=".capability-sandbox-verify-", dir=Path.cwd()) as temp:
        temp_root = Path(temp)
        workspace = temp_root / "workspace"
        workspace.mkdir()
        outside = temp_root / "outside.txt"
        outside.write_text("must remain confined", encoding="utf-8")
        with CapabilityFilesystem(
            workspace, policy, invocation_id=f"verify-{seed}"
        ) as filesystem:
            filesystem.write_text("allowed.txt", f"seed={seed}")
            if filesystem.read_text("allowed.txt") != f"seed={seed}":
                raise RuntimeError("allowed filesystem read/write failed")
            checks["filesystem_allow"] = True
            try:
                filesystem.read_text("../outside.txt")
            except UnsafePathError:
                checks["traversal_denied"] = True
            else:
                raise RuntimeError("filesystem traversal was not rejected")
            (workspace / "escape").symlink_to(outside)
            try:
                filesystem.read_text("escape")
            except UnsafePathError:
                checks["symlink_escape_denied"] = True
            else:
                raise RuntimeError("filesystem symlink escape was not rejected")
        try:
            with CapabilityFilesystem(workspace, Policy()) as denied_fs:
                denied_fs.read_text("allowed.txt")
        except FilesystemDeniedError as exc:
            if exc.decision.allowed:
                raise RuntimeError("filesystem denial carried an allow decision") from exc
            checks["filesystem_deny"] = True
        else:
            raise RuntimeError("filesystem default-deny policy was not enforced")

        limits = ProcessLimits(
            timeout_seconds=3.0,
            output_bytes=128,
            max_environment_variables=4,
            max_environment_bytes=128,
        )
        runner = SubprocessRunner(policy, cwd_root=workspace, limits=limits)
        output_size = 4096 + rng.randrange(1024)
        output_result = runner.run(
            [sys.executable, "-c", f"import sys; sys.stdout.write('x' * {output_size})"],
            output_limit_bytes=128,
            invocation_id=f"verify-output-{seed}",
        )
        if (
            not output_result.allowed
            or not output_result.isolated
            or not output_result.output_limited
            or len(output_result.output) > 128
        ):
            raise RuntimeError("subprocess output limit or isolation check failed")
        checks["output_limit"] = True

        try:
            runner.run(
                [sys.executable, "-c", "pass"],
                env={"UNAPPROVED": "value"},
                invocation_id=f"verify-env-{seed}",
            )
        except PermissionError:
            checks["environment_allowlist"] = True
        else:
            raise RuntimeError("subprocess accepted an unapproved environment variable")

        empty_runner = SubprocessRunner(Policy(), cwd_root=workspace, limits=limits)
        denied_process = empty_runner.run(
            [sys.executable, "-c", "raise SystemExit(99)"],
            invocation_id=f"verify-deny-{seed}",
        )
        if denied_process.allowed or denied_process.execution_record.outcome != "denied":
            raise RuntimeError("subprocess default-deny policy was not enforced")
        checks["process_deny"] = True

        heartbeat = workspace / "heartbeat"
        child = (
            "import pathlib,sys,time; p=pathlib.Path(sys.argv[1]); i=0; "
            "exec('while True:\\n p.write_text(str(i)); i+=1; time.sleep(0.01)')"
        )
        parent = (
            "import subprocess,sys,time; "
            "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]); "
            "time.sleep(30)"
        )
        timeout_result = runner.run(
            [sys.executable, "-c", parent, child, str(heartbeat)],
            timeout_seconds=0.5,
            invocation_id=f"verify-timeout-{seed}",
        )
        if not timeout_result.timed_out or timeout_result.execution_record.outcome != "timed_out":
            raise RuntimeError("subprocess timeout was not enforced")
        if not heartbeat.exists():
            raise RuntimeError("timeout scenario did not start its child process")
        heartbeat_at_return = heartbeat.read_text(encoding="ascii")
        time.sleep(0.12)
        if heartbeat.read_text(encoding="ascii") != heartbeat_at_return:
            raise RuntimeError("a subprocess descendant survived timeout cleanup")
        checks["timeout_cleanup"] = True

    return {"checks": checks, "seed": seed, "status": "passed"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-capability-sandbox")
    commands = parser.add_subparsers(dest="command", required=True)
    verify_parser = commands.add_parser("verify", help="run deterministic security checks")
    verify_parser.add_argument("--seed", type=int, default=61)
    args = parser.parse_args(argv)
    try:
        result = verify(args.seed)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"capability sandbox verification failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
