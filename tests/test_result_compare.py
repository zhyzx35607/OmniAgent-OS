from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.result_compare import ComparisonStore


def save_run(root: Path, run_id: str, artifacts: dict[str, tuple[bytes, str] | None]) -> None:
    run_dir = root / "runs" / run_id
    (run_dir / "artifacts").mkdir(parents=True)
    (run_dir / "instruction.txt").write_text(f"Make deliverables for {run_id}.", encoding="utf-8")
    entries = []
    for path, value in artifacts.items():
        content, media_type = value if value is not None else (b"unused", "text/plain")
        identity = hashlib.sha256(path.encode() + b"\0" + content).hexdigest()[:16]
        entry = {
            "id": identity,
            "path": path,
            "media_type": media_type,
            "size": len(content),
            "status": "completed",
        }
        entries.append(entry)
        if value is not None:
            (run_dir / "artifacts" / f"{identity}.blob").write_bytes(content)
    state = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "completed",
        "file_task": True,
        "execution": "agent",
        "inputs": [],
        "documents": [],
        "artifacts": entries,
    }
    (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")


def test_path_matching_text_diff_images_and_persisted_choice(tmp_path):
    left_id, right_id = "1" * 16, "2" * 16
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
        b"<script>alert(2)</script><circle r=\"4\"/></svg>"
    )
    save_run(
        tmp_path,
        left_id,
        {
            "shared/brief.txt": (b"old line\n", "text/plain"),
            "removed.bin": (b"\x00\x01", "application/octet-stream"),
            "missing.txt": None,
            "mark.svg": (svg, "image/svg+xml"),
        },
    )
    save_run(
        tmp_path,
        right_id,
        {
            "shared/brief.txt": (b"new line\n", "text/plain"),
            "added.txt": (b"new file\n", "text/plain"),
            "mark.svg": (svg, "image/svg+xml"),
        },
    )
    manager = FolderTaskManager(tmp_path)
    store = ComparisonStore(tmp_path, manager)
    comparison = store.create(left_id, right_id)
    artifacts = {item["path"]: item for item in comparison["artifacts"]}

    assert artifacts["shared/brief.txt"]["status"] == "changed"
    assert "-old line" in artifacts["shared/brief.txt"]["diff"]
    assert "+new line" in artifacts["shared/brief.txt"]["diff"]
    assert artifacts["added.txt"]["status"] == "added"
    assert artifacts["removed.bin"]["status"] == "removed"
    assert artifacts["missing.txt"]["status"] == "missing"
    image_url = artifacts["mark.svg"]["left"]["data_url"]
    svg_preview = base64.b64decode(image_url.split(",", 1)[1]).decode()
    assert "<script" not in svg_preview
    assert "onload" not in svg_preview
    assert artifacts["mark.svg"]["status"] == "unchanged"

    store.update(comparison["id"], notes="Keep the cleaner copy.", preferred_run_id=right_id)
    assert store.list_comparisons()[0]["preferred_run_id"] == right_id
    reopened = ComparisonStore(tmp_path, FolderTaskManager(tmp_path))
    assert reopened.create(left_id, right_id)["notes"] == "Keep the cleaner copy."
    assert reopened.get(comparison["id"])["preferred_run_id"] == right_id


def test_binary_artifacts_are_downloadable_without_inline_text(tmp_path):
    left_id, right_id = "3" * 16, "4" * 16
    save_run(tmp_path, left_id, {"archive.bin": (b"\x00\xffpayload", "application/octet-stream")})
    save_run(tmp_path, right_id, {"archive.bin": (b"\x00\x00payload", "application/octet-stream")})
    result = ComparisonStore(tmp_path).create(left_id, right_id)
    artifact = result["artifacts"][0]

    assert artifact["status"] == "changed"
    assert artifact["kind"] == "binary"
    assert artifact["left"]["download_url"].endswith("/download")
    assert "text" not in artifact["left"]
    assert "data_url" not in artifact["left"]


def test_comparison_includes_input_and_output_text_diffs(tmp_path):
    run_ids = ("8" * 16, "9" * 16)
    for run_id, input_text, output_text in zip(
        run_ids,
        ("old request\n", "new request\n"),
        ("old result\n", "new result\n"),
        strict=True,
    ):
        save_run(tmp_path, run_id, {"result.txt": (output_text.encode(), "text/plain")})
        run_dir = tmp_path / "runs" / run_id
        state_path = run_dir / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        input_dir = run_dir / "inputs"
        input_dir.mkdir()
        values = {
            "request.txt": (input_text.encode(), "text/plain"),
            "archive.bin": (
                b"old binary" if run_id == run_ids[0] else b"new binary",
                "application/octet-stream",
            ),
            "missing.txt": (
                b"present" if run_id == run_ids[0] else None,
                "text/plain",
            ),
        }
        state["inputs"] = []
        for path, (content, media_type) in values.items():
            if content is not None:
                (input_dir / path).write_bytes(content)
            state["inputs"].append(
                {
                    "id": hashlib.sha256(path.encode()).hexdigest()[:16],
                    "path": path,
                    "media_type": media_type,
                    "size": len(content) if content is not None else None,
                }
            )
        state_path.write_text(json.dumps(state), encoding="utf-8")

    comparison = ComparisonStore(tmp_path).create(*run_ids)

    input_diff = next(
        item for item in comparison["input_diffs"] if item["path"] == "request.txt"
    )
    assert input_diff["path"] == "request.txt"
    assert input_diff["status"] == "changed"
    assert "-old request" in input_diff["diff"]
    assert "+new request" in input_diff["diff"]
    binary_diff = next(
        item for item in comparison["input_diffs"] if item["path"] == "archive.bin"
    )
    assert binary_diff["status"] == "changed"
    assert binary_diff["diff"] is None
    missing_diff = next(
        item for item in comparison["input_diffs"] if item["path"] == "missing.txt"
    )
    assert missing_diff["status"] == "missing"
    assert comparison["summary_status"] == "changed"
    assert "-old result" in comparison["summary_diff"]
    assert "+new result" in comparison["summary_diff"]


def test_saved_document_run_includes_original_input_and_only_recorded_metrics(tmp_path):
    run_id, document_id = "5" * 16, "6" * 16
    run_dir = tmp_path / "runs" / run_id
    (run_dir / "sources").mkdir(parents=True)
    (run_dir / "results").mkdir()
    (run_dir / "instruction.txt").write_text("Rewrite the draft.", encoding="utf-8")
    (run_dir / "sources" / f"{document_id}.txt").write_text("Original draft", encoding="utf-8")
    (run_dir / "results" / f"{document_id}.md").write_text("Finished draft", encoding="utf-8")
    state = {
        "schema_version": 1,
        "run_id": run_id,
        "status": "completed",
        "execution": "agent",
        "inputs": [],
        "artifacts": [],
        "metrics": {"elapsed_seconds": 1.25},
        "documents": [
            {
                "id": document_id,
                "path": "notes/draft.txt",
                "status": "succeeded",
                "result_file": f"{document_id}.md",
                "clarification_ids": [],
            }
        ],
    }
    (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    right_id = "7" * 16
    save_run(tmp_path, right_id, {})

    run = ComparisonStore(tmp_path).create(run_id, right_id)["left"]
    assert run["instruction"] == "Rewrite the draft."
    assert run["inputs"][0]["text"] == "Original draft"
    assert run["metrics"] == {"elapsed_seconds": 1.25}
    assert run["artifacts"][0]["path"] == "results/notes/draft.txt.result.md"
    assert run["artifacts"][0]["text"] == "Finished draft"
