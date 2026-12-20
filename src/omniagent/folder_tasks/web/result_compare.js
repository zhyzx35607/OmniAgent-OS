const comparisonSection = document.querySelector("#saved-comparisons");

if (comparisonSection) {
  const leftPicker = comparisonSection.querySelector("#compare-left");
  const rightPicker = comparisonSection.querySelector("#compare-right");
  const compareButton = comparisonSection.querySelector("#compare-selected");
  const comparisonHistory = comparisonSection.querySelector("#comparison-history");
  const comparisonView = comparisonSection.querySelector("#comparison-view");
  const comparisonMessage = comparisonSection.querySelector("#comparison-message");
  const recipeHistory = document.querySelector("#recipe-history");
  const recipeCompareButton = document.querySelector("#recipe-compare-selected");
  const recipeCompareMessage = document.querySelector("#recipe-compare-message");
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
    if (!response.ok) {
      const detail = await response.text();
      let message = detail.trim();
      try {
        message = JSON.parse(detail).error || message;
      } catch {
        // Error bodies may also be plain text.
      }
      throw new Error(message || `请求失败（${response.status}）`);
    }
    return response.headers.get("content-type")?.includes("json") ? response.json() : {};
  }

  function localizedStatus(status) {
    const value = String(status || "unknown").toLowerCase();
    return ({
      completed: "已完成", complete: "已完成", succeeded: "已完成", success: "已完成",
      failed: "失败", error: "失败", unsuccessful: "失败", blocked: "已阻止",
      cancelled: "已取消", canceled: "已取消", paused: "已暂停", running: "运行中",
      pending: "排队中", queued: "排队中", retrying: "重试中", unknown: "状态未知",
    })[value] || value;
  }

  function message(value, error = false, target = comparisonMessage) {
    if (!target) return;
    target.textContent = value;
    target.classList.toggle("error", error);
    target.classList.toggle("success", !error && Boolean(value));
    target.hidden = !value;
  }

  function updateCompareButton() {
    if (compareButton) {
      compareButton.disabled = !leftPicker?.value || !rightPicker?.value || leftPicker.value === rightPicker.value;
    }
  }

  function fillRunPicker(select, selectedId) {
    if (!select) return;
    select.replaceChildren();
    const placeholder = node("option", "请选择运行记录");
    placeholder.value = "";
    select.append(placeholder);
    for (const run of runs) {
      const detail = [localizedStatus(run.status), formatCompletedAt(run.completed_at)];
      const elapsed = runElapsed(run);
      if (elapsed != null) detail.push(formatElapsed(elapsed));
      const option = node("option", `${run.run_id} · ${detail.join(" · ")}`);
      option.value = run.run_id;
      select.append(option);
    }
    select.value = runs.some((run) => run.run_id === selectedId) ? selectedId : "";
    updateCompareButton();
  }

  function formatElapsed(seconds) {
    if (!Number.isFinite(seconds)) return "未记录";
    if (seconds < 60) return `${seconds.toFixed(1)} 秒`;
    const minutes = Math.floor(seconds / 60);
    const remainder = Math.round(seconds % 60);
    return remainder ? `${minutes} 分 ${remainder} 秒` : `${minutes} 分钟`;
  }

  function runTimestamp(value) {
    if (value == null || (typeof value !== "number" && typeof value !== "string")) return null;
    if (typeof value === "string" && !value.trim()) return null;
    const seconds = Number(value);
    const timestamp = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(value);
    return Number.isFinite(new Date(timestamp).getTime()) ? timestamp : null;
  }

  function formatCompletedAt(value) {
    const timestamp = runTimestamp(value);
    if (timestamp == null) return "未记录完成时间";
    return new Date(timestamp).toLocaleString("zh-CN", {
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    });
  }

  function runElapsed(run) {
    const recorded = run.metrics?.elapsed_seconds;
    if (recorded != null && String(recorded).trim() && Number.isFinite(Number(recorded))) return Number(recorded);
    const start = runTimestamp(run.started_at);
    const end = runTimestamp(run.completed_at);
    return start != null && end != null ? Math.max(0, (end - start) / 1000) : null;
  }

  function runDetailUrl(run) {
    return run.detail_url || `/folder-tasks?run_id=${encodeURIComponent(run.run_id)}`;
  }

  function historyCard(comparison) {
    const card = node("div", undefined, "comparison-history-card");
    const summary = node(
      "span",
      `${comparison.left_run_id || comparison.left?.run_id} ↔ ${comparison.right_run_id || comparison.right?.run_id}`,
    );
    const status = comparison.preferred_run_id
      ? `优先采用 ${comparison.preferred_run_id}`
      : comparison.notes ? "已补充说明" : "打开比较";
    const open = node("button", status, "text-button");
    open.type = "button";
    open.addEventListener("click", () => showComparison(comparison.id));
    card.append(summary, open);
    return card;
  }

  function textBlock(title, value, empty = "没有记录。") {
    const section = node("section", undefined, "comparison-run-field");
    section.append(node("h4", title), node("pre", value || empty));
    return section;
  }

  function runCard(run, comparison, label) {
    const card = node("section", undefined, "comparison-run-card");
    const heading = node("div", undefined, "comparison-run-heading");
    heading.append(node("h3", `${label} · ${run.run_id}`), node("span", localizedStatus(run.status), "comparison-status"));
    const detail = node("a", "打开运行详情", "text-button");
    detail.href = runDetailUrl(run);
    heading.append(detail);
    card.append(heading);

    const completed = node("section", undefined, "comparison-run-field comparison-completed-at");
    completed.append(node("h4", "完成时间"), node("p", formatCompletedAt(run.completed_at)));
    card.append(completed);

    card.append(textBlock("工作流指令", run.instruction, "没有保存指令。"));
    card.append(textBlock("运行输出", run.summary, "没有生成文本输出。"));
    const inputs = node("section", undefined, "comparison-run-field");
    inputs.append(node("h4", `输入摘要（${(run.inputs || []).length} 项）`));
    for (const input of run.inputs || []) {
      inputs.append(node("strong", `${input.path || "输入文件"} · ${input.size ?? 0} 字节`));
      if (input.text !== undefined) inputs.append(node("pre", input.text));
      else inputs.append(node("p", input.missing ? "输入文件已不存在。" : "此格式无法预览输入内容。"));
    }
    if (!(run.inputs || []).length) inputs.append(node("p", "没有记录输入文件。"));
    card.append(inputs);

    const metrics = node("section", undefined, "comparison-run-field");
    metrics.append(node("h4", "执行耗时"));
    const elapsed = runElapsed(run);
    metrics.append(node("p", elapsed == null ? "未记录耗时。" : formatElapsed(elapsed)));
    const download = node("a", "下载本次运行结果", "text-button primary");
    download.href = run.download_url || `/api/runs/${encodeURIComponent(run.run_id)}/results.zip`;
    download.setAttribute("download", "");
    metrics.append(download);
    if (comparison.preferred_run_id === run.run_id) {
      metrics.append(node("span", "当前优先采用", "comparison-preferred"));
    }
    card.append(metrics);
    return card;
  }

  function artifactSide(label, artifact) {
    const side = node("section", undefined, "comparison-artifact-side");
    side.append(node("h4", label));
    if (!artifact) {
      side.append(node("p", "此运行没有该产物。"));
      return side;
    }
    if (artifact.missing) {
      side.append(node("p", "运行记录中有此产物，但文件已不存在。"));
      return side;
    }
    side.append(node("p", `${artifact.media_type || artifact.kind} · ${artifact.size ?? 0} 字节`));
    if (artifact.kind === "image") {
      const image = node("img");
      image.alt = artifact.path;
      image.src = artifact.data_url || artifact.preview_url || "";
      side.append(image);
    } else if (artifact.kind === "text" && artifact.text !== undefined) {
      side.append(node("pre", artifact.text));
    } else {
      side.append(node("p", "此文件格式无法在线预览。"));
    }
    if (artifact.download_url) {
      const download = node("a", "打开或下载产物", "text-button");
      download.href = artifact.download_url;
      download.setAttribute("download", "");
      side.append(download);
    }
    return side;
  }

  function artifactCard(artifact) {
    const card = node("section", undefined, "comparison-artifact-card");
    const heading = node("div", undefined, "comparison-artifact-heading");
    const status = ({ added: "新增", removed: "已移除", changed: "内容已变化", unchanged: "内容相同", missing: "文件缺失" })[artifact.status] || artifact.status;
    heading.append(node("h3", artifact.path), node("span", status, "comparison-status"));
    card.append(heading);
    const pair = node("div", undefined, "comparison-artifact-pair");
    pair.append(artifactSide("运行一", artifact.left), artifactSide("运行二", artifact.right));
    card.append(pair);
    if (artifact.kind === "text" && artifact.status !== "unchanged") {
      const difference = node("details", undefined, "comparison-run-field comparison-artifact-diff");
      difference.append(node("summary", "展开逐行差异"), node("pre", artifact.diff || "没有文本差异。"));
      card.append(difference);
    }
    return card;
  }

  function inputDifferences(comparison) {
    const section = node("section", undefined, "comparison-differences");
    section.append(node("h2", "输入差异"));
    const differences = comparison.input_diffs || [];
    const changed = differences.filter((item) => item.status !== "unchanged");
    if (!changed.length) {
      section.append(node("p", "两次运行的输入内容相同。"));
      return section;
    }
    const labels = { added: "新增", removed: "已移除", changed: "内容已变化", missing: "文件缺失" };
    for (const item of changed) {
      const row = node("section", undefined, "comparison-difference");
      row.append(node("div", undefined, "comparison-difference-heading"));
      const heading = row.firstChild;
      heading.append(node("h3", item.path), node("span", labels[item.status] || item.status, "comparison-status"));
      if (item.diff) {
        row.append(node("pre", item.diff, "comparison-diff"));
      } else {
        const detail = item.kind === "binary"
          ? "二进制输入内容不同，无法显示文本差异。"
          : "此输入已新增、移除或缺失。";
        row.append(node("p", detail));
      }
      section.append(row);
    }
    return section;
  }

  function outputDifferences(comparison) {
    const section = node("section", undefined, "comparison-differences");
    section.append(node("h2", "输出差异"));
    const hasOutput = [comparison.left, comparison.right].some((run) => String(run.summary || "").trim());
    if (!hasOutput) {
      section.append(node("p", "两次运行都没有可比较的文本输出。"));
    } else if (comparison.summary_status === "unchanged") {
      section.append(node("p", "两次运行的文本输出相同。"));
    } else if (comparison.summary_diff) {
      section.append(node("pre", comparison.summary_diff, "comparison-diff"));
    } else {
      section.append(node("p", "两次运行的文本输出不同。"));
    }
    return section;
  }

  function compareSummary(comparison) {
    const left = comparison.left;
    const right = comparison.right;
    const sameInputs = (comparison.input_diffs || []).every((item) => item.status === "unchanged");
    const sameStatus = left.status === right.status;
    const leftElapsed = runElapsed(left);
    const rightElapsed = runElapsed(right);
    const sameElapsed = leftElapsed === rightElapsed || (leftElapsed == null && rightElapsed == null);
    const sameOutput = comparison.summary_status
      ? comparison.summary_status === "unchanged"
      : (left.summary || "") === (right.summary || "");
    const hasOutput = [left, right].some((run) => String(run.summary || "").trim());
    const grid = node("div", undefined, "comparison-delta-grid");
    const items = [
      ["输入", sameInputs ? "输入内容相同" : "输入内容不同", !sameInputs],
      ["状态", `${localizedStatus(left.status)}${sameStatus ? " · 相同" : ` → ${localizedStatus(right.status)}`}`, !sameStatus],
      ["耗时", leftElapsed == null && rightElapsed == null ? "未记录" : `${leftElapsed == null ? "未记录" : formatElapsed(leftElapsed)} → ${rightElapsed == null ? "未记录" : formatElapsed(rightElapsed)}`, !sameElapsed],
      ["输出", !hasOutput ? "均无文本输出" : sameOutput ? "输出内容相同" : "输出内容不同", hasOutput && !sameOutput],
    ];
    for (const [title, value, changed] of items) {
      const item = node("div", undefined, "comparison-delta");
      item.classList.toggle("changed", changed);
      item.append(node("span", title), node("strong", value));
      grid.append(item);
    }
    return grid;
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
    heading.append(node("h2", `${comparison.left.run_id} 与 ${comparison.right.run_id}`));
    const exportLink = node("a", "下载比较报告", "text-button primary");
    exportLink.href = `/api/result-comparisons/${encodeURIComponent(comparison.id)}/export`;
    exportLink.setAttribute("download", "");
    heading.append(exportLink);
    comparisonView.append(
      heading,
      compareSummary(comparison),
      inputDifferences(comparison),
      outputDifferences(comparison),
    );

    const runsRow = node("div", undefined, "comparison-run-pair");
    runsRow.append(runCard(comparison.left, comparison, "运行一"), runCard(comparison.right, comparison, "运行二"));
    comparisonView.append(
      node("p", "左右分别为运行一和运行二；完成时间按本地时区显示，输入和输出来自各自保存的运行记录。", "field-hint"),
      runsRow,
    );

    const preference = node("div", undefined, "comparison-preference");
    const preferredLabel = node("label", "优先采用的运行");
    const selector = node("select", undefined, "execution-select");
    for (const run of [comparison.left, comparison.right]) {
      const option = node("option", run.run_id);
      option.value = run.run_id;
      selector.append(option);
    }
    const unset = node("option", "不指定");
    unset.value = "";
    selector.prepend(unset);
    selector.value = comparison.preferred_run_id || "";
    selector.addEventListener("change", () => {
      savePreference(comparison.id, "preferred_run_id", selector.value || null)
        .catch((error) => message(`无法保存优先选择。${error.message}`, true));
    });
    preferredLabel.append(selector);
    preference.append(preferredLabel);
    const notesLabel = node("label", "比较说明");
    const notes = node("textarea", undefined, "comparison-notes");
    notes.rows = 3;
    notes.value = comparison.notes || "";
    notes.setAttribute("aria-label", "比较说明");
    notes.addEventListener("blur", () => {
      savePreference(comparison.id, "notes", notes.value)
        .then(() => message("比较说明已保存。"))
        .catch((error) => message(`无法保存比较说明。${error.message}`, true));
    });
    notesLabel.append(notes);
    preference.append(notesLabel);
    comparisonView.append(preference);

    const files = node("section", undefined, "comparison-artifacts");
    files.append(node("h2", `产物差异（${(comparison.artifacts || []).length} 项）`));
    if ((comparison.artifacts || []).length) {
      for (const artifact of comparison.artifacts) files.append(artifactCard(artifact));
    } else {
      files.append(node("p", "两次运行都没有登记产物。"));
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
      message(`无法打开比较结果。${error.message}`, true);
    }
  }

  async function loadHistory() {
    const payload = await request("/api/result-comparisons");
    comparisonHistory.replaceChildren();
    if (!payload.comparisons?.length) {
      comparisonHistory.append(node("p", "保存的比较结果会显示在这里。"));
      return;
    }
    for (const comparison of payload.comparisons) comparisonHistory.append(historyCard(comparison));
  }

  async function createComparison(leftId, rightId, target = comparisonMessage) {
    if (!leftId || !rightId || leftId === rightId) {
      message("请选择两次不同的工作流运行。", true, target);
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
      message("比较结果已生成。", false, target);
    } catch (error) {
      message(`无法比较这两次运行。${error.message}`, true, target);
    }
  }

  compareButton?.addEventListener("click", () => {
    void createComparison(leftPicker.value, rightPicker.value);
  });
  leftPicker?.addEventListener("change", updateCompareButton);
  rightPicker?.addEventListener("change", updateCompareButton);

  document.querySelector("#compare-current")?.addEventListener("click", (event) => {
    fillRunPicker(leftPicker, event.currentTarget.dataset.runId);
    rightPicker?.focus();
    comparisonSection.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  if (recipeHistory && recipeCompareButton) {
    recipeHistory.addEventListener("change", (event) => {
      if (!event.target.matches("input[data-compare-run]")) return;
      const selected = recipeHistory.querySelectorAll("input[data-compare-run]:checked");
      recipeCompareButton.disabled = selected.length !== 2;
      if (selected.length > 2) {
        event.target.checked = false;
        recipeCompareButton.disabled = false;
        message("最多选择两次运行进行比较。", false, recipeCompareMessage);
      } else {
        message(selected.length === 2 ? "已选择两次运行，可以开始比较。" : "", false, recipeCompareMessage);
      }
    });
    recipeCompareButton.addEventListener("click", () => {
      const selected = [...recipeHistory.querySelectorAll("input[data-compare-run]:checked")];
      if (selected.length !== 2) {
        message("请选择两次不同的工作流运行。", true, recipeCompareMessage);
        return;
      }
      void createComparison(selected[0].dataset.compareRun, selected[1].dataset.compareRun, recipeCompareMessage);
    });
  }

  void (async () => {
    try {
      const [runPayload] = await Promise.all([
        request("/api/result-comparisons/runs"),
        loadHistory(),
      ]);
      runs = runPayload.runs || [];
      const query = new URLSearchParams(window.location.search);
      const requestedLeft = query.get("compare_run_id") || query.get("run_id");
      const leftId = runs.some((run) => run.run_id === requestedLeft) ? requestedLeft : runs[0]?.run_id;
      const rightId = runs.find((run) => run.run_id !== leftId)?.run_id;
      fillRunPicker(leftPicker, leftId);
      fillRunPicker(rightPicker, rightId);
      updateCompareButton();
      const comparisonId = query.get("comparison_id");
      if (comparisonId) await showComparison(comparisonId);
    } catch (error) {
      message(`无法加载运行记录。${error.message}`, true);
    }
  })();
}
