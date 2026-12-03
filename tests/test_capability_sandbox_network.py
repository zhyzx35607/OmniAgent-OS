from __future__ import annotations

import socket

import pytest

from omniagent.capability_sandbox.network import CapabilityNetwork, NetworkDeniedError
from omniagent.capability_sandbox.policy import (
    Capability,
    CapabilityKind,
    Policy,
    PolicyRule,
)


def test_network_connection_requires_exact_explicit_endpoint() -> None:
    server = socket.socket()
    server.bind(("localhost", 0))
    server.listen(1)
    host, port = server.getsockname()
    decisions = []
    policy = Policy(
        (
            PolicyRule(
                "local-service",
                "allow",
                Capability(CapabilityKind.NETWORK, f"{host}:{port}", ("connect",)),
            ),
        )
    )

    client = CapabilityNetwork(policy, invocation_id="run-7", on_decision=decisions.append)
    try:
        connection = client.connect(host, port)
        accepted, _ = server.accept()
        connection.close()
        accepted.close()
    finally:
        server.close()

    assert decisions[-1].allowed is True
    assert decisions[-1].request.invocation_id == "run-7"
    assert decisions[-1].request.resource == f"{host}:{port}"


def test_network_denial_happens_before_dns_or_socket_creation() -> None:
    decisions = []
    network = CapabilityNetwork(Policy(), on_decision=decisions.append)

    with pytest.raises(NetworkDeniedError) as error:
        network.connect("not-a-resolvable-host.invalid", 443)

    assert error.value.decision.allowed is False
    assert decisions[0].request.resource == "not-a-resolvable-host.invalid:443"


def test_network_endpoint_validation_is_strict() -> None:
    network = CapabilityNetwork(Policy())
    for host, port in (("bad host", 443), ("example.com", True), ("example.com", 0)):
        with pytest.raises(ValueError):
            network.connect(host, port)
