import io
import json

import pytest

from omniagent.sandbox_metering import ResourceLimits, Usage, replay


def test_limits_boundary_overflow_and_deterministic_first_exceeded():
    usage = Usage()
    usage.add(cpu_ns=(1 << 63) - 1)
    usage.add(cpu_ns=10)
    assert usage.cpu_ns == (1 << 63) - 1
    assert usage.exceeded(ResourceLimits(cpu_ns=(1 << 63) - 1)) is None
    usage.add(memory_bytes=9, output_bytes=9, subprocess_count=9)
    assert usage.exceeded(ResourceLimits(memory_bytes=0, output_bytes=0)) == "memory_bytes"
    with pytest.raises(ValueError):
        ResourceLimits(cpu_ns=True)
    with pytest.raises(ValueError):
        usage.add(output_bytes=-1)


def test_replay_is_stable_and_attributes_first_exceeded_limit():
    records = b"\n".join(
        json.dumps(item).encode()
        for item in (
            {"run_id": "r", "tool": "a", "cpu_ns": 1, "memory_bytes": 2,
             "output_bytes": 3, "subprocess_count": 1},
            {"run_id": "r", "tool": "b", "cpu_ns": 4, "memory_bytes": 5,
             "output_bytes": 6, "subprocess_count": 2, "exceeded_limit": "output_bytes"},
        )
    )
    first = json.dumps(replay(io.BytesIO(records)), sort_keys=True, separators=(",", ":"))
    second = json.dumps(replay(io.BytesIO(records)), sort_keys=True, separators=(",", ":"))
    assert first.encode() == second.encode()
    assert json.loads(first)["runs"]["r"]["first_exceeded_limit"] == "output_bytes"
    with pytest.raises(ValueError):
        replay(io.BytesIO(records), max_records=1)
