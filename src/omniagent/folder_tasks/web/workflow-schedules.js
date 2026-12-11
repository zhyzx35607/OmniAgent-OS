const workflowSelect = document.querySelector("#schedule-workflow");
const frequencySelect = document.querySelector("#schedule-frequency");
const frequencyHint = document.querySelector("#schedule-frequency-hint");
const atInput = document.querySelector("#schedule-at");
const atLabel = document.querySelector("#schedule-at-label");
const timezoneInput = document.querySelector("#schedule-timezone");
const providerSelect = document.querySelector("#schedule-provider");
const fieldsContainer = document.querySelector("#schedule-fields");
const scheduleForm = document.querySelector("#schedule-form");
const formTitle = document.querySelector("#schedule-form-title");
const submitButton = document.querySelector("#schedule-submit");
const cancelButton = document.querySelector("#schedule-cancel");
const message = document.querySelector("#schedule-message");
const scheduleList = document.querySelector("#schedule-list");
const emptyState = document.querySelector("#schedule-empty");
const runList = document.querySelector("#workflow-runs-list");
const runEmptyState = document.querySelector("#workflow-runs-empty");
const runMessage = document.querySelector("#workflow-runs-message");

const state = {
  workflows: [], schedules: [], runs: [], editing: null, busy: false, runsBusy: false,
  runningScheduleIds: new Set(),
};
const frequencyNames = { once: "一次", daily: "每天", weekly: "每周" };
const frequencyHints = {
  once: "按运行时间执行一次。",
  daily: "按运行时间对应的时区，每天执行一次。",
  weekly: "按运行时间对应的星期和时区，每周执行一次。",
};
const runStatusNames = {
  completed: "已完成", succeeded: "已完成", failed: "失败", running: "运行中",
  queued: "排队中", pending: "排队中", paused: "已暂停", cancelled: "已取消", canceled: "已取消",
  missed: "已跳过",
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "请求未完成。");
  return payload;
}

function showMessage(text, kind = "info") {
  message.textContent = text;
  message.className = `message schedule-message ${kind}`;
  message.hidden = !text;
}

