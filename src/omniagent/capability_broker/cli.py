"""Bounded deterministic policy decision command."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from .policy import Capability, Policy, PolicyError, evaluate

MAX_REQUEST_BYTES = 65_536


def _request(data: Any) -> tuple[str, Capability, float]:
    if not isinstance(data, dict) or set(data) != {"version", "subject", "capability", "now"}:
        raise PolicyError("request must contain version, subject, capability, and now")
    if data["version"] != 1 or isinstance(data["version"], bool):
        raise PolicyError("unsupported request version")
    capability = data["capability"]
    if not isinstance(capability, dict) or set(capability) != {"kind", "resource", "operation"}:
        raise PolicyError("invalid capability fields")
    subject = data["subject"]
    now = data["now"]
    if not isinstance(subject, str) or not subject:
        raise PolicyError("subject must be a nonempty string")
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        raise PolicyError("now must be a finite timestamp")
    return subject, Capability(capability["kind"], capability["resource"],
                               capability["operation"]), now


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omniagent-capability-broker")
    parser.add_argument("--policy", required=True)
    parser.add_argument("--request", required=True, help="versioned request JSON file")
    args = parser.parse_args(argv)
    try:
        policy = Policy.load(args.policy)
        with Path(args.request).open("rb") as stream:
            raw = stream.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise PolicyError("request exceeds byte limit")
        subject, capability, now = _request(json.loads(raw))
        print(json.dumps(evaluate(policy, subject, capability, now).to_dict(), sort_keys=True,
                         separators=(",", ":"), allow_nan=False))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, PolicyError, ValueError,
            TypeError, KeyError) as exc:
        print(f"capability decision failed: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
