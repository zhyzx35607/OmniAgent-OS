const runsView = document.querySelector("#runs-view");
const runView = document.querySelector("#run-view");
const runsList = document.querySelector("#runs-list");
const runsEmpty = document.querySelector("#runs-empty");
const runsMessage = document.querySelector("#runs-message");
const runsStatusFilter = document.querySelector("#runs-status-filter");
const runsWorkflowFilter = document.querySelector("#runs-workflow-filter");
const runsWorkflowId = document.querySelector("#runs-workflow-id");
const runsClearWorkflow = document.querySelector("#runs-clear-workflow");
const runTitle = document.querySelector("#run-title");
const runSubtitle = document.querySelector("#run-subtitle");
const runLineage = document.querySelector("#run-lineage");
const runStatus = document.querySelector("#run-status");
const runSummary = document.querySelector("#run-summary");
const runProgressSummary = document.querySelector("#run-progress-summary");
const runConditionPanel = document.querySelector("#run-condition-panel");
const runConditionResults = document.querySelector("#run-condition-results");
const runSelectedBranches = document.querySelector("#run-selected-branches");
const runResultLink = document.querySelector("#run-result-link");
const runReportMarkdownLink = document.querySelector("#run-report-markdown");
const runReportHtmlLink = document.querySelector("#run-report-html");
const runSteps = document.querySelector("#run-steps");
const runMessage = document.querySelector("#run-message");
const humanInputPanel = document.querySelector("#human-input-panel");
const humanInputStatus = document.querySelector("#human-input-status");
const humanInputPrompt = document.querySelector("#human-input-prompt");
const humanInputForm = document.querySelector("#human-input-form");
const humanInputText = document.querySelector("#human-input-text");
const humanInputMessage = document.querySelector("#human-input-message");
const humanInputSubmit = document.querySelector("#human-input-submit");
const resumePanel = document.querySelector("#resume-panel");
const resumeForm = document.querySelector("#resume-form");
const resumeStep = document.querySelector("#resume-step");
const resumeInputOverride = document.querySelector("#resume-input-override");
const resumeMessage = document.querySelector("#resume-message");
const resumeSubmit = document.querySelector("#resume-submit");
const approvalPanel = document.querySelector("#approval-panel");
const approvalStatus = document.querySelector("#approval-status");
const approvalPrompt = document.querySelector("#approval-prompt");
const approvalResult = document.querySelector("#approval-result");
const approvalComments = document.querySelector("#approval-comments");
const approvalComment = document.querySelector("#approval-comment");
const approvalMessage = document.querySelector("#approval-message");
const approvalButtons = [
  document.querySelector("#approval-record"),
  document.querySelector("#approval-approve"),
  document.querySelector("#approval-reject"),
];
const savePanel = document.querySelector("#save-panel");
const saveForm = document.querySelector("#save-form");
const saveName = document.querySelector("#workflow-name");
const saveDescription = document.querySelector("#workflow-description");
const variableFields = document.querySelector("#variable-fields");
const saveMessage = document.querySelector("#save-message");
const saveSubmit = document.querySelector("#save-submit");

const statusNames = {
  succeeded: "已完成",
  failed: "失败",
  running: "运行中",
  timed_out: "已超时",
  pending: "等待执行",
  queued: "等待执行",
  skipped: "已跳过",
  cancelled: "已取消",
  awaiting_approval: "等待人工确认",
  awaiting_input: "等待填写",
  rejected: "已拒绝",
};
const approvalStatusNames = { pending: "等待确认", approved: "已确认", rejected: "已拒绝" };
let currentRun = null;
let currentRunId = null;
let progressTimer = null;
let progressLoading = false;
let humanInputSubmitting = false;
let resumeSubmitting = false;
let historyWorkflowId = "";

