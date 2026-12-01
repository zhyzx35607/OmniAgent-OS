import io
import json

import pytest

from omniagent.capability_registry import (
    Capability,
    CapabilityRegistry,
    ExecutionConstraints,
    Provider,
    RegistryConflict,
    Version,
    VersionRange,
)
from omniagent.capability_registry.replay import replay


def provider(provider_id="worker-a", version="1.0.0", *, revision=1, platforms=()):
    return Provider(
        provider_id=provider_id,
        version=Version.parse(version),
        capabilities=(Capability("render", Version.parse("2.1.0")),),
        constraints=ExecutionConstraints(platforms=frozenset(platforms)),
        revision=revision,
    )


def test_version_range_boundaries_and_validation():
    version_range = VersionRange.parse(">=2.0.0 <3.0.0")
    assert version_range.contains(Version.parse("2.0.0"))
    assert version_range.contains(Version.parse("2.9.9"))
    assert not version_range.contains(Version.parse("3.0.0"))
    with pytest.raises(ValueError):
        VersionRange.parse(">=3.0.0 <2.0.0")


def test_updates_are_compare_and_swap_and_revoke_excludes_provider():
    registry = CapabilityRegistry()
    registry.register(provider())
    with pytest.raises(RegistryConflict):
        registry.register(provider())
    with pytest.raises(RegistryConflict):
        registry.update(provider(version="1.1.0", revision=2), expected_revision=0)
    registry.update(provider(version="1.1.0", revision=2), expected_revision=1)
    registry.revoke("worker-a", "security incident", expected_revision=2)
    resolution = registry.resolve((Capability("render", Version.parse("2.0.0")),))
    assert resolution.eligible == ()
    assert resolution.rejected[0].code == "revoked"


def test_resolution_is_sorted_and_reports_constraints_and_ranges():
    registry = CapabilityRegistry()
    registry.register(provider("z-worker", platforms=("linux",)))
    registry.register(provider("a-worker", platforms=("windows",)))
    result = registry.resolve(
        (Capability("render", Version.parse("1.0.0")),),
        version_ranges={"render": VersionRange.parse("^2.0.0")},
        constraints=ExecutionConstraints(platforms=frozenset({"linux"})),
    )
    assert [item.provider_id for item in result.eligible] == ["z-worker"]
    assert [item.provider_id for item in result.rejected] == ["a-worker"]
    assert result.rejected[0].code == "platform"


def test_replay_is_byte_deterministic_and_enforces_limits():
    events = [
        {"type": "register", "provider": provider().to_dict()},
        {
            "type": "query",
            "capabilities": [{"name": "render", "version": "2.0.0"}],
            "version_ranges": {"render": ">=2.0.0 <3.0.0"},
        },
    ]
    stream = "".join(json.dumps(event, sort_keys=True) + "\n" for event in events)
    assert replay(io.StringIO(stream)) == replay(io.StringIO(stream))
    with pytest.raises(ValueError, match="byte limit"):
        replay(io.StringIO('{"type":"register"}\n'), max_event_bytes=3)
    with pytest.raises(ValueError, match="invalid event"):
        replay(io.StringIO("not json\n"))
