const runsView = document.querySelector("#runs-view");
const runView = document.querySelector("#run-view");
const runsList = document.querySelector("#runs-list");
const runsEmpty = document.querySelector("#runs-empty");
const runsMessage = document.querySelector("#runs-message");
const runTitle = document.querySelector("#run-title");
const runSubtitle = document.querySelector("#run-subtitle");
const runStatus = document.querySelector("#run-status");
const runProgressSummary = document.querySelector("#run-progress-summary");
const runResultLink = document.querySelector("#run-result-link");
const runSteps = document.querySelector("#run-steps");
const runMessage = document.querySelector("#run-message");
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
  rejected: "已拒绝",
};
const approvalStatusNames = { pending: "等待确认", approved: "已确认", rejected: "已拒绝" };
let currentRun = null;
let currentRunId = null;
let progressTimer = null;
let progressLoading = false;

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
  return ["succeeded", "failed", "rejected", "cancelled"].includes(status);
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
    const link = el("a", "primary-button", "查看运行详情");
    link.href = `/run-replay/${encodeURIComponent(run.run_id)}`;
    heading.append(link);
    card.append(heading);
    const meta = el("div", "rt-meta");
    meta.append(el("span", "", `状态：${statusName(run.status)}`));
    meta.append(el("span", "", `类型：${run.kind === "original" ? "原始运行" : "重放运行"}`));
    if (Array.isArray(run.executed_steps)) meta.append(el("span", "", `执行步骤：${run.executed_steps.length}`));
    card.append(meta);
    runsList.append(card);
  }
}

async function loadRuns() {
  message(runsMessage, "正在加载运行记录…");
  try {
    const data = await request("/api/run-workflows/runs");
    renderRuns(Array.isArray(data.runs) ? data.runs : []);
    message(runsMessage, "");
  } catch (error) {
    message(runsMessage, error.message, "error");
  }
}

function renderSteps(run) {
  const tasks = workflowTasks(run);
  const details = stepMap(run);
  const states = tasks.map((task) => {
    const id = task.id || task.task_id;
    return String(details.get(id)?.status || "pending").toLowerCase();
  });
  const completed = states.filter((status) => status === "succeeded").length;
  const running = states.filter((status) => status === "running").length;
  const failed = states.filter((status) => status === "failed").length;
  const waiting = states.filter((status) => ["pending", "queued"].includes(status)).length;
  runProgressSummary.textContent = tasks.length
    ? `已完成 ${completed} / ${tasks.length} 步${running ? ` · ${running} 步运行中` : ""}${waiting ? ` · ${waiting} 步等待执行` : ""}${failed ? ` · ${failed} 步失败` : ""}`
    : "";
  runSteps.replaceChildren();
  for (const task of tasks) {
    const id = task.id || task.task_id;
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
      output.append(el("strong", "", status === "running" ? "当前输出" : "步骤输出"));
      output.append(el("pre", "", formatOutput(step.output)));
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
  runStatus.textContent = statusName(run.status);
  runStatus.dataset.status = run.status || "";
}

function updateResultLink(runId) {
  runResultLink.href = `/run-replay/${encodeURIComponent(runId)}#steps-title`;
  runResultLink.hidden = false;
}

async function loadFinalRun(runId) {
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
    currentRun = data.run || data;
    updateRunHeader(currentRun, runId);
    renderSteps(currentRun);
    renderApproval(currentRun);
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
    if (isTerminal(status)) {
      updateResultLink(runId);
      finished = await loadFinalRun(runId);
      return;
    }
    savePanel.hidden = true;
    if (status === "awaiting_approval") {
      const result = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
      currentRun = result.run || result;
    }
    renderApproval(currentRun);
    message(runMessage, status === "awaiting_approval"
      ? "运行正在等待人工确认，状态会在确认后自动更新。"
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
  message(runMessage, "正在读取运行进度…");
  return refreshProgress(runId);
}

document.querySelector("#approval-record").addEventListener("click", () => submitApproval("comment"));
document.querySelector("#approval-approve").addEventListener("click", () => submitApproval("approve"));
document.querySelector("#approval-reject").addEventListener("click", () => submitApproval("reject"));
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
