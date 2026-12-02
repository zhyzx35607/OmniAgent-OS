import json
from pathlib import Path

import pytest

from omniagent.tool_contracts import (
    Contract,
    ContractError,
    Field,
    compare_contracts,
    negotiate,
    validate_payload,
)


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


def test_nested_constraints_output_validation_and_diagnostic_limit():
    contract = Contract.from_dict(
        {
            "tool": "search",
            "version": "1.0.0",
            "fields": [
                {
                    "name": "query",
                    "type": "object",
                    "properties": [
                        {"name": "mode", "type": "string", "enum": ["fast", "deep"]},
                        {"name": "limit", "type": "integer", "minimum": 1, "maximum": 10},
                    ],
                },
                {
                    "name": "matches",
                    "type": "array",
                    "required": False,
                    "items": {"type": "string", "enum": ["a", "b"]},
                },
            ],
        }
    )
    diagnostics = validate_payload(
        contract,
        {"query": {"mode": "slow", "limit": 11}, "matches": ["c", 3]},
        direction="output",
        max_diagnostics=3,
    )
    assert [(item.path, item.code) for item in diagnostics] == [
        ("$.matches[0]", "enum_mismatch"),
        ("$.matches[1]", "type_mismatch"),
        ("$.query.limit", "above_maximum"),
    ]


def test_contract_comparison_classifies_schema_changes():
    before = Contract.from_dict(
        {"tool": "lookup", "version": "1.0.0", "fields": [{"name": "key", "type": "string"}]}
    )
    after = Contract.from_dict(
        {
            "tool": "lookup",
            "version": "2.0.0",
            "fields": [
                {"name": "key", "type": "string"},
                {"name": "region", "type": "string", "required": False},
            ],
        }
    )
    report = compare_contracts(before, after)
    assert report.classification == "compatible"
    assert report.changes[0].path == "$.region"
    breaking = compare_contracts(before, Contract("lookup", "1.1.0", (Field("key", "integer"),)))
    assert breaking.classification == "breaking"
    assert breaking.changes[0].reason == "field type changed"


def test_schema_rejects_invalid_constraints_and_bounds_diagnostics():
    with pytest.raises(ContractError):
        Field("count", "integer", minimum=5, maximum=2)
    contract = Contract("many", "1.0.0", tuple(Field(f"field{i}", "string") for i in range(5)))
    issues = validate_payload(contract, {}, max_diagnostics=2)
    assert len(issues) == 2
    assert [issue.path for issue in issues] == ["$.field0", "$.field1"]
