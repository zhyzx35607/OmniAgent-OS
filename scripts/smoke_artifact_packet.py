"""运行无密钥文本与图片工作流，验证真实 HTTP / CLI 成果包。"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import nullcontext
from http.server import ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "delivery_bundles"
sys.path.insert(0, str(ROOT / "src"))

from omniagent.folder_tasks.manager import FolderTaskManager  # noqa: E402
from omniagent.folder_tasks.webapp import FolderTaskHandler  # noqa: E402


def _request(url: str, payload: object | None = None) -> tuple[bytes, dict[str, str]]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    with urlopen(Request(url, data=data, headers=headers), timeout=10) as response:
        return response.read(), dict(response.headers.items())


def _cli(command: list[str], env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "omniagent.cli", *command],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


def _completed_run(base_url: str, request: dict) -> dict:
    created, _ = _request(f"{base_url}/api/runs", request)
    run_id = json.loads(created)["run_id"]
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        content, _ = _request(f"{base_url}/api/runs/{run_id}")
        detail = json.loads(content)
        if detail["status"] in {"completed", "failed"}:
            assert detail["status"] == "completed", detail
            return detail
        time.sleep(0.05)
    raise AssertionError(f"示例运行超时：{run_id}")


def _verify_zip(content: bytes, files: dict[str, bytes], name: str, note: str) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        assert len(names) == len(set(names))
        assert set(names) == {"交付说明.md", "文件清单.md", *files}
        for path in names:
            parsed = PurePosixPath(path)
            assert not parsed.is_absolute() and ".." not in parsed.parts and "\\" not in path
        description = archive.read("交付说明.md").decode("utf-8")
        manifest = archive.read("文件清单.md").decode("utf-8")
        assert name in description and note in description
        assert "# 文件清单" in manifest and "相对路径" in manifest
        for path, expected in files.items():
            assert archive.read(path) == expected
            assert path in manifest
        assert ROOT.as_posix() not in description + manifest
        return names


def _export(
    base_url: str, detail: dict, selected_paths: set[str], name: str, note: str,
    output: Path, label: str, env: dict[str, str],
) -> dict:
    run_id = detail["run_id"]
    rows = detail["artifacts"]
    listed = json.loads(_cli([
        "delivery", "list", run_id, "--data-dir", str(output / "workspace"),
    ], env))
    assert {row["artifact_id"] for row in listed} == {row["artifact_id"] for row in rows}
    downloaded = {}
    for row in rows:
        preview, _ = _request(base_url + row["preview_url"])
        content, _ = _request(base_url + row["download_url"])
        assert preview == content, f"预览和下载不一致：{row['path']}"
        downloaded[row["path"]] = content

    selected = [row for row in rows if row["path"] in selected_paths]
    assert {row["path"] for row in selected} == selected_paths
    assert len(selected) < len(rows), "示例必须证明未选文件被排除"
    selected_ids = [row["artifact_id"] for row in selected]
    files = {path: downloaded[path] for path in selected_paths}
    http_zip, headers = _request(f"{base_url}/api/runs/{run_id}/delivery-bundle", {
        "artifact_ids": selected_ids, "package_name": name, "note": note,
    })
    assert headers.get("Content-Type") == "application/zip"
    assert quote(name + ".zip", safe="") in headers.get("Content-Disposition", "")
    entries = _verify_zip(http_zip, files, name, note)
    http_name = f"{label}交付包-HTTP.zip"
    cli_name = f"{label}交付包-CLI.zip"
    (output / http_name).write_bytes(http_zip)
    note_path = output / f"{label}交付说明.txt"
    note_path.write_text(note, encoding="utf-8")
    _cli([
        "delivery", "export", run_id, str(output / cli_name),
        *[argument for identity in selected_ids for argument in ("--artifact-id", identity)],
        "--package-name", name, "--note-file", str(note_path),
        "--data-dir", str(output / "workspace"),
    ], env)
    assert _verify_zip((output / cli_name).read_bytes(), files, name, note) == entries
    for excluded in set(downloaded) - selected_paths:
        assert excluded not in entries
    return {
        "run_id": run_id,
        "status": detail["status"],
        "page": f"/folder-tasks?run_id={run_id}",
        "package_name": name,
        "note": note,
        "artifact_ids": selected_ids,
        "selected_paths": sorted(selected_paths),
        "excluded_paths": sorted(set(downloaded) - selected_paths),
        "sha256": {path: hashlib.sha256(data).hexdigest() for path, data in files.items()},
        "exports": {"http": http_name, "cli": cli_name},
        "zip_entries": entries,
    }


def _run(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    # 只在本脚本进程中禁用云端凭据；工作流明确选择真实的本地执行器。
    for variable in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "OMNIAGENT_API_KEY", "OMNIAGENT_POLICY",
    ):
        os.environ.pop(variable, None)
    os.environ["OMNIAGENT_PROVIDER"] = "local-text"
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (
        str(ROOT / "src"), env.get("PYTHONPATH", ""),
    )))
    manager = FolderTaskManager(output / "workspace")
    handler = type("SmokeFolderTaskHandler", (FolderTaskHandler,), {
        "manager": manager,
        "log_message": lambda *_args: None,
    })
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        documents = [
            {"path": path.relative_to(FIXTURES / "text").as_posix(),
             "content": path.read_text(encoding="utf-8")}
            for path in sorted((FIXTURES / "text").rglob("*.md"))
        ]
        text_run = _completed_run(base_url, {
            "instruction": "整理文本，输出中文摘要和要点。", "documents": documents,
        })
        text_paths = {row["path"] for row in text_run["artifacts"]}
        assert text_paths == {f"results/{doc['path']}.result.md" for doc in documents}
        text_record = _export(
            base_url, text_run, {"results/报告/项目进展.md.result.md"},
            "项目进展交付包", "项目进展摘要，供周会确认。", output, "文本", env,
        )
        attachments = [{
            "path": path.name, "media_type": "text/csv",
            "content_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
        } for path in sorted((FIXTURES / "image").glob("*.csv"))]
        image_run = _completed_run(base_url, {
            "instruction": "合并 CSV 并生成运行摘要、数值图和合并表格。",
            "attachments": attachments, "execution": "local",
        })
        assert {row["path"] for row in image_run["artifacts"]} == {
            "summary.md", "chart.svg", "chart.png", "combined.csv",
        }
        image_record = _export(
            base_url, image_run, {"chart.svg"}, "汇总图表交付包",
            "本地 CSV 汇总生成的图表，用于周会展示。", output, "图片", env,
        )
        report = {
            "provider": "local-text", "requires_api_key": False,
            "data_dir": "workspace", "text": text_record, "image": image_record,
        }
        (output / "verification.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        print("通过：无密钥文本与图片工作流均已完成，HTTP 与 CLI 的 ZIP 内容验证一致。")
        print(f"文本运行：{text_run['run_id']}；图片运行：{image_run['run_id']}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir", type=Path,
        help="保留运行工作区、四个 ZIP 与验证记录，便于继续从网页导出；默认用临时目录。",
    )
    args = parser.parse_args()
    context = (
        nullcontext(args.output_dir.resolve()) if args.output_dir
        else tempfile.TemporaryDirectory(prefix=".artifact-packet-smoke-", dir=ROOT)
    )
    with context as directory:
        _run(Path(directory))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
