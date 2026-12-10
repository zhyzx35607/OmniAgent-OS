const runsView = document.querySelector("#runs-view");
const runView = document.querySelector("#run-view");
const runsList = document.querySelector("#runs-list");
const runsEmpty = document.querySelector("#runs-empty");
const runsMessage = document.querySelector("#runs-message");
const runTitle = document.querySelector("#run-title");
const runSubtitle = document.querySelector("#run-subtitle");
const runStatus = document.querySelector("#run-status");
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
  succeeded: "已成功",
  failed: "失败",
  running: "运行中",
  pending: "排队中",
  awaiting_approval: "等待人工确认",
  rejected: "已拒绝",
};
const approvalStatusNames = { pending: "等待确认", approved: "已确认", rejected: "已拒绝" };
let currentRun = null;
let currentRunId = null;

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
  return new Map((Array.isArray(run.steps) ? run.steps : []).map((step) => [step.step_id, step]));
}

function formatJson(value) {
  if (value === undefined) return "未设置";
  try { return JSON.stringify(value, null, 2); } catch { return String(value); }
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
  runSteps.replaceChildren();
  for (const task of tasks) {
    const id = task.id || task.task_id;
    const step = details.get(id) || {};
    const card = el("article", "rt-step");
    const heading = el("div", "rt-step-heading");
    heading.append(el("strong", "", id));
    heading.append(el("span", "rt-step-state", statusName(step.status)));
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
    runSteps.append(card);
  }
  if (!tasks.length) runSteps.append(el("p", "rt-copy", "该运行没有可显示的工作流步骤。"));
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

async function loadRun(runId) {
  currentRunId = runId;
  runsView.hidden = true;
  runView.hidden = false;
  message(runMessage, "正在读取运行详情…");
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
    currentRun = data.run || data;
    runTitle.textContent = currentRun.workflow?.name || `运行 ${runId.slice(0, 8)}`;
    runSubtitle.textContent = `运行编号：${currentRun.run_id || runId}`;
    runStatus.textContent = statusName(currentRun.status);
    runStatus.dataset.status = currentRun.status || "";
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
  } catch (error) {
    message(runMessage, error.message, "error");
    savePanel.hidden = true;
  }
}

document.querySelector("#approval-record").addEventListener("click", () => submitApproval("comment"));
document.querySelector("#approval-approve").addEventListener("click", () => submitApproval("approve"));
document.querySelector("#approval-reject").addEventListener("click", () => submitApproval("reject"));
document.querySelector("#run-refresh")?.addEventListener("click", () => {
  if (currentRunId) loadRun(currentRunId);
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
