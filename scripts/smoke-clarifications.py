#!/usr/bin/env python3
"""Run live tasks through the workspace and CLI clarification answer paths."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = "The project will finish in June and costs 10 euros."
ASK_FIRST = (
    "Create one concise sentence summarizing the supplied document. Before doing any work, "
    "ask which output language to use; do not choose one yourself. For your first response, "
    'return exactly one JSON object: {"type":"ask_user","question":"Which output language '
    'should I use?","choices":["Spanish","French"],"explanation":"The requested output '
    'language is missing."}. Do not include a deliverable in that response. After I answer, '
    "write the sentence in that language."
)


def request(base: str, path: str, payload: dict | None = None) -> object:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    message = Request(
        base + path,
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    try:
        with urlopen(message, timeout=20) as response:
            content = response.read().decode("utf-8")
            content_type = response.headers.get("content-type", "")
            return json.loads(content) if "json" in content_type else content
    except HTTPError as error:
        detail = error.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {error.code} from {path}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"could not reach {path}: {error.reason}") from error


def cli(environment: dict[str, str], *arguments: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "omniagent.cli", *arguments],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip())
    return result.stdout.strip()


def submit(base: str, instruction: str = ASK_FIRST, path: str = "language-brief.md") -> dict:
    result = request(base, "/api/runs", {
        "instruction": instruction,
        "documents": [{"path": path, "content": DOCUMENT}],
    })
    if not isinstance(result, dict) or not result.get("run_id"):
        raise RuntimeError(f"task submission failed: {result}")
    return result


def wait_for_question(base: str, run_id: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = request(base, "/api/clarifications")
        questions = result.get("questions", []) if isinstance(result, dict) else []
        question = next((item for item in questions if item.get("run_id") == run_id), None)
        if question:
            if not question.get("explanation"):
                raise RuntimeError(f"question has no missing-information explanation: {question}")
            return question
        run = request(base, f"/api/runs/{run_id}")
        if isinstance(run, dict) and run.get("status") in {"completed", "failed"}:
            raise RuntimeError(f"task ended without a pending question: {run}")
        time.sleep(0.4)
    raise TimeoutError(f"task {run_id} did not ask a question")


def wait_for_result(
    base: str, run_id: str, document_path: str, language: str, timeout: float
) -> str:
    deadline = time.monotonic() + timeout
    marker = {"Spanish": "proyecto", "French": "projet"}[language]
    while time.monotonic() < deadline:
        run = request(base, f"/api/runs/{run_id}")
        if isinstance(run, dict) and run.get("status") in {"completed", "failed"}:
            if run["status"] != "completed":
                raise RuntimeError(f"answered task did not complete: {run}")
            document = next((item for item in run.get("documents", [])
                             if item.get("path") == document_path), None)
            if not document or document.get("status") != "succeeded":
                raise RuntimeError(f"result document did not succeed: {run}")
            result = request(base, document["result_url"])
            if not isinstance(result, str) or marker not in result.casefold():
                raise RuntimeError(f"result did not use {language}: {result}")
            if language == "Spanish" and not re.search(r"\bproyecto\b", result, re.IGNORECASE):
                raise RuntimeError(f"result did not use Spanish: {result}")
            transcript = document.get("clarifications", [])
            if language in {"Spanish", "French"} and transcript:
                if transcript[-1].get("answer") != language:
                    raise RuntimeError(f"answer was not associated with its task: {transcript}")
            return result
        if isinstance(run, dict) and run.get("status") == "awaiting_answer":
            questions = request(base, "/api/clarifications")
            if any(item.get("run_id") == run_id for item in questions.get("questions", [])):
                raise RuntimeError(f"task {run_id} still needs an answer")
        time.sleep(0.4)
    raise TimeoutError(f"task {run_id} did not complete")


def start_server(environment: dict[str, str], data_dir: Path) -> tuple[subprocess.Popen, str]:
    process = subprocess.Popen(
        [sys.executable, "-u", "-m", "omniagent.cli", "folder-tasks", "web",
         "--host", "127.0.0.1", "--port", "0", "--data-dir", str(data_dir)],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert process.stdout is not None
    line = process.stdout.readline()
    match = re.search(r"http://127\.0\.0\.1:(\d+)/folder-tasks", line)
    if not match:
        process.terminate()
        raise RuntimeError(f"folder-task app did not start: {line.strip()}")
    return process, f"http://127.0.0.1:{match.group(1)}"


def main() -> int:
    environment = os.environ.copy()
    environment.setdefault("OMNIAGENT_PROVIDER", "openai-chat")
    environment.setdefault("OMNIAGENT_MODEL", environment.get("OPENAI_MODEL", "gpt-4o-mini"))
    provider = environment["OMNIAGENT_PROVIDER"].lower()
    key = {
        "openai-chat": "OPENAI_API_KEY",
        "openai-responses": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }.get(provider)
    if not key or not (environment.get(key) or environment.get("OMNIAGENT_API_KEY")):
        raise SystemExit("clarification smoke needs a configured live execution provider")
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(ROOT / "src"), environment.get("PYTHONPATH")))
    )
    timeout = float(environment.get("OMNIAGENT_CLARIFICATION_SMOKE_TIMEOUT", "180"))

    with tempfile.TemporaryDirectory(prefix="clarification-smoke-", dir=ROOT) as temporary:
        data_dir = Path(temporary) / "workspace"
        process, base = start_server(environment, data_dir)
        try:
            home = request(base, "/")
            detail_js = request(base, "/folder-tasks/assets/app.js")
            if "Needs your answer" not in home or "createCard" not in detail_js:
                raise RuntimeError("workspace inbox or task-detail question card is missing")

            ui_run = submit(base)
            ui_question = wait_for_question(base, ui_run["run_id"], timeout)
            answer = request(
                base,
                f"/api/clarifications/{ui_question['id']}/answer",
                {"answer": "French"},
            )
            if not isinstance(answer, dict) or answer.get("question", {}).get("answer") != "French":
                raise RuntimeError("workspace did not record the user's answer")
            wait_for_result(base, ui_run["run_id"], "language-brief.md", "French", timeout)
            print(f"workspace answer resumed {ui_run['run_id']} in French")

            cli_run = submit(base)
            cli_question = wait_for_question(base, cli_run["run_id"], timeout)
            questions = json.loads(cli(
                environment, "folder-tasks", "questions", "--data-dir", str(data_dir)
            ))
            if not any(item.get("id") == cli_question["id"] for item in questions):
                raise RuntimeError("CLI did not list the pending task question")
            cli(environment, "folder-tasks", "answer", cli_question["id"], "Spanish",
                "--data-dir", str(data_dir))
            wait_for_result(base, cli_run["run_id"], "language-brief.md", "Spanish", timeout)
            print(f"CLI answer resumed {cli_run['run_id']} in Spanish")

            plain = submit(base, "Write one concise sentence in Spanish. Do not ask a question.",
                           "plain-brief.md")
            wait_for_result(base, plain["run_id"], "plain-brief.md", "Spanish", timeout)
            print(f"normal task {plain['run_id']} completed without clarification")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
