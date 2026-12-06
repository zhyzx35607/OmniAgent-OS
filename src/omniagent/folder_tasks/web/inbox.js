(() => {
  const list = document.querySelector("#workspace-question-list");
  if (!list) return;
  const count = document.querySelector("#workspace-question-count");
  const status = document.querySelector("#workspace-inbox-status");
  const answered = new Map();

  async function refresh() {
    try {
      const response = await fetch("/api/clarifications", { headers: { Accept: "application/json" } });
      if (!response.ok) throw new Error(`加载问题失败（${response.status}）`);
      const payload = await response.json();
      const pending = Array.isArray(payload.questions) ? payload.questions : [];
      const questions = [...pending, ...answered.values()];
      const unique = new Map(questions.map((question) => [window.OmniClarifications.questionId(question), question]));
      const items = [...unique.values()];
      count.textContent = String(pending.length);
      status.textContent = pending.length
        ? `${pending.length} 项任务等待你的答复`
        : "没有待答复问题";
      if (!items.length) {
        const empty = document.createElement("p");
        empty.className = "inbox-empty";
        empty.textContent = "代理需要补充信息时，相关任务会显示在这里。";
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
      status.textContent = "收件箱暂不可用";
      const message = document.createElement("p");
      message.className = "inbox-empty error-copy";
      message.textContent = error.message;
      list.replaceChildren(message);
    }
  }

  void refresh();
  window.setInterval(refresh, 5000);
})();
