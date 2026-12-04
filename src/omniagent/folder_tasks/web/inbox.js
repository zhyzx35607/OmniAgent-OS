(() => {
  const list = document.querySelector("#workspace-question-list");
  if (!list) return;
  const count = document.querySelector("#workspace-question-count");
  const status = document.querySelector("#workspace-inbox-status");
  const answered = new Map();

  async function refresh() {
    try {
      const response = await fetch("/api/clarifications", { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(`Could not load questions (${response.status})`);
      const payload = await response.json();
      const pending = Array.isArray(payload.questions) ? payload.questions : [];
      const questions = [...pending, ...answered.values()];
      const unique = new Map(questions.map((question) => [window.OmniClarifications.questionId(question), question]));
      const items = [...unique.values()];
      count.textContent = String(pending.length);
      status.textContent = pending.length
        ? `${pending.length} task${pending.length === 1 ? "" : "s"} waiting for you`
        : "No pending questions";
      if (!items.length) {
        const empty = document.createElement("p");
        empty.className = "inbox-empty";
        empty.textContent = "Your tasks will appear here when an agent needs information.";
        list.replaceChildren(empty);
      } else {
        list.replaceChildren(...items.map((question) => window.OmniClarifications.createCard(question, {
          onAnswered: (result) => {
            if (result.question) answered.set(window.OmniClarifications.questionId(result.question), result.question);
            refresh();
          },
        })));
      }
    } catch (error) {
      status.textContent = "Inbox unavailable";
      const message = document.createElement("p");
      message.className = "inbox-empty error-copy";
      message.textContent = error.message;
      list.replaceChildren(message);
    }
  }

  void refresh();
  window.setInterval(refresh, 5000);
})();
