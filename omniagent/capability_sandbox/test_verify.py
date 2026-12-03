from omniagent.capability_sandbox.cli import verify


def test_seeded_capability_sandbox_verification() -> None:
    result = verify(61)

    assert result["status"] == "passed"
    assert all(result["checks"].values())
