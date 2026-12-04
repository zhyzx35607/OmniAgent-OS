const comparisonSection = document.querySelector("#saved-comparisons");
if (comparisonSection) {
  const leftPicker = comparisonSection.querySelector("#compare-left");
  const rightPicker = comparisonSection.querySelector("#compare-right");
  const comparisonHistory = comparisonSection.querySelector("#comparison-history");
  const comparisonView = comparisonSection.querySelector("#comparison-view");
  const comparisonMessage = comparisonSection.querySelector("#comparison-message");
  let runs = [];

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  async function request(path, options = {}) {
    const response = await fetch(path, {
      ...options,
      headers: { Accept: "application/json", ...(options.headers || {}) },
    });
    if (!response.ok) throw new Error((await response.text()) || `Request failed (${response.status})`);
    return response.headers.get("content-type")?.includes("json") ? response.json() : response;
  }

  function message(value, error = false) {
    comparisonMessage.textContent = value;
    comparisonMessage.classList.toggle("error", error);
    comparisonMessage.classList.toggle("success", !error && Boolean(value));
    comparisonMessage.hidden = !value;
  }

  function fillRunPicker(select, selectedId) {
    select.replaceChildren();
    for (const run of runs) {
      const option = node("option", `${run.run_id} · ${run.summary || "Completed run"}`);
      option.value = run.run_id;
      select.append(option);
    }
    if (runs.some((run) => run.run_id === selectedId)) select.value = selectedId;
  }

  function historyCard(comparison) {
    const card = node("div", undefined, "comparison-history-card");
    const summary = node(
      "span",
      `${comparison.left_run_id || comparison.left?.run_id} ↔ ${comparison.right_run_id || comparison.right?.run_id}`,
    );
    const status = comparison.preferred_run_id
      ? `Preferred ${comparison.preferred_run_id}`
      : comparison.notes ? "Notes saved" : "Open comparison";
    const open = node("button", status, "text-button");
    open.type = "button";
    open.addEventListener("click", () => showComparison(comparison.id));
    card.append(summary, open);
    return card;
  }

  function textBlock(title, value) {
    const section = node("section", undefined, "comparison-run-field");
    section.append(node("h4", title), node("pre", value || "Unavailable"));
    return section;
  }

  function runCard(run, comparison) {
    const card = node("section", undefined, "comparison-run-card");
    card.append(node("h3", run.run_id), node("p", run.status || "completed", "comparison-status"));
    card.append(textBlock("Instruction", run.instruction));
    card.append(textBlock("Completion summary", run.summary));
    const inputs = node("section", undefined, "comparison-run-field");
    inputs.append(node("h4", "Inputs"));
    for (const input of run.inputs || []) {
      inputs.append(node("strong", `${input.path} · ${input.size ?? 0} bytes`));
      if (input.text !== undefined) inputs.append(node("pre", input.text));
      else inputs.append(node("p", "Input content unavailable."));
    }
    if (!(run.inputs || []).length) inputs.append(node("p", "No input files recorded."));
    card.append(inputs);
    const metrics = node("section", undefined, "comparison-run-field");
    metrics.append(node("h4", "Recorded metrics"));
    const entries = Object.entries(run.metrics || {});
    metrics.append(node("p", entries.length ? entries.map(([key, value]) => `${key.replaceAll("_", " ")}: ${value}`).join(" · ") : "No execution metrics recorded."));
    const download = node("a", "Download finished work", "text-button primary");
    download.href = run.download_url || `/api/runs/${encodeURIComponent(run.run_id)}/results.zip`;
    download.setAttribute("download", "");
    metrics.append(download);
    if (comparison.preferred_run_id === run.run_id) metrics.append(node("span", "Preferred result", "comparison-preferred"));
    card.append(metrics);
    return card;
  }

  function artifactSide(label, artifact) {
    const side = node("section", undefined, "comparison-artifact-side");
    side.append(node("h4", label));
    if (!artifact) {
      side.append(node("p", "File not present in this run."));
      return side;
    }
    if (artifact.missing) {
      side.append(node("p", "This artifact is listed in the run, but its saved file is missing."));
      return side;
    }
    side.append(node("p", `${artifact.media_type || artifact.kind} · ${artifact.size} bytes`));
    if (artifact.kind === "image") {
      const image = node("img");
      image.alt = artifact.path;
      image.src = artifact.data_url || artifact.preview_url || "";
      side.append(image);
    } else if (artifact.kind === "text" && artifact.text !== undefined) {
      side.append(node("pre", artifact.text));
    } else {
      side.append(node("p", "Preview unavailable for this file format."));
    }
    if (artifact.download_url) {
      const download = node("a", "Download file", "text-button");
      download.href = artifact.download_url;
      download.setAttribute("download", "");
      side.append(download);
    }
    return side;
  }

  function artifactCard(artifact) {
    const card = node("section", undefined, "comparison-artifact-card");
    const heading = node("div", undefined, "comparison-artifact-heading");
    heading.append(node("h3", artifact.path), node("span", artifact.status, "comparison-status"));
    card.append(heading);
    const pair = node("div", undefined, "comparison-artifact-pair");
    pair.append(artifactSide("First run", artifact.left), artifactSide("Second run", artifact.right));
    card.append(pair);
    if (artifact.kind === "text") {
      card.append(textBlock("Text diff", artifact.diff || "No text changes."));
    }
    return card;
  }

  async function savePreference(comparisonId, field, value) {
    const updated = await request(`/api/result-comparisons/${encodeURIComponent(comparisonId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [field]: value }),
    });
    renderComparison(updated);
    await loadHistory();
  }

  function renderComparison(comparison) {
    comparisonView.replaceChildren();
    comparisonView.hidden = false;
    const heading = node("div", undefined, "comparison-view-heading");
    heading.append(node("h2", `${comparison.left.run_id} compared with ${comparison.right.run_id}`));
    const exportLink = node("a", "Download portable HTML", "text-button primary");
    exportLink.href = `/api/result-comparisons/${encodeURIComponent(comparison.id)}/export`;
    exportLink.setAttribute("download", "");
    heading.append(exportLink);
    comparisonView.append(heading);

    const runsRow = node("div", undefined, "comparison-run-pair");
    runsRow.append(runCard(comparison.left, comparison), runCard(comparison.right, comparison));
    comparisonView.append(runsRow);

    const preference = node("div", undefined, "comparison-preference");
    preference.append(node("label", "Preferred run"));
    const selector = node("select", undefined, "execution-select");
    for (const run of [comparison.left, comparison.right]) {
      const option = node("option", run.run_id);
      option.value = run.run_id;
      selector.append(option);
    }
    const unset = node("option", "No preference selected");
    unset.value = "";
    selector.prepend(unset);
    selector.value = comparison.preferred_run_id || "";
    selector.addEventListener("change", () => {
      savePreference(comparison.id, "preferred_run_id", selector.value || null)
        .catch((error) => message(`Could not save preference. ${error.message}`, true));
    });
    preference.append(selector);
    const notesLabel = node("label", "Your notes");
    const notes = node("textarea", undefined, "comparison-notes");
    notes.rows = 3;
    notes.value = comparison.notes || "";
    notes.addEventListener("blur", () => {
      savePreference(comparison.id, "notes", notes.value)
        .then(() => message("Notes saved.")).catch((error) => message(`Could not save notes. ${error.message}`, true));
    });
    preference.append(notesLabel, notes);
    comparisonView.append(preference);

    const files = node("section", undefined, "comparison-artifacts");
    files.append(node("h2", "Produced files"));
    if (comparison.artifacts.length) {
      for (const artifact of comparison.artifacts) files.append(artifactCard(artifact));
    } else {
      files.append(node("p", "No artifacts were recorded for these runs."));
    }
    comparisonView.append(files);
    comparisonSection.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function showComparison(id) {
    try {
      const comparison = await request(`/api/result-comparisons/${encodeURIComponent(id)}`);
      renderComparison(comparison);
      const url = new URL(window.location.href);
      url.searchParams.set("comparison_id", id);
      history.replaceState(null, "", url);
      message("");
    } catch (error) {
      message(`Could not open this comparison. ${error.message}`, true);
    }
  }

  async function loadHistory() {
    const payload = await request("/api/result-comparisons");
    comparisonHistory.replaceChildren();
    if (!payload.comparisons.length) {
      comparisonHistory.append(node("p", "Saved comparisons will appear here."));
      return;
    }
    for (const comparison of payload.comparisons) comparisonHistory.append(historyCard(comparison));
  }

  async function createComparison(leftId, rightId) {
    if (!leftId || !rightId || leftId === rightId) {
      message("Choose two different completed runs.", true);
      return;
    }
    try {
      const comparison = await request("/api/result-comparisons", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ left_run_id: leftId, right_run_id: rightId }),
      });
      await loadHistory();
      await showComparison(comparison.id);
    } catch (error) {
      message(`Could not compare these runs. ${error.message}`, true);
    }
  }

  comparisonSection.querySelector("#compare-selected").addEventListener("click", () => {
    void createComparison(leftPicker.value, rightPicker.value);
  });
  document.querySelector("#compare-current")?.addEventListener("click", (event) => {
    fillRunPicker(leftPicker, event.currentTarget.dataset.runId);
    rightPicker.focus();
    comparisonSection.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  void (async () => {
    try {
      const [runPayload] = await Promise.all([
        request("/api/result-comparisons/runs"),
        loadHistory(),
      ]);
      runs = runPayload.runs;
      const query = new URLSearchParams(window.location.search);
      const compareRunId = query.get("compare_run_id") || query.get("run_id");
      fillRunPicker(leftPicker, compareRunId);
      fillRunPicker(rightPicker, runs.find((run) => run.run_id !== leftPicker.value)?.run_id);
      const comparisonId = query.get("comparison_id");
      if (comparisonId) await showComparison(comparisonId);
    } catch (error) {
      message(`Could not load saved runs. ${error.message}`, true);
    }
  })();
}
