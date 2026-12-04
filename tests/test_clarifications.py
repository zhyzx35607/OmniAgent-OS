from __future__ import annotations

import json
import time

from omniagent.folder_tasks.manager import FolderTaskManager
from omniagent.folder_tasks.runner import _clarification_request
from omniagent.router import LLMRouter


class AskThenWriteProvider:
    def __init__(self, *, ask_first: bool = True):
        self.ask_first = ask_first
        self.prompts = []

    def generate(self, prompt: str, **options: object) -> str:
        self.prompts.append(prompt)
        if len(self.prompts) == 1 and self.ask_first:
            return json.dumps({
                "type": "ask_user",
                "question": "Which output language should I use?",
                "choices": ["English", "Spanish"],
                "explanation": "The requested language is missing.",
            })
        return "Result in Spanish" if self.ask_first else "Result in English"


def test_plain_language_question_is_an_ask_user_request():
    request = _clarification_request("Which output language should I use?")

    assert request == {
        "question": "Which output language should I use?",
        "choices": [],
        "explanation": (
            "The task does not specify this detail, so the agent needs your answer "
            "before it can complete the task."
        ),
    }


def test_answer_resumes_same_document_with_transcript(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module
    import omniagent.folder_tasks.runner as runner_module

    provider = AskThenWriteProvider()
    actual_run_documents = runner_module.run_documents

    def run_with_provider(*args, **kwargs):
        return actual_run_documents(
            *args, router_factory=lambda: LLMRouter({"test": provider}), **kwargs
        )

    monkeypatch.setattr(manager_module, "run_documents", run_with_provider)
    manager = FolderTaskManager(tmp_path / "workspace")
    run = manager.start_run("Ask for the output language, then write a greeting.", [
        {"path": "greeting.md", "content": "A greeting."},
    ])
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        questions = manager.list_clarifications("pending")
        if questions:
            break
        time.sleep(0.01)

    assert questions
    question = questions[0]
    waiting = manager.get_run(run["run_id"])
    assert waiting["status"] == "awaiting_answer"
    assert waiting["documents"][0]["status"] == "awaiting_answer"
    assert (question["run_id"], question["document_id"]) == (
        run["run_id"], run["documents"][0]["id"]
    )

    manager.answer_clarification(question["id"], "Spanish")
    manager.wait(run["run_id"], timeout=3)
    completed = manager.get_run(run["run_id"])
    transcript = completed["documents"][0]["clarifications"]
    assert completed["run_id"] == run["run_id"]
    assert completed["status"] == "completed"
    assert manager.result_text(run["run_id"], run["documents"][0]["id"])[0] == "Result in Spanish"
    assert transcript[0]["answer"] == "Spanish"
    assert transcript[0]["status"] == "answered"
    assert "Spanish" in provider.prompts[1]


def test_task_without_question_completes_normally(tmp_path, monkeypatch):
    import omniagent.folder_tasks.manager as manager_module
    import omniagent.folder_tasks.runner as runner_module

    provider = AskThenWriteProvider(ask_first=False)
    actual_run_documents = runner_module.run_documents

    def run_with_provider(*args, **kwargs):
        return actual_run_documents(
            *args, router_factory=lambda: LLMRouter({"test": provider}), **kwargs
        )

    monkeypatch.setattr(manager_module, "run_documents", run_with_provider)
    manager = FolderTaskManager(tmp_path / "workspace")
    run = manager.start_run("Write a greeting in English.", [
        {"path": "greeting.md", "content": "A greeting."},
    ])
    manager.wait(run["run_id"], timeout=3)
    completed = manager.get_run(run["run_id"])

    assert completed["status"] == "completed"
    assert completed["documents"][0]["clarifications"] == []
    assert manager.list_clarifications() == []
    assert len(provider.prompts) == 1