function localDateTime(value, timezone = Intl.DateTimeFormat().resolvedOptions().timeZone) {
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/.test(value)) {
    return value.slice(0, 16);
  }
  const date = value ? new Date(value) : new Date(Date.now() + 5 * 60_000);
  date.setSeconds(0, 0);
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone || "UTC",
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}`;
}

function renderWorkflowOptions() {
  workflowSelect.replaceChildren();
  if (!state.workflows.length) {
    workflowSelect.append(element("option", "", "暂无已保存的工作流"));
    workflowSelect.disabled = true;
    fieldsContainer.replaceChildren(element("p", "field-hint", "先在文件任务页面保存一个任务模板。"));
    submitButton.disabled = true;
    return;
  }
  workflowSelect.disabled = false;
  submitButton.disabled = false;
  for (const workflow of state.workflows) {
    const option = element("option", "", workflow.name);
    option.value = workflow.id;
    workflowSelect.append(option);
  }
  renderFields();
}

function renderFields(values = {}) {
  const workflow = state.workflows.find((item) => item.id === workflowSelect.value);
  fieldsContainer.replaceChildren();
  if (!workflow) return;
  const heading = element("h3", "schedule-input-heading", "保存的工作流输入");
  fieldsContainer.append(heading);
  for (const field of workflow.fields || []) {
    const label = element("label", "field-label", field.label || field.name);
    label.htmlFor = `schedule-value-${field.name}`;
    const input = element("textarea", "schedule-input schedule-value");
    input.id = label.htmlFor;
    input.name = field.name;
    input.rows = field.kind === "attachment" ? 8 : 3;
    input.required = Boolean(field.required);
    input.placeholder = field.kind === "attachment" ? "粘贴要定时处理的文本文件内容" : "输入此工作流要使用的内容";
    input.value = values[field.name] ?? field.default ?? "";
    label.append(input);
    fieldsContainer.append(label);
  }
}

function collectValues() {
  return Object.fromEntries(
    [...fieldsContainer.querySelectorAll(".schedule-value")].map((input) => [input.name, input.value]),
  );
}

function formatDate(value, timezone) {
  if (!value) return "未安排";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      year: "numeric", month: "2-digit", day: "2-digit", weekday: "short",
      hour: "2-digit", minute: "2-digit", timeZone: timezone,
    }).format(date);
  } catch {
    return value;
  }
}

function plannedTimes(schedule) {
  if (Array.isArray(schedule.next_runs) && schedule.next_runs.length) {
    return schedule.next_runs.map((item) => typeof item === "string"
      ? item
      : item.next_run_at || item.at || item.run_at || item.planned_at);
  }
  return schedule.next_run_at ? [schedule.next_run_at] : [];
}

function artifactUrl(schedule, run) {
  if (run.output_url || run.artifact_url || run.result_url) {
    return run.output_url || run.artifact_url || run.result_url;
  }
  if (run.run_id && schedule.workflow_id) {
    return `/api/task-recipes/${encodeURIComponent(schedule.workflow_id)}/runs/${encodeURIComponent(run.run_id)}/artifact`;
  }
  return null;
}

function displayRunInput(value) {
  if (value === "") return "（空）";
  if (value === null) return "null";
  if (typeof value === "object") return JSON.stringify(value, null, 2);
  return String(value);
}

function addRunInputs(card, inputs) {
  if (!inputs || typeof inputs !== "object" || Array.isArray(inputs)) return;
  const entries = Object.entries(inputs);
  if (!entries.length) return;

  const details = element("details", "workflow-run-inputs");
  details.append(element("summary", "", "本次实际输入"));
  const list = element("dl", "workflow-run-input-list");
  for (const [name, value] of entries) {
    list.append(element("dt", "", name));
    list.append(element("dd", "", displayRunInput(value)));
  }
  details.append(list);
  card.append(details);
}

function addRecentResult(card, schedule) {
  const history = Array.isArray(schedule.history) ? schedule.history : [];
  const latest = history.find((item) => item.run_id === schedule.last_run_id) || history[0];
  const runId = schedule.last_run_id || latest?.run_id;
  const run = state.runs.find((item) => item.run_id === runId);
  const status = String(run?.status || latest?.status || schedule.last_run_status || "").toLowerCase();
  if (!status && !runId) return;

  const block = element("div", "schedule-result");
  block.append(element("h3", "schedule-subheading", "最近结果"));
  const timestamp = run?.finished_at || latest?.finished_at || schedule.last_run_at;
  const statusName = runStatusNames[status] || status || "状态未知";
  const summary = timestamp
    ? `${statusName} · ${formatDate(timestamp, schedule.timezone)}`
    : statusName;
  block.append(element("p", "schedule-result-summary", summary));

  const output = run?.output;
  if (output !== undefined && output !== null && output !== "") {
    const details = element("details", "workflow-run-inputs");
    details.append(element("summary", "", "查看执行结果"));
    const outputText = typeof output === "string" ? output : JSON.stringify(output, null, 2);
    details.append(element("pre", "workflow-run-output", outputText));
    block.append(details);
  } else if (run?.error || latest?.error) {
    block.append(element("p", "schedule-history-error", `执行错误：${run?.error || latest.error}`));
  }

  if (runId) {
    const link = element("a", "schedule-artifact-link", "查看运行详情");
    link.href = `/folder-tasks?run_id=${encodeURIComponent(runId)}`;
    block.append(link);
  }
  card.append(block);
}

function addHistory(card, schedule) {
  const history = Array.isArray(schedule.history) ? schedule.history : [];
  if (!history.length) return;
  const block = element("div", "schedule-history");
  block.append(element("h3", "schedule-subheading", "历次运行成果"));
  const list = element("ul", "schedule-history-list");
  for (const run of [...history].reverse()) {
    const row = element("li", "");
    const status = String(run.status || "unknown").toLowerCase();
    row.append(element("span", "schedule-run-status", runStatusNames[status] || run.status || "状态未知"));
    if (run.trigger) {
      row.append(element(
        "span",
        "schedule-history-time",
        run.trigger === "manual" ? "触发来源：立即运行" : "触发来源：定时计划",
      ));
    }
    if (run.planned_at) {
      row.append(element("span", "schedule-history-time", `计划时间：${formatDate(run.planned_at, schedule.timezone)}`));
    }
    if (run.finished_at) {
      row.append(element("span", "schedule-history-time", `完成时间：${formatDate(run.finished_at, schedule.timezone)}`));
    }
    if (run.run_id) row.append(element("code", "schedule-run-id", run.run_id));
    if (run.run_id) {
      const view = element("a", "schedule-artifact-link", "查看运行详情");
      view.href = `/folder-tasks?run_id=${encodeURIComponent(run.run_id)}`;
      row.append(view);
    }
    const link = artifactUrl(schedule, run);
    if (link && ["completed", "succeeded"].includes(status)) {
      const anchor = element("a", "schedule-artifact-link", "下载成果");
      anchor.href = link;
      anchor.download = "";
      row.append(anchor);
    }
    if (run.error) row.append(element("span", "schedule-history-error", run.error));
    list.append(row);
  }
  block.append(list);
  card.append(block);
}

function renderRuns() {
  runList.replaceChildren();
  runEmptyState.hidden = state.runs.length > 0;
  for (const run of state.runs) {
    const card = element("article", "workflow-run-card card");
    const heading = element("div", "workflow-run-heading");
    const title = element("div", "");
    title.append(element("h3", "schedule-title", run.workflow_name || run.schedule_name || "工作流运行"));
    const scheduled = Boolean(run.schedule_id || run.schedule_name || run.planned_at);
    const trigger = run.trigger === "manual"
      ? "立即运行"
      : run.trigger === "scheduled" ? "定时触发" : scheduled ? "定时计划运行" : "手动运行";
    const source = scheduled && run.schedule_name
      ? `${trigger} · ${run.schedule_name}`
      : trigger;
    title.append(element("p", "schedule-meta", source));
    heading.append(title);

    const status = String(run.status || "unknown").toLowerCase();
    const statusClass = ["completed", "succeeded"].includes(status)
      ? "completed"
      : status === "failed" ? "failed" : "active";
    heading.append(element(
      "span",
      `workflow-run-status ${statusClass}`,
      runStatusNames[status] || run.status || "状态未知",
    ));
    card.append(heading);

    const metadata = element("div", "workflow-run-metadata");
    metadata.append(element("span", "", `执行时间：${formatDate(run.started_at || run.created_at || run.planned_at)}`));
    if (run.planned_at) metadata.append(element("span", "", `计划时间：${formatDate(run.planned_at)}`));
    if (run.finished_at) metadata.append(element("span", "", `完成时间：${formatDate(run.finished_at)}`));
    metadata.append(element("code", "schedule-run-id", run.run_id || ""));
    card.append(metadata);
    addRunInputs(card, run.inputs);

    if (run.output) {
      const details = element("details", "workflow-run-inputs");
      details.append(element("summary", "", "查看执行结果"));
      const output = typeof run.output === "string" ? run.output : JSON.stringify(run.output, null, 2);
      details.append(element("pre", "workflow-run-output", output));
      card.append(details);
    } else if (run.error) {
      card.append(element("p", "workflow-run-error", `执行错误：${run.error}`));
    }

    const actions = element("div", "workflow-run-actions");
    if (run.run_id) {
      const view = element("a", "text-button", "查看运行详情");
      view.href = run.detail_url || `/folder-tasks?run_id=${encodeURIComponent(run.run_id)}`;
      actions.append(view);
    }
    const resultUrl = run.result_url || run.artifact_url || run.output_url;
    if (resultUrl && ["completed", "succeeded"].includes(status)) {
      const download = element("a", "text-button", "下载成果");
      download.href = resultUrl;
      actions.append(download);
    }
    if (actions.childElementCount) card.append(actions);
    runList.append(card);
  }
}

async function loadRuns() {
  if (state.runsBusy) return;
  state.runsBusy = true;
  const refreshButton = document.querySelector("#workflow-runs-refresh");
  refreshButton.disabled = true;
  runMessage.hidden = true;
  try {
    const payload = await request("/api/runs");
    state.runs = payload.runs || [];
    renderRuns();
    renderSchedules();
  } catch (error) {
    runMessage.textContent = error.message;
    runMessage.className = "message error";
    runMessage.hidden = false;
    if (!state.runs.length) runEmptyState.hidden = true;
  } finally {
    state.runsBusy = false;
    refreshButton.disabled = false;
  }
}

function button(label, className, action) {
  const control = element("button", className, label);
  control.type = "button";
  control.addEventListener("click", action);
  return control;
}

function updateFrequencyHint() {
  frequencyHint.textContent = frequencyHints[frequencySelect.value] || "";
}

function renderSchedules() {
  scheduleList.replaceChildren();
  emptyState.hidden = state.schedules.length > 0;
  for (const schedule of state.schedules) {
    const card = element("article", "schedule-card card");
    const header = element("div", "schedule-card-heading");
    const title = element("div", "");
    title.append(element("h3", "schedule-title", schedule.workflow_name || schedule.workflow_id));
    title.append(element("p", "schedule-meta", `${frequencyNames[schedule.frequency] || schedule.frequency} · ${schedule.timezone}`));
    header.append(title);
    const finished = !schedule.enabled && !schedule.next_run_at;
    const stateLabel = schedule.enabled
      ? "运行中"
      : finished && schedule.last_run_status === "completed"
        ? "已完成"
        : finished && schedule.last_run_status === "missed"
          ? "已错过"
          : finished && schedule.last_run_status === "failed"
            ? "失败"
          : "已暂停";
    header.append(element("span", schedule.enabled ? "schedule-state enabled" : "schedule-state paused", stateLabel));
    card.append(header);

    const times = plannedTimes(schedule);
    const nextBlock = element("div", "schedule-next");
    nextBlock.append(element("h3", "schedule-subheading", "接下来三次运行"));
    const timeList = element("ol", "schedule-times");
    if (!times.length) timeList.append(element("li", "", "暂无计划时间"));
    for (const value of times) {
      timeList.append(element("li", "", formatDate(value, schedule.timezone)));
    }
    nextBlock.append(timeList);
    card.append(nextBlock);

    if (schedule.missed_count) {
      const missed = `已错过 ${schedule.missed_count} 次运行`;
      const detail = schedule.last_missed_at ? `，最近一次为 ${formatDate(schedule.last_missed_at, schedule.timezone)}` : "";
      card.append(element("p", "schedule-missed", `${missed}${detail}。已跳过这些时间，不会补跑错过的运行。`));
    }
    addRecentResult(card, schedule);

    const actions = element("div", "schedule-card-actions");
    actions.append(button("修改", "text-button", () => editSchedule(schedule)));
    const runNow = button("立即运行", "text-button", () => runScheduleNow(schedule));
    runNow.disabled = state.runningScheduleIds.has(schedule.id);
    actions.append(runNow);
    if (!finished) {
      actions.append(button(schedule.enabled ? "暂停" : "恢复", "text-button", () => toggleSchedule(schedule)));
    }
    actions.append(button("删除", "text-button schedule-delete", () => deleteSchedule(schedule)));
    card.append(actions);
    addHistory(card, schedule);
    scheduleList.append(card);
  }
}

async function loadSchedules() {
  try {
    const payload = await request("/api/workflow-schedules");
    state.schedules = payload.schedules || [];
    state.workflows = payload.workflows || [];
    renderWorkflowOptions();
    renderSchedules();
  } catch (error) {
    showMessage(error.message, "error");
  }
}

function editSchedule(schedule) {
  state.editing = schedule.id;
  workflowSelect.value = schedule.workflow_id;
  workflowSelect.disabled = true;
  renderFields(schedule.values || {});
  frequencySelect.value = schedule.frequency;
  updateFrequencyHint();
  timezoneInput.value = schedule.timezone;
  atInput.value = localDateTime(schedule.next_run_at, schedule.timezone);
  atLabel.textContent = "下次运行时间";
  providerSelect.value = schedule.provider || "";
  formTitle.textContent = "修改定时任务";
  submitButton.textContent = "保存修改";
  cancelButton.hidden = false;
  scheduleForm.scrollIntoView({ behavior: "smooth", block: "start" });
}

function resetForm() {
  state.editing = null;
  workflowSelect.disabled = false;
  scheduleForm.reset();
  timezoneInput.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  atInput.value = localDateTime();
  atLabel.textContent = "首次运行时间";
  formTitle.textContent = "新建定时任务";
  submitButton.textContent = "创建定时任务";
  cancelButton.hidden = true;
  renderFields();
}

async function toggleSchedule(schedule) {
  const action = schedule.enabled ? "pause" : "resume";
  try {
    await request(`/api/workflow-schedules/${encodeURIComponent(schedule.id)}/${action}`, {
      method: "POST", body: "{}",
    });
    await loadSchedules();
    showMessage(schedule.enabled ? "定时任务已暂停。" : "定时任务已恢复。", "success");
  } catch (error) {
    showMessage(error.message, "error");
  }
}

async function runScheduleNow(schedule) {
  if (state.runningScheduleIds.has(schedule.id)) return;
  state.runningScheduleIds.add(schedule.id);
  renderSchedules();
  try {
    const result = await request(`/api/workflow-schedules/${encodeURIComponent(schedule.id)}/run`, {
      method: "POST", body: "{}",
    });
    await Promise.all([loadSchedules(), loadRuns()]);
    const runId = result.run_id ? `（${result.run_id}）` : "";
    showMessage(`已启动立即运行${runId}，可在运行记录中查看进度和结果。`, "success");
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    state.runningScheduleIds.delete(schedule.id);
    renderSchedules();
  }
}

async function deleteSchedule(schedule) {
  if (!window.confirm(`删除“${schedule.workflow_name || schedule.workflow_id}”的定时任务？`)) return;
  try {
    await request(`/api/workflow-schedules/${encodeURIComponent(schedule.id)}`, { method: "DELETE" });
    await loadSchedules();
    showMessage("定时任务已删除。", "success");
  } catch (error) {
    showMessage(error.message, "error");
  }
}

scheduleForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  state.busy = true;
  submitButton.disabled = true;
  const body = {
    workflow_id: workflowSelect.value,
    values: collectValues(),
    frequency: frequencySelect.value,
    timezone: timezoneInput.value.trim(),
    start_at: atInput.value,
    provider: providerSelect.value || null,
  };
  try {
    if (state.editing) {
      delete body.workflow_id;
      await request(`/api/workflow-schedules/${encodeURIComponent(state.editing)}`, {
        method: "PATCH", body: JSON.stringify(body),
      });
      showMessage("定时任务已更新。", "success");
    } else {
      await request("/api/workflow-schedules", { method: "POST", body: JSON.stringify(body) });
      showMessage("定时任务已创建。", "success");
    }
    resetForm();
    await loadSchedules();
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    state.busy = false;
    submitButton.disabled = false;
  }
});

workflowSelect.addEventListener("change", () => renderFields());
frequencySelect.addEventListener("change", updateFrequencyHint);
cancelButton.addEventListener("click", resetForm);
document.querySelector("#schedule-refresh").addEventListener("click", loadSchedules);
document.querySelector("#workflow-runs-refresh").addEventListener("click", loadRuns);

timezoneInput.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
atInput.value = localDateTime();
updateFrequencyHint();
loadSchedules();
loadRuns();
