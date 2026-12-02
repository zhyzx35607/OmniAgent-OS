import threading

import pytest

from omniagent.capability_leases import (
    LeaseConflict,
    LeaseEnforcer,
    LeaseError,
    LeaseRegistry,
    ResourceScope,
)
from omniagent.capability_leases.enforcement import LeaseCancellation, LeaseCancelled
from omniagent.capability_leases.scenario import main as run_scenario


def create_registry(clock):
    registry = LeaseRegistry(clock)
    lease = registry.issue(
        lease_id="lease-1",
        issuer="operator",
        subject="agent-1",
        tools={"write"},
        scopes=(ResourceScope("workspace", "docs/*"),),
        ttl_seconds=5,
    )
    return registry, lease


def test_expiry_boundary_and_generation_fencing():
    now = [10.0]
    registry, lease = create_registry(lambda: now[0])
    renewed = registry.renew("lease-1", expected_generation=lease.generation, ttl_seconds=2)
    with pytest.raises(LeaseConflict, match="stale_generation"):
        registry.renew("lease-1", expected_generation=lease.generation, ttl_seconds=2)
    registry.authorize(
        "lease-1",
        generation=renewed.generation,
        subject="agent-1",
        tool="write",
        resource=ResourceScope("workspace", "docs/a"),
    )
    now[0] = renewed.expires_at
    with pytest.raises(LeaseError, match="lease_expired"):
        registry.authorize(
            "lease-1",
            generation=renewed.generation,
            subject="agent-1",
            tool="write",
            resource=ResourceScope("workspace", "docs/a"),
        )


def test_revoke_racing_dispatch_never_allows_post_revoke_effect():
    registry, lease = create_registry(lambda: 10.0)
    enforcer = LeaseEnforcer(registry)
    barrier = threading.Barrier(2)
    effects = []
    outcomes = []

    def dispatch():
        try:
            barrier.wait(timeout=10)
            enforcer.dispatch(
                "lease-1",
                generation=lease.generation,
                subject="agent-1",
                tool="write",
                resource=ResourceScope("workspace", "docs/a"),
                handler=lambda args, token: effects.append(token.cancelled),
                arguments={},
            )
            outcomes.append("allowed")
        except LeaseError:
            outcomes.append("denied")

    worker = threading.Thread(target=dispatch, daemon=True)
    worker.start()
    barrier.wait(timeout=10)
    revoked = enforcer.revoke("lease-1", expected_generation=lease.generation, reason="operator")
    worker.join(timeout=10)
    assert not worker.is_alive(), "dispatch thread did not finish"
    assert len(outcomes) == 1
    if outcomes[0] == "allowed":
        assert effects == [True]
    assert revoked.generation == 2
    with pytest.raises(LeaseError, match="lease_revoked"):
        enforcer.dispatch(
            "lease-1",
            generation=revoked.generation,
            subject="agent-1",
            tool="write",
            resource=ResourceScope("workspace", "docs/a"),
            handler=lambda *_: None,
            arguments={},
        )


def test_cooperative_operation_observes_revoke_cancellation():
    now = [0.0]
    registry, lease = create_registry(lambda: now[0])
    enforcer = LeaseEnforcer(registry)
    entered, done = threading.Event(), threading.Event()
    observed = []

    def handler(_arguments, cancellation: LeaseCancellation):
        entered.set()
        assert cancellation.wait(2)
        with pytest.raises(LeaseCancelled):
            cancellation.check()
        observed.append(True)
        done.set()

    worker = threading.Thread(
        target=lambda: enforcer.dispatch(
            "lease-1",
            generation=lease.generation,
            subject="agent-1",
            tool="write",
            resource=ResourceScope("workspace", "docs/a"),
            handler=handler,
            arguments={},
        ),
        daemon=True,
    )
    worker.start()
    assert entered.wait(10), "handler did not start"
    enforcer.revoke("lease-1", expected_generation=lease.generation, reason="test")
    assert done.wait(10), "handler did not observe revocation"
    worker.join(timeout=10)
    assert not worker.is_alive(), "dispatch thread did not finish"
    assert observed == [True]


def test_scenario_runner_emits_revocation_and_stale_rejection(capsys):
    run_scenario([])
    import json

    record = json.loads(capsys.readouterr().out)
    assert record["in_flight_finished"] is True
    assert record["stale_token_rejected"] is True
    assert "in_flight_cancelled" in record["decisions"]
    assert "lease_revoked" in record["decisions"]
    assert record["revocation_latency_seconds"] >= 0