function el(tag, className, text) {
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

function message(node, text, kind = "info") {
  node.textContent = text;
  node.className = `message rt-message ${kind}`;
  node.hidden = !text;
}

function statusName(status) {
  return statusNames[String(status || "").toLowerCase()] || status || "状态未知";
}

function historyQuery(includeWorkflow = true) {
  const params = new URLSearchParams();
  if (includeWorkflow && historyWorkflowId) params.set("workflow_id", historyWorkflowId);
  if (runsStatusFilter.value) params.set("status", runsStatusFilter.value);
  return params.toString();
}

function historyHref(path = "/run-replay", includeWorkflow = true) {
  const query = historyQuery(includeWorkflow);
  return query ? `${path}?${query}` : path;
}

function runDetailHref(runId) {
  return historyHref(`/run-replay/${encodeURIComponent(runId)}`);
}

function updateHistoryLinks() {
  document.querySelectorAll("[data-runs-link]").forEach((link) => {
    link.href = historyHref();
  });
  if (runsClearWorkflow) runsClearWorkflow.href = historyHref("/run-replay", false);
}

function formatRunDate(value) {
  if (typeof value !== "string" && typeof value !== "number") return "";
  const timestamp = typeof value === "number" && value < 1e12 ? value * 1000 : value;
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function summaryText(value, limit = 240) {
  if (value === undefined || value === null || value === "") return "暂无摘要";
  const text = typeof value === "string" ? value : formatJson(value);
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

function workflowIdForRun(run) {
  return run.workflow_id || run.workflow?.id || "";
}

function relationshipRunId(value) {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") return value.run_id || value.id || "";
  return "";
}

function runRelationships(run) {
  const linked = run.linked_runs && typeof run.linked_runs === "object" ? run.linked_runs : {};
  const sourceRunId = relationshipRunId(run.source_run_id || linked.source_run_id);
  const replayValues = Array.isArray(run.replay_run_ids)
    ? run.replay_run_ids
    : Array.isArray(linked.replay_run_ids) ? linked.replay_run_ids : [];
  const replayRunIds = [...new Set(replayValues.map(relationshipRunId).filter(Boolean))]
    .filter((runId) => runId !== run.run_id);
  return { sourceRunId, replayRunIds };
}

function renderRunLineage(container, run) {
  container.replaceChildren();
  const { sourceRunId, replayRunIds } = runRelationships(run);
  if (sourceRunId && sourceRunId !== run.run_id) {
    const source = el("span");
    source.append(document.createTextNode("来源运行："));
    const link = el("a", "", sourceRunId);
    link.href = runDetailHref(sourceRunId);
    source.append(link);
    container.append(source);
  }
  if (replayRunIds.length) {
    const replays = el("span");
    replays.append(document.createTextNode("重放运行："));
    replayRunIds.forEach((runId, index) => {
      if (index) replays.append(document.createTextNode("、"));
      const link = el("a", "", runId);
      link.href = runDetailHref(runId);
      replays.append(link);
    });
    container.append(replays);
  }
}

function workflowTasks(run) {
  const tasks = run.workflow?.tasks;
  return Array.isArray(tasks) ? tasks : [];
}

function stepMap(run) {
  if (Array.isArray(run.steps)) {
    return new Map(run.steps.map((step) => [step.step_id, step]));
  }
  if (run.steps && typeof run.steps === "object") {
    return new Map(Object.entries(run.steps).map(([stepId, step]) => [stepId, { step_id: stepId, ...step }]));
  }
  return new Map();
}

function formatJson(value) {
  if (value === undefined) return "未设置";
  try { return JSON.stringify(value, null, 2); } catch { return String(value); }
}

function formatOutput(value) {
  if (value === undefined) return "尚未产生输出";
  if (typeof value === "string") return value;
  return formatJson(value);
}

function isTerminal(status) {
  return ["succeeded", "failed", "timed_out", "rejected", "cancelled"].includes(status);
}

function renderRuns(items) {
  runsList.replaceChildren();
  runsEmpty.hidden = items.length > 0;
  for (const run of items) {
    const card = el("article", "card rt-card");
    const heading = el("div", "rt-card-heading");
    const copy = el("div");
    copy.append(el("h2", "", run.workflow?.name || run.name || "运行记录"));
    const runId = el("code", "rt-run-id", run.run_id || "");
    copy.append(runId);
    heading.append(copy);
    const link = el("a", "primary-button", run.status === "awaiting_input" ? "填写并继续" : "查看运行详情");
    link.href = runDetailHref(run.run_id);
    heading.append(link);
    card.append(heading);
    const meta = el("div", "rt-meta");
    meta.append(el("span", "", `状态：${statusName(run.status)}`));
    meta.append(el("span", "", `类型：${run.kind === "original" ? "原始运行" : "重放运行"}`));
    if (Array.isArray(run.executed_steps)) meta.append(el("span", "", `执行步骤：${run.executed_steps.length}`));
    card.append(meta);
    card.append(el("p", "rt-copy", `开始时间：${formatRunDate(run.started_at) || "未知"}`));
    card.append(el("p", "rt-copy", `输入摘要：${summaryText(run.input_summary)}`));
    card.append(el("p", "rt-copy", `输出摘要：${summaryText(run.output_summary)}`));
    const lineage = el("div", "rt-lineage");
    renderRunLineage(lineage, run);
    card.append(lineage);
    runsList.append(card);
  }
}

async function loadRuns() {
  message(runsMessage, "正在加载运行记录…");
  try {
    const status = runsStatusFilter.value;
    const query = historyQuery();
    const data = await request(`/api/run-workflows/runs${query ? `?${query}` : ""}`);
    renderRuns(Array.isArray(data.runs) ? data.runs : []);
    runsEmpty.textContent = historyWorkflowId
      ? `工作流 ${historyWorkflowId} 没有符合条件的运行记录。`
      : status ? "没有符合此状态的运行记录。" : "还没有运行记录。通过 `omniagent run-replay create` 创建的流程运行会显示在这里。";
    message(runsMessage, "");
  } catch (error) {
    message(runsMessage, error.message, "error");
  }
}

function initializeRunsStatusFilter() {
  const params = new URLSearchParams(window.location.search);
  const requestedStatus = params.get("status");
  const hasOption = [...runsStatusFilter.options].some((option) => option.value === requestedStatus);
  runsStatusFilter.value = hasOption ? requestedStatus : "";
  const requestedWorkflowId = params.get("workflow_id") || "";
  historyWorkflowId = /^[A-Za-z0-9_-]{1,128}$/.test(requestedWorkflowId) ? requestedWorkflowId : "";
  if (runsWorkflowId) runsWorkflowId.textContent = historyWorkflowId;
  if (runsWorkflowFilter) runsWorkflowFilter.hidden = !historyWorkflowId;
  updateHistoryLinks();
}

function updateRunsStatusUrl() {
  const url = new URL(window.location.href);
  const query = historyQuery();
  url.search = query;
  window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  updateHistoryLinks();
}

function taskStepId(task) {
  return task?.id || task?.task_id || "";
}

function conditionResults(run) {
  return Array.isArray(run.condition_results) ? run.condition_results : [];
}

function taskIds(values) {
  return values.map((value) => typeof value === "string" ? value : value?.step_id || value?.task_id || "")
    .filter(Boolean);
}

function terminalExecutedTaskIds(run, details) {
  if (!isTerminal(String(run.status || "").toLowerCase())) return null;
  let executedIds;
  if (Array.isArray(run.executed_steps)) {
    executedIds = new Set(taskIds(run.executed_steps));
  } else if (Array.isArray(run.steps)) {
    executedIds = new Set(run.steps
      .filter((step) => step && String(step.status || "").toLowerCase() !== "missing")
      .map((step) => step.step_id || step.task_id)
      .filter(Boolean));
  } else if (run.steps && typeof run.steps === "object") {
    executedIds = new Set(Object.entries(run.steps)
      .filter(([, step]) => step && String(step.status || "").toLowerCase() !== "missing")
      .map(([stepId]) => stepId));
  } else {
    executedIds = details.size ? new Set(details.keys()) : null;
  }
  if (!executedIds) return null;
  for (const [stepId, step] of details) {
    if (String(step?.status || "").toLowerCase() === "failed") executedIds.add(stepId);
  }
  return executedIds;
}

function renderConditionResults(run, tasks) {
  const results = conditionResults(run);
  const hasSelectedBranches = Array.isArray(run.selected_branch_task_ids);
  const selectedIds = hasSelectedBranches ? taskIds(run.selected_branch_task_ids) : [];
  runConditionResults.replaceChildren();
  runSelectedBranches.hidden = true;
  runSelectedBranches.textContent = "";
  runConditionPanel.hidden = results.length === 0 && !hasSelectedBranches;
  if (runConditionPanel.hidden) return;

  const taskById = new Map(tasks.map((task) => [taskStepId(task), task]));
  for (const result of results) {
    const card = el("article", "rt-condition-result");
    card.dataset.matched = result.matched ? "true" : "false";
    const heading = el("div", "rt-condition-result-heading");
    heading.append(el("strong", "", `分支步骤：${result.step_id || "未知"}`));
    heading.append(el("span", "rt-condition-match", result.matched ? "条件匹配" : "条件未匹配"));
    card.append(heading);
    const source = el("p", "rt-condition-result-detail",
      `来源步骤：${result.task_id || "未知"} · 期望结果：${statusName(result.expected_state)} · 实际结果：${statusName(result.actual_state)}`);
    card.append(source);
    runConditionResults.append(card);
  }

  if (hasSelectedBranches) {
    const labels = selectedIds.map((id) => {
      const task = taskById.get(id);
      return task?.name ? `${task.name}（${id}）` : id;
    });
    runSelectedBranches.textContent = labels.length
      ? `已选择分支步骤：${labels.join("、")}`
      : "本次没有匹配的条件分支步骤。";
    runSelectedBranches.hidden = false;
  }
}

function renderSteps(run) {
  const allTasks = workflowTasks(run);
  const details = stepMap(run);
  const results = conditionResults(run);
  const resultsByStep = new Map(results.map((result) => [result.step_id, result]));
  const selectedBranchesKnown = Array.isArray(run.selected_branch_task_ids);
  const selectedBranchIds = new Set(selectedBranchesKnown ? taskIds(run.selected_branch_task_ids) : []);
  const executedIds = terminalExecutedTaskIds(run, details);
  const tasks = allTasks.filter((task) => {
    const id = taskStepId(task);
    const failed = String(details.get(id)?.status || "").toLowerCase() === "failed";
    if (failed) return true;
    const condition = task.payload?.condition;
    const conditionResult = resultsByStep.get(id);
    if (condition && selectedBranchesKnown && !selectedBranchIds.has(id)) return false;
    if (conditionResult?.matched === false) return false;
    if (executedIds && !executedIds.has(id)) return false;
    return true;
  });
  renderConditionResults(run, allTasks);
  const states = tasks.map((task) => {
    const id = taskStepId(task);
    return String(details.get(id)?.status || "pending").toLowerCase();
  });
  const completed = states.filter((status) => status === "succeeded").length;
  const running = states.filter((status) => status === "running").length;
  const failed = states.filter((status) => status === "failed").length;
  const waiting = states.filter((status) => ["pending", "queued"].includes(status)).length;
  const awaitingInput = states.filter((status) => status === "awaiting_input").length;
  runProgressSummary.textContent = tasks.length
    ? `已完成 ${completed} / ${tasks.length} 步${running ? ` · ${running} 步运行中` : ""}${awaitingInput ? ` · ${awaitingInput} 步等待填写` : ""}${waiting ? ` · ${waiting} 步等待执行` : ""}${failed ? ` · ${failed} 步失败` : ""}`
    : "";
  runSteps.replaceChildren();
  for (const task of tasks) {
    const id = taskStepId(task);
    const step = details.get(id) || {};
    const status = String(step.status || "pending").toLowerCase();
    const card = el("article", "rt-step");
    card.dataset.status = status;
    const heading = el("div", "rt-step-heading");
    heading.append(el("strong", "", id));
    heading.append(el("span", "rt-step-state", statusName(status)));
    const depends = Array.isArray(task.depends_on) ? task.depends_on : [];
    heading.append(el("span", "rt-step-deps", depends.length ? `连接：${depends.join("、")}` : "起始步骤"));
    card.append(heading);
    const content = el("div", "rt-step-content");
    const params = el("details");
    params.append(el("summary", "", "实际使用的参数"));
    params.append(el("pre", "", formatJson(step.input?.payload || task.payload || {})));
    content.append(params);
    const actual = el("details");
    actual.append(el("summary", "", "本次步骤输入与输出"));
    actual.append(el("pre", "", formatJson({ input: step.input, output: step.output })));
    content.append(actual);
    card.append(content);
    if (step.output !== undefined || status === "running" || status === "failed" || status === "succeeded") {
      const output = el("section", "rt-step-live-output");
      let outputLabel = status === "running" ? "当前输出" : "步骤输出";
      let outputValue = step.output;
      if (task.payload?.type === "human_input" && status === "succeeded") {
        outputLabel = "用户提交内容";
      }
      if (task.payload?.operation === "write_file" && typeof step.output?.content === "string") {
        outputLabel = `文件内容 · ${step.output.filename || task.payload.filename}`;
        outputValue = step.output.content;
        if (step.output.path) output.append(el("p", "rt-copy", `保存位置：${step.output.path}`));
      }
      output.prepend(el("strong", "", outputLabel));
      output.append(el("pre", "", formatOutput(outputValue)));
      card.append(output);
    }
    if (step.error) {
      const error = el("p", "rt-step-error", `失败原因：${step.error}`);
      card.append(error);
    }
    runSteps.append(card);
  }
  if (!tasks.length) {
    runProgressSummary.textContent = "该运行没有可显示的工作流步骤。";
    runSteps.append(el("p", "rt-copy", "该运行没有可显示的工作流步骤。"));
  }
}

function renderResume(run) {
  const details = stepMap(run);
  const tasks = new Map(workflowTasks(run).map((task) => [taskStepId(task), task]));
  const failedIds = [...details.entries()]
    .filter(([, step]) => String(step?.status || "").toLowerCase() === "failed")
    .map(([stepId]) => stepId);
  const failedSteps = failedIds.map((stepId) => ({ stepId, task: tasks.get(stepId) }));
  const visible = String(run.status || "").toLowerCase() === "failed" && failedSteps.length > 0;
  resumePanel.hidden = !visible;
  if (!visible) {
    resumeSubmitting = false;
    return;
  }

  const selectedStep = resumeStep.value;
  resumeStep.replaceChildren();
  for (const { stepId, task } of failedSteps) {
    const label = task?.name ? `${task.name}（${stepId}）` : stepId;
    const option = el("option", "", label);
    option.value = stepId;
    resumeStep.append(option);
  }
  if (failedIds.includes(selectedStep)) resumeStep.value = selectedStep;
  resumeStep.disabled = resumeSubmitting;
  resumeInputOverride.disabled = resumeSubmitting;
  resumeSubmit.disabled = resumeSubmitting;
}

async function submitResume(event) {
  event.preventDefault();
  if (!currentRunId || String(currentRun?.status || "").toLowerCase() !== "failed" || resumeSubmitting) return;

  const body = { step_id: resumeStep.value };
  const inputText = resumeInputOverride.value.trim();
  if (!body.step_id) {
    message(resumeMessage, "请选择要重新执行的失败步骤。", "error");
    resumeStep.focus();
    return;
  }
  if (inputText) {
    try {
      body.input_override = JSON.parse(inputText);
    } catch {
      message(resumeMessage, "输入覆盖不是合法 JSON，请检查后重试。", "error");
      resumeInputOverride.focus();
      return;
    }
  }

  resumeSubmitting = true;
  renderResume(currentRun);
  message(resumeMessage, "正在重新执行所选步骤…");
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(currentRunId)}/resume`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    const resumedRun = data.run || data;
    if (!resumedRun.run_id) throw new Error("服务端没有返回新运行编号。");
    window.location.assign(runDetailHref(resumedRun.run_id));
  } catch (error) {
    resumeSubmitting = false;
    renderResume(currentRun);
    message(resumeMessage, error.message, "error");
  }
}

function renderApproval(run) {
  const approval = run.approval;
  approvalPanel.hidden = !approval;
  if (!approval) return;

  const status = approval.status || (run.status === "awaiting_approval" ? "pending" : "");
  const pending = status === "pending";
  approvalStatus.textContent = approvalStatusNames[status] || "审批已完成";
  approvalStatus.dataset.status = status;
  approvalPrompt.textContent = approval.prompt || "请查看运行结果并填写审核意见。";
  approvalResult.textContent = formatJson(approval.result);
  approvalComments.replaceChildren();

  const comments = Array.isArray(approval.comments) ? approval.comments : [];
  if (!comments.length) {
    approvalComments.append(el("p", "rt-copy", "暂无意见记录。"));
  } else {
    for (const item of comments) {
      const row = el("article", "rt-approval-comment");
      const heading = el("div", "rt-approval-comment-heading");
      const decision = item.decision === "approve"
        ? "确认意见"
        : item.decision === "reject" ? "拒绝意见" : "意见";
      heading.append(el("strong", "", decision));
      if (item.created_at) heading.append(el("time", "", item.created_at));
      row.append(heading, el("p", "", item.comment || "未填写意见"));
      approvalComments.append(row);
    }
  }

  for (const button of approvalButtons) button.disabled = !pending;
  approvalComment.disabled = !pending;
  document.querySelector("#approval-form").hidden = !pending;
}

function renderHumanInput(run) {
  const input = run.human_input;
  const pending = String(run.status || "").toLowerCase() === "awaiting_input"
    && input?.status === "pending";
  humanInputPanel.hidden = !pending;
  if (!pending) {
    humanInputSubmitting = false;
    return;
  }

  humanInputStatus.textContent = "等待填写";
  humanInputStatus.dataset.status = "awaiting_input";
  humanInputPrompt.textContent = input.prompt || "请填写或修改内容后继续工作流。";
  const inputKey = `${run.run_id || currentRunId}:${input.step_id || ""}`;
  if (humanInputText.dataset.inputKey !== inputKey) {
    const defaultValue = input.default_text ?? input.default_value ?? input.value ?? "";
    humanInputText.value = typeof defaultValue === "string" ? defaultValue : formatJson(defaultValue);
    humanInputText.dataset.inputKey = inputKey;
    humanInputSubmitting = false;
    message(humanInputMessage, "");
  }
  humanInputText.disabled = humanInputSubmitting;
  humanInputSubmit.disabled = humanInputSubmitting;
}

async function submitHumanInput(event) {
  event.preventDefault();
  if (!currentRunId || String(currentRun?.status || "").toLowerCase() !== "awaiting_input" || humanInputSubmit.disabled) return;

  humanInputSubmitting = true;
  humanInputSubmit.disabled = true;
  humanInputText.disabled = true;
  message(humanInputMessage, "正在提交内容并继续工作流…");
  try {
    await request(`/api/run-replay/${encodeURIComponent(currentRunId)}/human-input`, {
      method: "POST",
      body: JSON.stringify({ text: humanInputText.value }),
    });
    message(humanInputMessage, "内容已提交，工作流正在继续运行。");
    await refreshProgress(currentRunId);
  } catch (error) {
    humanInputSubmitting = false;
    message(humanInputMessage, error.message, "error");
    humanInputSubmit.disabled = false;
    humanInputText.disabled = false;
  }
}

async function submitApproval(decision) {
  if (!currentRunId || !currentRun?.approval || approvalButtons[0].disabled) return;
  const comment = approvalComment.value.trim();
  if (decision === "comment" && !comment) {
    message(approvalMessage, "请先填写意见。", "error");
    approvalComment.focus();
    return;
  }

  approvalButtons.forEach((button) => { button.disabled = true; });
  message(approvalMessage, decision === "comment" ? "正在记录意见…" : "正在提交审核结果…");
  try {
    await request(`/api/run-replay/${encodeURIComponent(currentRunId)}/approval`, {
      method: "POST",
      body: JSON.stringify({ decision, comment }),
    });
    approvalComment.value = "";
    await loadRun(currentRunId);
  } catch (error) {
    message(approvalMessage, error.message, "error");
    approvalButtons.forEach((button) => { button.disabled = false; });
  }
}

function makeFieldName(index) {
  return `input_${index + 1}`;
}

function inputDefault(task, step) {
  const actual = step?.input?.payload;
  if (actual && Object.hasOwn(actual, "input")) return actual.input;
  if (Object.hasOwn(task.payload || {}, "input")) return task.payload.input;
  return "";
}

function renderVariableChoices(run) {
  const details = stepMap(run);
  variableFields.replaceChildren();
  for (const [index, task] of workflowTasks(run).entries()) {
    const taskId = task.id || task.task_id;
    const row = el("div", "rt-variable-row");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.name = "variable";
    check.value = taskId;
    check.dataset.fieldName = makeFieldName(index);
    check.id = `variable-${makeFieldName(index)}`;
    row.append(check);
    const label = el("label", "", "将此步骤输入设为可变字段");
    label.htmlFor = check.id;
    const stepName = el("span", "rt-variable-name", taskId);
    row.append(stepName, label);
    const defaultValue = el("span", "rt-variable-name rt-variable-default", `本次输入：${formatJson(inputDefault(task, details.get(taskId)))}`);
    row.append(defaultValue);
    variableFields.append(row);
  }
}

function updateRunHeader(run, runId) {
  runTitle.textContent = run.workflow?.name || `运行 ${runId.slice(0, 8)}`;
  runSubtitle.textContent = `运行编号：${run.run_id || runId}`;
  renderRunLineage(runLineage, run);
  runStatus.textContent = statusName(run.status);
  runStatus.dataset.status = run.status || "";
  runSummary.replaceChildren(
    el("p", "rt-copy", `开始时间：${formatRunDate(run.started_at) || "未知"}`),
    el("p", "rt-copy", `输入摘要：${summaryText(run.input_summary)}`),
    el("p", "rt-copy", `输出摘要：${summaryText(run.output_summary)}`),
  );
  const encodedRunId = encodeURIComponent(run.run_id || runId);
  runReportMarkdownLink.href = `/api/run-replay/${encodedRunId}/report.md`;
  runReportHtmlLink.href = `/api/run-replay/${encodedRunId}/report.html`;
}

function updateResultLink(runId) {
  runResultLink.href = `${runDetailHref(runId)}#steps-title`;
  runResultLink.hidden = false;
}

async function loadFinalRun(runId) {
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
    currentRun = data.run || data;
    updateRunHeader(currentRun, runId);
    renderSteps(currentRun);
    renderResume(currentRun);
    renderApproval(currentRun);
    renderHumanInput(currentRun);
    message(approvalMessage, "");
    const success = currentRun.status === "succeeded";
    savePanel.hidden = !success;
    if (success) {
      saveName.value = `${currentRun.workflow?.name || "新工作流"}（复用）`;
      saveDescription.value = "";
      renderVariableChoices(currentRun);
    }
    message(runMessage, "");
    return true;
  } catch (error) {
    savePanel.hidden = true;
    message(runMessage, `运行已结束，完整运行记录暂时无法加载，正在重试：${error.message}`, "error");
    return false;
  }
}

async function refreshProgress(runId) {
  if (progressLoading || currentRunId !== runId) return;
  progressLoading = true;
  let finished = false;
  if (progressTimer) clearTimeout(progressTimer);
  progressTimer = null;
  try {
    const data = await request(`/api/run-workflows/runs/${encodeURIComponent(runId)}/progress`);
    if (currentRunId !== runId) return;
    currentRun = data.run || data;
    const status = String(currentRun.status || "").toLowerCase();
    updateRunHeader(currentRun, runId);
    renderSteps(currentRun);
    renderResume(currentRun);
    if (isTerminal(status)) {
      updateResultLink(runId);
      finished = await loadFinalRun(runId);
      return;
    }
    savePanel.hidden = true;
    if (status === "awaiting_approval" || status === "awaiting_input") {
      const result = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
      currentRun = result.run || result;
      updateRunHeader(currentRun, runId);
      renderSteps(currentRun);
      renderResume(currentRun);
    }
    renderApproval(currentRun);
    renderHumanInput(currentRun);
    message(runMessage, status === "awaiting_approval"
      ? "运行正在等待人工确认，状态会在确认后自动更新。"
      : status === "awaiting_input"
        ? "工作流正在等待你填写内容，提交后会继续执行。"
        : "工作流正在执行，步骤进度和输出会自动更新。");
  } catch (error) {
    if (currentRunId === runId) message(runMessage, error.message, "error");
  } finally {
    progressLoading = false;
    if (currentRunId === runId && !finished) {
      progressTimer = setTimeout(() => refreshProgress(runId), 1200);
    }
  }
}

function loadRun(runId) {
  if (progressTimer) clearTimeout(progressTimer);
  progressTimer = null;
  currentRunId = runId;
  currentRun = null;
  progressLoading = false;
  runsView.hidden = true;
  runView.hidden = false;
  savePanel.hidden = true;
  runResultLink.hidden = true;
  resumeSubmitting = false;
  resumeInputOverride.value = "";
  message(resumeMessage, "");
  resumePanel.hidden = true;
  message(runMessage, "正在读取运行进度…");
  return refreshProgress(runId);
}

document.querySelector("#approval-record").addEventListener("click", () => submitApproval("comment"));
document.querySelector("#approval-approve").addEventListener("click", () => submitApproval("approve"));
document.querySelector("#approval-reject").addEventListener("click", () => submitApproval("reject"));
humanInputForm.addEventListener("submit", submitHumanInput);
resumeForm.addEventListener("submit", submitResume);
initializeRunsStatusFilter();
runsStatusFilter.addEventListener("change", () => {
  updateRunsStatusUrl();
  loadRuns();
});
document.querySelector("#run-refresh")?.addEventListener("click", () => {
  if (currentRunId) refreshProgress(currentRunId);
});

saveForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentRun || saveSubmit.disabled) return;
  const selected = [...variableFields.querySelectorAll('input[name="variable"]:checked')];
  const inputFields = selected.map((checkbox) => {
    const taskId = checkbox.value;
    return { task_id: taskId, name: checkbox.dataset.fieldName, label: `${taskId} 的输入` };
  });
  saveSubmit.disabled = true;
  message(saveMessage, "正在保存工作流…");
  try {
    const data = await request("/api/run-workflows/from-run", {
      method: "POST",
      body: JSON.stringify({
        run_id: currentRun.run_id,
        name: saveName.value.trim(),
        description: saveDescription.value.trim(),
        input_fields: inputFields,
      }),
    });
    const workflow = data.workflow;
    if (!workflow?.id) throw new Error("服务端没有返回已保存的工作流。");
    window.location.assign(`/run-workflows/${encodeURIComponent(workflow.id)}`);
  } catch (error) {
    message(saveMessage, error.message, "error");
    saveSubmit.disabled = false;
  }
});

document.querySelector("#runs-refresh")?.addEventListener("click", loadRuns);
const runMatch = window.location.pathname.match(/^\/run-replay\/([a-f0-9]{32})\/?$/);
if (runMatch) loadRun(runMatch[1]);
else loadRuns();
