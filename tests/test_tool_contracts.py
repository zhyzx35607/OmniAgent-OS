import json
from pathlib import Path

from omniagent.tool_contracts import Contract, Field, negotiate, validate_payload


def test_negotiation_and_report_are_deterministic():
    fixture = json.loads(Path("tests/data/tool-contracts.json").read_text())
    consumer = Contract.from_dict(fixture["consumer"])
    providers = [Contract.from_dict(item) for item in fixture["providers"]]
    first = negotiate(providers, consumer)
    second = negotiate(list(reversed(providers)), consumer)
    assert first.selected.version == "1.3.0"
    assert first.to_json() == second.to_json()
    assert first.to_dict()["rejected"] == [
        {"version": "2.0.0", "reasons": ["major version differs"]}
    ]


def test_runtime_validation_reports_missing_type_and_size():
    contract = Contract("echo", "1.0.0", (Field("text", "string"),), max_payload_bytes=32)
    assert [issue.code for issue in validate_payload(contract, {})] == ["missing_required"]
    assert [issue.code for issue in validate_payload(contract, {"text": 1})] == ["type_mismatch"]
    assert [issue.code for issue in validate_payload(contract, {"text": "x" * 50})] == [
        "payload_too_large"
    ]
