(() => {
  const questionId = (question) => String(question.question_id ?? question.id ?? "");
  const pending = (question) => ["pending", "needs_answer", "needs_your_answer", "awaiting_answer", "awaiting_user_answer"].includes(String(question.status || "pending").toLowerCase());

  function taskUrl(question) {
    const query = new URLSearchParams();
    if (question.run_id) query.set("run_id", question.run_id);
    const documentId = question.document_id ?? question.task_id;
    if (documentId) query.set("document_id", documentId);
    return `/folder-tasks?${query}`;
  }

  async function submitAnswer(question, answer) {
    const response = await fetch(`/api/clarifications/${encodeURIComponent(questionId(question))}/answer`, {
      method: "POST",
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ answer }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error || `Could not submit answer (${response.status})`);
    return payload;
  }

  function choiceValue(choice) {
    if (choice && typeof choice === "object") return String(choice.value ?? choice.label ?? choice.name ?? "");
    return String(choice);
  }

  function choiceLabel(choice) {
    if (choice && typeof choice === "object") return String(choice.label ?? choice.name ?? choice.value ?? "");
    return String(choice);
  }

  function createCard(question, options = {}) {
    const card = document.createElement("article");
    const isPending = pending(question);
    card.className = `clarification-card${isPending ? " pending" : " answered"}`;
    card.dataset.questionId = questionId(question);

    const heading = document.createElement("div");
    heading.className = "clarification-heading";
    const title = document.createElement("h3");
    title.textContent = String(question.question ?? question.prompt ?? "The agent needs more information");
    const status = document.createElement("span");
    status.className = `question-state${isPending ? " pending" : " answered"}`;
    status.textContent = isPending ? "Needs your answer" : "Answered";
    heading.append(title, status);
    card.append(heading);

    const explanationText = question.explanation ?? question.missing_information ?? question.context;
    if (explanationText) {
      const explanation = document.createElement("p");
      explanation.className = "clarification-explanation";
      explanation.textContent = String(explanationText);
      card.append(explanation);
    }

    if (question.document_path || question.task_title) {
      const task = document.createElement("p");
      task.className = "clarification-task";
      task.textContent = String(question.document_path ?? question.task_title);
      card.append(task);
    }

    if (isPending) {
      const form = document.createElement("form");
      form.className = "answer-form";
      const choices = Array.isArray(question.choices) ? question.choices : [];
      let choiceSelect = null;
      if (choices.length) {
        const label = document.createElement("label");
        label.className = "field-label";
        label.textContent = "Choose an option";
        choiceSelect = document.createElement("select");
        choiceSelect.className = "answer-choice";
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = "Select an answer";
        choiceSelect.append(placeholder);
        choices.forEach((choice) => {
          const option = document.createElement("option");
          option.value = choiceValue(choice);
          option.textContent = choiceLabel(choice);
          choiceSelect.append(option);
        });
        label.append(choiceSelect);
        form.append(label);
      }

      const answerLabel = document.createElement("label");
      answerLabel.className = "field-label answer-label";
      answerLabel.textContent = choices.length ? "Or add a different answer" : "Your answer";
      const answerInput = document.createElement("textarea");
      answerInput.rows = 2;
      answerInput.placeholder = choices.length ? "Optional details or another answer" : "Type your answer";
      answerLabel.append(answerInput);
      form.append(answerLabel);

      const footer = document.createElement("div");
      footer.className = "answer-footer";
      const feedback = document.createElement("p");
      feedback.className = "answer-feedback";
      feedback.setAttribute("role", "status");
      const submit = document.createElement("button");
      submit.type = "submit";
      submit.className = "text-button primary";
      submit.textContent = "Send answer and resume task";
      footer.append(feedback, submit);
      form.append(footer);
      const updateSubmit = () => {
        submit.disabled = !(answerInput.value.trim() || choiceSelect?.value);
      };
      answerInput.addEventListener("input", updateSubmit);
      choiceSelect?.addEventListener("change", updateSubmit);
      updateSubmit();
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const freeText = answerInput.value.trim();
        const selectedChoice = choiceSelect?.value || "";
        const answer = freeText && selectedChoice ? `${selectedChoice}\n${freeText}` : freeText || selectedChoice;
        if (!answer) return;
        submit.disabled = true;
        submit.textContent = "Sending…";
        feedback.textContent = "";
        try {
          const result = await submitAnswer(question, answer);
          const updatedQuestion = result.question ?? { ...question, answer, status: "answered" };
          card.replaceWith(createCard(updatedQuestion, options));
          options.onAnswered?.(result);
        } catch (error) {
          submit.disabled = false;
          submit.textContent = "Send answer and resume task";
          feedback.textContent = error.message;
          feedback.classList.add("error");
        }
      });
      card.append(form);
    } else {
      const transcript = document.createElement("p");
      transcript.className = "answer-transcript";
      transcript.textContent = String(question.answer ?? "Your answer was recorded.");
      const transcriptLabel = document.createElement("span");
      transcriptLabel.className = "transcript-label";
      transcriptLabel.textContent = "Your answer";
      card.append(transcriptLabel, transcript);
    }

    if (options.showTaskLink !== false && question.run_id) {
      const link = document.createElement("a");
      link.className = "open-task-link";
      link.href = taskUrl(question);
      link.textContent = "Open task";
      card.append(link);
    }
    return card;
  }

  window.OmniClarifications = { createCard, questionId, pending, taskUrl };
})();
