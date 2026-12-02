import json

from omniagent.sandbox_egress.cli import evaluate_lines
from omniagent.sandbox_egress.core import (
    EgressBroker,
    EgressPolicy,
    EgressRequest,
    EgressRule,
    normalize_destination,
    validate_replay,
)


def test_destination_normalization_ipv4_ipv6_and_default_deny():
    assert normalize_destination("https://127.0.0.1/") == ("127.0.0.1", 443)
    assert normalize_destination("http://[2001:0db8::1]:8080/") == ("2001:db8::1", 8080)
    broker = EgressBroker({"r": EgressPolicy(max_requests=1, max_bytes=5)})
    decision = broker.evaluate(EgressRequest("r", "https://example.org", "https", 1))
    assert (decision.decision, decision.reason) == ("deny", "denied")


def test_budget_boundaries_and_structured_malformed_decision():
    policy = EgressPolicy((EgressRule("example.org", (443,), ("https",)),), 1, 5)
    broker = EgressBroker({"r": policy})
    allowed = broker.evaluate(EgressRequest("r", "https://example.org", "https", 5))
    assert allowed.decision == "allow"
    limited = broker.evaluate(EgressRequest("r", "https://example.org", "https", 0))
    malformed = broker.evaluate(EgressRequest("r", "https://example.org", "http", 1))
    assert (limited.decision, limited.reason) == ("limit", "over_budget")
    assert (malformed.decision, malformed.reason) == ("deny", "malformed")


def test_jsonl_scenario_replays_identically_without_network_access():
    lines = open("examples/sandbox-egress.jsonl", encoding="utf-8").read().splitlines()
    first = evaluate_lines(lines)
    second = evaluate_lines(lines)
    assert first.encode() == second.encode()
    scenario = {
        "policies": {
            "allowed-run": {
                "rules": [{"host": "example.org", "ports": [443], "protocols": ["https"]}],
                "max_requests": 2,
                "max_bytes": 10,
            },
            "denied-run": {"rules": [], "max_requests": 2, "max_bytes": 10},
        },
        "requests": [
            {"run_id": "allowed-run", "destination": "https://EXAMPLE.org:443/",
             "protocol": "https", "byte_count": 6},
            {"run_id": "denied-run", "destination": "https://example.org/",
             "protocol": "https", "byte_count": 1},
            {"run_id": "allowed-run", "destination": "https://example.org/",
             "protocol": "https", "byte_count": 5},
            {"run_id": "allowed-run", "destination": "not a url", "protocol": "https",
             "byte_count": 1},
        ],
    }
    assert validate_replay(scenario, first.splitlines())
    altered = first.splitlines()[0].replace('"version":1', '"version":2')
    assert not validate_replay(scenario, [altered])
    results = [json.loads(line)["reason"] for line in first.splitlines()]
    assert results == ["allowed", "denied", "over_budget", "malformed"]
