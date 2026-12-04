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
PRIOR_DOCUMENT = DOCUMENT
ASK_FIRST = (
    "Create one concise sentence summarizing each supplied document. For "
    "language-brief.md, ask which output language to use before writing its deliverable. "
    "For your first response about that document, return exactly one JSON object: "
    '{"type":"ask_user","question":"Which output language should I use?",'
    '"choices":["Spanish","French"],"explanation":"The requested output language is missing."}. '
    "Do not include a deliverable for language-brief.md in that response. For "
    "completed-brief.md, immediately write one concise sentence in Spanish without asking a "
    "question. After I answer for language-brief.md, write its sentence in that language. "
    "Keep any completed document result and continue this same task."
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


def submit(
    base: str,
    instruction: str = ASK_FIRST,
    documents: list[dict[str, str]] | None = None,
) -> dict:
    if documents is None:
        documents = [{"path": "language-brief.md", "content": DOCUMENT}]
    result = request(base, "/api/runs", {
        "instruction": instruction,
        "documents": documents,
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
            if question.get("document_path") != "language-brief.md":
                raise RuntimeError(f"task asked about the wrong document: {question}")
            return question
        run = request(base, f"/api/runs/{run_id}")
        if isinstance(run, dict) and run.get("status") in {"completed", "failed"}:
            raise RuntimeError(f"task ended without a pending question: {run}")
        time.sleep(0.4)
    raise TimeoutError(f"task {run_id} did not ask a question")


def wait_for_result(
    base: str,
    run_id: str,
    document_path: str,
    language: str,
    timeout: float,
    *,
    expected_document_id: str,
    question: dict | None = None,
    prior_result: dict | None = None,
) -> str:
    deadline = time.monotonic() + timeout
    marker = {"Spanish": "proyecto", "French": "projet"}[language]
    other_marker = {"Spanish": "projet", "French": "proyecto"}[language]
    while time.monotonic() < deadline:
        run = request(base, f"/api/runs/{run_id}")
        if isinstance(run, dict) and run.get("status") in {"completed", "failed"}:
            if run.get("run_id") != run_id:
                raise RuntimeError(f"task identity changed after answering: {run}")
            if run["status"] != "completed":
                raise RuntimeError(f"answered task did not complete: {run}")
            document = next((item for item in run.get("documents", [])
                             if item.get("path") == document_path), None)
            if (
                not document
                or document.get("id") != expected_document_id
                or document.get("status") != "succeeded"
            ):
                raise RuntimeError(f"result document did not succeed: {run}")
            transcript = document.get("clarifications", [])
            if question is None:
                if transcript:
                    raise RuntimeError(f"task without a question has a transcript: {transcript}")
            elif not transcript or (
                transcript[-1].get("id") != question.get("id")
                or transcript[-1].get("run_id") != run_id
                or transcript[-1].get("document_id") != document.get("id")
                or transcript[-1].get("answer") != language
                or transcript[-1].get("status") != "answered"
            ):
                raise RuntimeError(
                    f"answer was not associated with its original task: {transcript}"
                )
            result = request(base, document["result_url"])
            if not isinstance(result, str) or marker not in result.casefold():
                raise RuntimeError(f"result did not use {language}: {result}")
            if other_marker in result.casefold():
                raise RuntimeError(f"result did not incorporate the {language} answer: {result}")
            if language == "Spanish" and not re.search(r"\bproyecto\b", result, re.IGNORECASE):
                raise RuntimeError(f"result did not use Spanish: {result}")
            if prior_result is not None:
                prior = next((item for item in run.get("documents", [])
                              if item.get("path") == prior_result["path"]), None)
                if not prior or prior.get("id") != prior_result["document_id"]:
                    raise RuntimeError(f"a completed document changed identity: {run}")
                if prior.get("status") != "succeeded":
                    raise RuntimeError(f"a completed document did not survive the answer: {prior}")
                preserved = request(base, prior["result_url"])
                if preserved != prior_result["text"]:
                    raise RuntimeError(
                        f"a completed document result changed after the answer: {prior}"
                    )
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


def wait_for_prior_result(base: str, run_id: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = request(base, f"/api/runs/{run_id}")
        if isinstance(run, dict):
            if run.get("run_id") != run_id:
                raise RuntimeError(f"task identity changed before answering: {run}")
            prior = next((item for item in run.get("documents", [])
                          if item.get("path") == "completed-brief.md"), None)
            if prior and prior.get("status") == "succeeded":
                text = request(base, prior["result_url"])
                if not isinstance(text, str) or "proyecto" not in text.casefold():
                    raise RuntimeError(f"prior task result did not complete in Spanish: {text}")
                return {"path": prior["path"], "document_id": prior["id"], "text": text}
            if prior and prior.get("status") == "failed":
                raise RuntimeError(f"prior task result failed: {prior}")
        time.sleep(0.4)
    raise TimeoutError(f"task {run_id} did not preserve its completed document")


def verify_workspace_assets(base: str) -> None:
    home = request(base, "/")
    task_page = request(base, "/folder-tasks")
    inbox_js = request(base, "/folder-tasks/assets/inbox.js")
    task_js = request(base, "/folder-tasks/assets/app.js")
    clarification_js = request(base, "/folder-tasks/assets/clarifications.js")
    if "Needs your answer" not in home or "inbox.js" not in home:
        raise RuntimeError("workspace inbox is missing from the home page")
    if "clarifications.js" not in task_page or "app.js" not in task_page:
        raise RuntimeError("task-detail clarification assets are missing")
    if (
        '/api/clarifications' not in inbox_js
        or "createCard" not in inbox_js
        or "answered.set(" not in inbox_js
    ):
        raise RuntimeError("workspace inbox does not load and render pending questions")
    if (
        "window.OmniClarifications.createCard" not in task_js
        or "item.clarifications" not in task_js
        or "result.run" not in task_js
    ):
        raise RuntimeError("task detail does not render its clarification transcript")
    if (
        'form.addEventListener("submit"' not in clarification_js
        or "submitAnswer(question, answer)" not in clarification_js
        or "answer-transcript" not in clarification_js
    ):
        raise RuntimeError(
            "inbox and task-detail answer submission or transcript rendering is missing"
        )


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
            verify_workspace_assets(base)

            ui_run = submit(base, documents=[
                {"path": "language-brief.md", "content": DOCUMENT},
                {"path": "completed-brief.md", "content": PRIOR_DOCUMENT},
            ])
            ui_document = next(item for item in ui_run["documents"]
                               if item["path"] == "language-brief.md")
            ui_question = wait_for_question(base, ui_run["run_id"], timeout)
            if ui_question.get("document_id") != ui_document["id"]:
                raise RuntimeError(f"workspace question changed document identity: {ui_question}")
            prior_result = wait_for_prior_result(base, ui_run["run_id"], timeout)
            answer = request(
                base,
                f"/api/clarifications/{ui_question['id']}/answer",
                {"answer": "French"},
            )
            if not isinstance(answer, dict) or answer.get("question", {}).get("answer") != "French":
                raise RuntimeError("workspace did not record the user's answer")
            wait_for_result(
                base,
                ui_run["run_id"],
                "language-brief.md",
                "French",
                timeout,
                expected_document_id=ui_document["id"],
                question=ui_question,
                prior_result=prior_result,
            )
            pending_after_answer = request(base, "/api/clarifications")
            if any(item.get("id") == ui_question["id"]
                   for item in pending_after_answer.get("questions", [])):
                raise RuntimeError("answered workspace question remains in the pending inbox")
            print(f"workspace answer resumed {ui_run['run_id']} in French")

            cli_run = submit(base, documents=[
                {"path": "language-brief.md", "content": DOCUMENT},
                {"path": "completed-brief.md", "content": PRIOR_DOCUMENT},
            ])
            cli_document = next(item for item in cli_run["documents"]
                                if item["path"] == "language-brief.md")
            cli_question = wait_for_question(base, cli_run["run_id"], timeout)
            if cli_question.get("document_id") != cli_document["id"]:
                raise RuntimeError(f"CLI question changed document identity: {cli_question}")
            questions = json.loads(cli(
                environment, "folder-tasks", "questions", "--data-dir", str(data_dir)
            ))
            if not any(item.get("id") == cli_question["id"] for item in questions):
                raise RuntimeError("CLI did not list the pending task question")
            prior_result = wait_for_prior_result(base, cli_run["run_id"], timeout)
            cli_answer = json.loads(cli(
                environment,
                "folder-tasks",
                "answer",
                cli_question["id"],
                "Spanish",
                "--data-dir",
                str(data_dir),
            ))
            if cli_answer.get("answer") != "Spanish" or cli_answer.get("status") != "answered":
                raise RuntimeError(f"CLI did not record the task answer: {cli_answer}")
            wait_for_result(
                base,
                cli_run["run_id"],
                "language-brief.md",
                "Spanish",
                timeout,
                expected_document_id=cli_document["id"],
                question=cli_question,
                prior_result=prior_result,
            )
            print(f"CLI answer resumed {cli_run['run_id']} in Spanish")

            plain = submit(base, "Write one concise sentence in Spanish. Do not ask a question.",
                           [{"path": "plain-brief.md", "content": DOCUMENT}])
            plain_document = plain["documents"][0]
            wait_for_result(
                base,
                plain["run_id"],
                "plain-brief.md",
                "Spanish",
                timeout,
                expected_document_id=plain_document["id"],
            )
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
