const runsView = document.querySelector("#runs-view");
const runView = document.querySelector("#run-view");
const runsList = document.querySelector("#runs-list");
const runsEmpty = document.querySelector("#runs-empty");
const runsMessage = document.querySelector("#runs-message");
const runsFavoritesFilter = document.querySelector("#runs-favorites-filter");
const runTitle = document.querySelector("#run-title");
const runSubtitle = document.querySelector("#run-subtitle");
const runFavoriteToggle = document.querySelector("#run-favorite-toggle");
const retryFailedOpen = document.querySelector("#retry-failed-open");
const retryFailedDialog = document.querySelector("#retry-failed-dialog");
const retryFailedForm = document.querySelector("#retry-failed-form");
const retryFailedClose = document.querySelector("#retry-failed-close");
const retryFailedMessage = document.querySelector("#retry-failed-message");
const retryFailedPreview = document.querySelector("#retry-failed-preview");
const retryFailedResult = document.querySelector("#retry-failed-result");
const retryFailedResultLink = document.querySelector("#retry-failed-result-link");
const retryFailedConfirm = document.querySelector("#retry-failed-confirm");
const runStatus = document.querySelector("#run-status");
const runProgressSummary = document.querySelector("#run-progress-summary");
const runConditionPanel = document.querySelector("#run-condition-panel");
const runConditionResults = document.querySelector("#run-condition-results");
const runSelectedBranches = document.querySelector("#run-selected-branches");
const runResultLink = document.querySelector("#run-result-link");
const runReportMarkdownLink = document.querySelector("#run-report-markdown");
const runReportHtmlLink = document.querySelector("#run-report-html");
const runLogsJsonLink = document.querySelector("#run-logs-json");
const runLogsMarkdownLink = document.querySelector("#run-logs-markdown");
const runLogsForm = document.querySelector("#run-logs-form");
const runLogStepFilter = document.querySelector("#run-log-step-filter");
const runLogStatusFilter = document.querySelector("#run-log-status-filter");
const runLogLevelFilter = document.querySelector("#run-log-level-filter");
const runLogKeywordFilter = document.querySelector("#run-log-keyword-filter");
const runLogsSubmit = document.querySelector("#run-logs-submit");
const runLogsMessage = document.querySelector("#run-logs-message");
const runLogsEmpty = document.querySelector("#run-logs-empty");
const runLogsResults = document.querySelector("#run-logs-results");
const runReportPreviewButton = document.querySelector("#run-report-preview-button");
const runReportPreview = document.querySelector("#run-report-preview");
const runReportPreviewMessage = document.querySelector("#run-report-preview-message");
const runReportPreviewContent = document.querySelector("#run-report-preview-content");
const runSteps = document.querySelector("#run-steps");
const runMessage = document.querySelector("#run-message");
const runComparePanel = document.querySelector("#run-compare-panel");
const compareRunSelect = document.querySelector("#compare-run-select");
const compareRunButton = document.querySelector("#compare-run-button");
const compareMessage = document.querySelector("#compare-message");
const compareResults = document.querySelector("#compare-results");
const compareReportLinks = document.querySelector("#compare-report-links");
const compareReportPreviewButton = document.querySelector("#compare-report-preview-button");
const compareReportPreview = document.querySelector("#compare-report-preview");
const compareReportPreviewMessage = document.querySelector("#compare-report-preview-message");
const compareReportPreviewContent = document.querySelector("#compare-report-preview-content");
const compareReportMarkdownLink = document.querySelector("#compare-report-markdown");
const compareSummary = document.querySelector("#compare-summary");
const compareFailuresPanel = document.querySelector("#compare-failures-panel");
const compareFailures = document.querySelector("#compare-failures");
const compareObjective = document.querySelector("#compare-objective");
const compareFinalResult = document.querySelector("#compare-final-result");
const compareParameters = document.querySelector("#compare-parameters");
const compareSteps = document.querySelector("#compare-steps");
const humanInputPanel = document.querySelector("#human-input-panel");
const humanInputStatus = document.querySelector("#human-input-status");
const humanInputPrompt = document.querySelector("#human-input-prompt");
const humanInputForm = document.querySelector("#human-input-form");
const humanInputText = document.querySelector("#human-input-text");
const humanInputMessage = document.querySelector("#human-input-message");
const humanInputSubmit = document.querySelector("#human-input-submit");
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
  missing: "阶段缺失",
  cancelled: "已取消",
  awaiting_approval: "等待人工确认",
  awaiting_input: "等待填写",
  rejected: "已拒绝",
};
const approvalStatusNames = { pending: "等待确认", approved: "已确认", rejected: "已拒绝" };
let currentRun = null;
let currentRunId = null;
let currentRunFavorite = false;
let listedRuns = [];
let favoritesOnly = false;
let runFavoriteKnown = false;
let compareReportMarkdown = null;
let compareRequestId = 0;
let compareReportPreviewRequestId = 0;
let runReportPreviewRequestId = 0;
let retryFailedPreviewRequestId = 0;
let retryFailedPreviewRunId = null;
let runLogsRequestId = 0;
let runLogContextGeneration = 0;
let runLogsAvailable = false;
let progressTimer = null;
let progressLoading = false;
let humanInputSubmitting = false;
let retryingStepId = null;
let lastScrolledStepHash = "";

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
  const detail = await response.text();
  const contentType = response.headers.get("content-type") || "";
  let payload = {};
  if (detail.trim() && (!response.ok || !contentType || contentType.includes("json"))) {
    try {
      payload = JSON.parse(detail);
    } catch {
      if (response.ok && contentType.includes("json")) {
        throw new Error("服务器返回了无效的 JSON 响应。");
      }
    }
  }
  if (!response.ok) {
    const error = payload && typeof payload === "object" && typeof payload.error === "string"
      ? payload.error
      : detail.trim();
    throw new Error(error || `请求失败（${response.status}）`);
  }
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
  return ["succeeded", "failed", "timed_out", "rejected", "cancelled"].includes(status);
}

function canRetryStep(run, step) {
  const runStatus = String(run.status || "").toLowerCase();
  const stepStatus = String(step.status || "").toLowerCase();
  return runStatus === "failed" && ["failed", "timed_out"].includes(stepStatus);
}

function stepAttempts(run, stepId, step) {
  if (Array.isArray(step.attempts)) return step.attempts;
  if (!Array.isArray(run.retries)) return [];
  return run.retries.filter((attempt) => attempt?.step_id === stepId);
}

function renderStepAttempts(card, attempts) {
  if (!attempts.length) return;
  const section = el("section", "rt-step-attempts");
  section.append(el("strong", "", "尝试历史"));
  for (const [index, attempt] of attempts.entries()) {
    if (!attempt || typeof attempt !== "object") continue;
    const item = el("article", "rt-step-attempt");
    const heading = el("div", "rt-step-attempt-heading");
    const attemptNumber = Number.isInteger(attempt.attempt) && attempt.attempt > 0
      ? attempt.attempt
      : index + 1;
    const kindNames = { original: "原始执行", retry: "重试" };
    const kind = kindNames[attempt.kind];
    heading.append(el("strong", "", `第 ${attemptNumber} 次尝试${kind ? `（${kind}）` : ""}`));
    heading.append(el("span", "rt-step-state", statusName(attempt.status)));
    item.append(heading);
    if (attempt.error) item.append(el("p", "rt-step-error", `失败原因：${attempt.error}`));
    if (Object.hasOwn(attempt, "output")) {
      const output = el("pre", "rt-step-attempt-output", formatOutput(attempt.output));
      item.append(output);
    }
    section.append(item);
  }
  if (section.querySelector(".rt-step-attempt")) card.append(section);
}

function resetRetryFailedDialog() {
  retryFailedPreviewRequestId += 1;
  retryFailedPreviewRunId = null;
  retryFailedPreview.replaceChildren();
  retryFailedResult.hidden = true;
  retryFailedResultLink.removeAttribute("href");
  retryFailedConfirm.disabled = true;
  retryFailedConfirm.textContent = "确认并创建新运行";
  message(retryFailedMessage, "");
}

function retryFailedSection(title, items, renderItem) {
  const section = el("section", "rt-retry-failed-section");
  section.append(el("h3", "", `${title}（${items.length}）`));
  if (!items.length) {
    section.append(el("p", "rt-copy", "无"));
    return section;
  }
  const list = el("ul", "rt-retry-failed-list");
  for (const item of items) list.append(renderItem(item));
  section.append(list);
  return section;
}

function renderRetryFailedPlan(plan, run) {
  const tasks = new Map(workflowTasks(run).map((task) => [taskStepId(task), task]));
  const details = stepMap(run);
  const preview = el("div", "rt-retry-failed-plan");
  preview.append(el(
    "p",
    "rt-copy",
    `源运行状态：${statusName(plan.source_status || plan.status)}。成功步骤将从原运行复用。`
  ));
  preview.append(retryFailedSection("失败步骤", Array.isArray(plan.failed_steps) ? plan.failed_steps : [], (item) => {
    const row = el("li", "rt-retry-failed-item");
    row.append(el("strong", "", item.step_id || "未知步骤"));
    row.append(el("p", "rt-step-error", item.reason || "未记录失败原因"));
    return row;
  }));
  preview.append(retryFailedSection("将重新执行", Array.isArray(plan.execute_steps) ? plan.execute_steps : [], (stepId) => {
    const row = el("li", "rt-retry-failed-item");
    row.append(el("strong", "", stepId));
    const task = tasks.get(stepId);
    const step = details.get(stepId);
    const payload = el("details", "rt-retry-failed-detail");
    payload.append(el("summary", "", "任务 payload"));
    payload.append(el("pre", "", formatJson(task?.payload ?? "未记录")));
    row.append(payload);
    const input = el("details", "rt-retry-failed-detail");
    input.append(el("summary", "", "历史解析输入"));
    input.append(el("pre", "", formatJson(step?.input ?? "未记录")));
    row.append(input);
    return row;
  }));
  preview.append(retryFailedSection("将复用的成功步骤", Array.isArray(plan.reuse_steps) ? plan.reuse_steps : [], (stepId) => {
    return el("li", "rt-retry-failed-item", stepId);
  }));
  preview.append(retryFailedSection("已跳过步骤", Array.isArray(plan.skipped_steps) ? plan.skipped_steps : [], (stepId) => {
    return el("li", "rt-retry-failed-item", stepId);
  }));
  retryFailedPreview.replaceChildren(preview);
}

async function openRetryFailedDialog() {
  if (!currentRunId || String(currentRun?.status || "").toLowerCase() !== "failed") return;
  resetRetryFailedDialog();
  if (!retryFailedDialog.open) retryFailedDialog.showModal();
  const runId = currentRunId;
  const requestId = ++retryFailedPreviewRequestId;
  message(retryFailedMessage, "正在加载重试计划…");
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}/retry-failed-preview`);
    if (
      requestId !== retryFailedPreviewRequestId
      || currentRunId !== runId
      || !retryFailedDialog.open
    ) return;
    if (!data.preview || typeof data.preview !== "object") {
      throw new Error("预览响应中缺少重试计划。");
    }
    retryFailedPreviewRunId = runId;
    renderRetryFailedPlan(data.preview, currentRun);
    retryFailedConfirm.disabled = false;
    message(retryFailedMessage, "请检查任务配置和历史输入，再确认创建关联的新运行。");
  } catch (error) {
    if (
      requestId === retryFailedPreviewRequestId
      && currentRunId === runId
      && retryFailedDialog.open
    ) message(retryFailedMessage, error.message, "error");
  }
}

async function submitRetryFailed(event) {
  event.preventDefault();
  const runId = retryFailedPreviewRunId;
  if (
    !runId
    || runId !== currentRunId
    || !retryFailedDialog.open
    || retryFailedConfirm.disabled
  ) return;
  retryFailedConfirm.disabled = true;
  message(retryFailedMessage, "正在创建关联的新运行…");
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}/retry-failed`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    if (currentRunId !== runId || !retryFailedDialog.open) return;
    const newRunId = data.run?.run_id || data.run?.retry_run_id;
    if (typeof newRunId !== "string" || !newRunId) {
      throw new Error("重试响应中缺少新运行编号。");
    }
    retryFailedResultLink.href = runDetailUrl(newRunId);
    retryFailedResult.hidden = false;
    retryFailedConfirm.textContent = "新运行已创建";
    message(retryFailedMessage, "关联的新运行已创建，原失败运行及其记录保持不变。");
  } catch (error) {
    if (currentRunId === runId && retryFailedDialog.open) {
      message(retryFailedMessage, error.message, "error");
      retryFailedConfirm.disabled = false;
    }
  }
}

function closeRetryFailedDialog() {
  resetRetryFailedDialog();
  if (retryFailedDialog.open) retryFailedDialog.close();
}

function runDetailUrl(runId) {
  return `/run-replay/${encodeURIComponent(runId)}`;
}

function runStepUrl(detailUrl, stepUrl, runId, stepId) {
  if (stepUrl) return stepUrl;
  const baseUrl = (detailUrl || runDetailUrl(runId)).split("#", 1)[0];
  return `${baseUrl}#run-step-${encodeURIComponent(stepId)}`;
}

function scrollToRunStepFromHash() {
  const hash = window.location.hash.slice(1);
  if (!hash.startsWith("run-step-") || hash === lastScrolledStepHash) return;
  const candidateIds = [hash];
  try {
    const stepId = hash.slice("run-step-".length);
    candidateIds.push(`run-step-${encodeURIComponent(decodeURIComponent(stepId))}`);
  } catch {}
  const target = candidateIds.map((id) => document.getElementById(id)).find(Boolean);
  if (!target) return;
  target.scrollIntoView?.({ block: "start" });
  lastScrolledStepHash = hash;
}

function runLabel(runId) {
  if (runId === currentRunId) return currentRun?.workflow?.name || runId;
  const option = [...compareRunSelect.options].find((item) => item.value === runId);
  return option?.textContent || runId;
}

function valueAtPath(value, path) {
  return String(path || "").split(".").reduce((current, key) => current?.[key], value);
}

function differenceValue(difference, side, snapshot) {
  if (Object.prototype.hasOwnProperty.call(difference, side)) return difference[side];
  return valueAtPath(snapshot, difference.name || difference.field || difference.path);
}

function renderCompareRuns(items) {
  compareRunSelect.replaceChildren();
  const placeholder = el("option", "", "选择一个运行记录");
  placeholder.value = "";
  compareRunSelect.append(placeholder);
  for (const run of items) {
    if (!run.run_id || run.run_id === currentRunId || run.comparable === false) continue;
    const workflowName = typeof run.workflow === "string" ? run.workflow : run.workflow?.name;
    const option = el("option", "", `${workflowName || run.run_id} · ${statusName(run.status)} · ${run.run_id}`);
    option.value = run.run_id;
    compareRunSelect.append(option);
  }
  const hasOtherRuns = compareRunSelect.options.length > 1;
  compareRunSelect.disabled = !hasOtherRuns;
  compareRunButton.disabled = true;
  if (!hasOtherRuns) placeholder.textContent = "没有其他运行记录可比较";
}

async function loadCompareRuns() {
  compareRunSelect.disabled = true;
  compareRunButton.disabled = true;
  compareRunSelect.replaceChildren(el("option", "", "正在加载运行记录…"));
  try {
    const data = await request("/api/run-workflows/runs");
    if (currentRunId) renderCompareRuns(Array.isArray(data.runs) ? data.runs : []);
  } catch (error) {
    const option = el("option", "", "运行记录加载失败");
    option.value = "";
    compareRunSelect.replaceChildren(option);
    compareRunSelect.disabled = true;
    compareRunButton.disabled = true;
    message(compareMessage, error.message, "error");
  }
}

function appendCompareSide(parent, label, run, runId, stepId) {
  const side = el("div", "rt-compare-side");
  const heading = el("div", "rt-compare-side-heading");
  heading.append(el("strong", "", label));
  const status = run?.status;
  if (status) {
    const state = el("span", "rt-step-state", statusName(status));
    state.dataset.status = String(status).toLowerCase();
    heading.append(state);
  }
  side.append(heading);
  if (!run || run.status === "missing") {
    side.append(el("p", "rt-compare-missing", "此运行中没有对应阶段。"));
    return side;
  }
  const link = el("a", "rt-compare-step-link", "打开此运行中的步骤");
  link.href = runStepUrl(run.detail_url, run.step_url, runId, stepId);
  side.append(link);
  for (const [key, title, value] of [
    ["status", "步骤状态", statusName(run.status)],
    ["error", "错误信息", run.error],
    ["input", "输入", run.input],
    ["output", "输出", run.output],
    ["duration", "耗时", run.duration],
  ]) {
    if (key === "error" && !value) continue;
    const field = el("div", `rt-compare-value rt-compare-${key}`);
    field.append(el("strong", "", title));
    const content = key === "status" ? String(value) : key === "duration"
      ? (value === null || value === undefined ? "暂无耗时记录" : String(value))
      : formatJson(value);
    field.append(el("pre", "", content));
    side.append(field);
  }
  return side;
}

function renderCompareObjective(comparison) {
  const objective = comparison.objective || {};
  const change = compareObjective.querySelector(".rt-compare-change");
  change.textContent = objective.changed ? "目标不同" : "目标相同";
  change.dataset.changed = String(Boolean(objective.changed));
  const columns = compareObjective.querySelector(".rt-compare-columns");
  columns.replaceChildren();
  for (const [key, label] of [["left", "当前运行"], ["right", "所选运行"]]) {
    const side = el("div", "rt-compare-side");
    side.dataset.side = key;
    const runId = comparison[key]?.run_id || (key === "left" ? currentRunId : compareRunSelect.value);
    const heading = el("div", "rt-compare-side-heading");
    heading.append(el("strong", "", `${label} · ${runLabel(runId)}`));
    side.append(heading);
    const value = objective[key];
    side.append(value === null || value === undefined
      ? el("p", "rt-compare-missing", "未设置任务目标")
      : el("pre", "", formatOutput(value)));
    columns.append(side);
  }
}

function renderCompareFinalResult(comparison) {
  const finalResult = comparison.final_result || {};
  const change = compareFinalResult.querySelector(".rt-compare-change");
  change.textContent = finalResult.changed ? "最终结果不同" : "最终结果相同";
  change.dataset.changed = String(Boolean(finalResult.changed));
  const columns = compareFinalResult.querySelector(".rt-compare-columns");
  columns.replaceChildren();
  for (const [key, label] of [["left", "当前运行"], ["right", "所选运行"]]) {
    const result = finalResult[key] || {};
    const status = String(result.status || comparison[key]?.status || "").toLowerCase();
    const side = el("div", "rt-compare-side");
    side.dataset.side = key;
    side.dataset.status = status;
    const runId = comparison[key]?.run_id || (key === "left" ? currentRunId : compareRunSelect.value);
    const heading = el("div", "rt-compare-side-heading");
    const state = el("span", "rt-step-state", statusName(status));
    state.dataset.status = status;
    heading.append(el("strong", "", `${label} · ${runLabel(runId)}`), state);
    side.append(heading);
    const outputs = status === "succeeded" && result.outputs && typeof result.outputs === "object" && !Array.isArray(result.outputs)
      ? Object.entries(result.outputs)
      : [];
    if (!outputs.length) side.append(el("p", "rt-compare-missing", "未生成最终结果"));
    for (const [stepId, output] of outputs) {
      const field = el("div", "rt-compare-value rt-compare-terminal-output");
      field.dataset.stepId = stepId;
      field.append(el("strong", "", `终端步骤 · ${stepId}`), el("pre", "", formatOutput(output)));
      side.append(field);
    }
    columns.append(side);
  }
}

function renderCompareParameters(comparison) {
  compareParameters.replaceChildren();
  const parameters = comparison.parameters || {};
  const differences = Array.isArray(parameters.differences)
    ? parameters.differences
    : (Array.isArray(comparison.steps) ? comparison.steps : [])
      .filter((step) => (step.differences || []).some((difference) =>
        difference === "input" || difference?.name === "input" || difference?.field === "input" || difference?.path === "input"))
      .map((step) => ({
        name: `${step.step_id || "未知步骤"} · 步骤输入`,
        change: step.change,
        left: step.left?.input,
        right: step.right?.input,
      }));
  if (!differences.length) {
    compareParameters.append(el("p", "rt-copy", "两个运行的参数没有差异。"));
    return;
  }
  for (const difference of differences) {
    const row = el("article", "rt-compare-parameter");
    const heading = el("div", "rt-compare-diff-heading");
    heading.append(el("strong", "", difference.name || difference.field || difference.path || "参数"));
    if (difference.change) heading.append(el("span", "rt-compare-change", String(difference.change)));
    row.append(heading);
    const sides = el("div", "rt-compare-columns");
    for (const [key, label] of [["left", "当前运行"], ["right", "所选运行"]]) {
      const side = el("div", "rt-compare-side");
      side.append(el("strong", "", label));
      side.append(el("pre", "", formatJson(differenceValue(difference, key, parameters[key]))));
      sides.append(side);
    }
    row.append(sides);
    compareParameters.append(row);
  }
}

function renderCompareFailures(failures) {
  compareFailures.replaceChildren();
  compareFailuresPanel.hidden = !failures.length;
  for (const failure of failures) {
    const row = el("article", "rt-compare-failure");
    row.dataset.status = String(failure.status || "failed").toLowerCase();
    const runId = failure.run_id || "";
    const stepId = failure.step_id || "";
    const link = el("a", "rt-compare-failure-link", `${runLabel(runId)} · 步骤 ${stepId || "未知"}`);
    link.href = runStepUrl(failure.detail_url, failure.step_url, runId, stepId);
    row.append(link, el("span", "rt-step-state", statusName(failure.status || "failed")));
    if (failure.error) row.append(el("span", "rt-compare-failure-error", String(failure.error)));
    compareFailures.append(row);
  }
}

function renderCompareSteps(comparison) {
  compareSteps.replaceChildren();
  const steps = Array.isArray(comparison.steps) ? comparison.steps : [];
  if (!steps.length) {
    compareSteps.append(el("p", "rt-copy", "没有可比较的步骤。"));
    return;
  }
  const leftRunId = comparison.left?.run_id || currentRunId;
  const rightRunId = comparison.right?.run_id || compareRunSelect.value;
  for (const step of steps) {
    const card = el("article", "rt-compare-step");
    const hasFailure = [step.left?.status, step.right?.status].some((status) => ["failed", "timed_out"].includes(String(status || "").toLowerCase()));
    if (hasFailure) card.dataset.status = "failed";
    const heading = el("div", "rt-compare-diff-heading");
    heading.append(el("h4", "", step.step_id || "未知步骤"));
    if (step.change) heading.append(el("span", "rt-compare-change", String(step.change)));
    card.append(heading);
    const differences = Array.isArray(step.differences) ? step.differences : [];
    if (differences.length) {
      const labels = differences.map((difference) => typeof difference === "string"
        ? difference
        : difference.name || difference.field || difference.path || "差异");
      card.append(el("p", "rt-compare-difference-labels", `差异字段：${labels.join("、")}`));
    }
    const columns = el("div", "rt-compare-columns");
    columns.append(appendCompareSide(card, `当前运行 · ${runLabel(leftRunId)}`, step.left, leftRunId, step.step_id));
    columns.append(appendCompareSide(card, `所选运行 · ${runLabel(rightRunId)}`, step.right, rightRunId, step.step_id));
    card.append(columns);
    compareSteps.append(card);
  }
}

function renderComparison(comparison) {
  compareResults.hidden = false;
  const left = comparison.left || {};
  const right = comparison.right || {};
  compareSummary.textContent = `${runLabel(left.run_id || currentRunId)}（${statusName(left.status)}） ↔ ${runLabel(right.run_id || compareRunSelect.value)}（${statusName(right.status)}）`;
  const failures = Array.isArray(comparison.failures)
    ? comparison.failures
    : (Array.isArray(comparison.steps) ? comparison.steps : []).flatMap((step) =>
      [
        ["left", comparison.left],
        ["right", comparison.right],
      ].flatMap(([side, run]) => {
        const detail = step[side];
        const status = String(detail?.status || "").toLowerCase();
        if (!detail || !["failed", "timed_out"].includes(status)) return [];
        return [{
          ...detail,
          run_id: run?.run_id,
          detail_url: detail.detail_url || run?.detail_url,
          step_id: step.step_id,
        }];
      }));
  renderCompareFailures(failures);
  renderCompareObjective(comparison);
  renderCompareFinalResult(comparison);
  renderCompareParameters(comparison);
  renderCompareSteps(comparison);
}

async function compareSelectedRun() {
  if (!currentRunId || !compareRunSelect.value) return;
  const leftRunId = currentRunId;
  const rightRunId = compareRunSelect.value;
  const requestId = ++compareRequestId;
  const reportParams = new URLSearchParams({ left: leftRunId, right: rightRunId });
  const params = new URLSearchParams(reportParams);
  compareRunButton.disabled = true;
  compareResults.hidden = true;
  compareReportLinks.hidden = true;
  resetCompareReportPreview();
  message(compareMessage, "正在比较运行…");
  try {
    const data = await request(`/api/run-replay/compare?${params}`);
    if (requestId !== compareRequestId) return;
    const comparison = data.comparison || data;
    renderComparison(comparison);
    compareReportMarkdownLink.href = `/api/run-replay/compare/report.md?${reportParams}`;
    compareReportLinks.hidden = false;
    message(compareMessage, "");
  } catch (error) {
    if (requestId === compareRequestId) message(compareMessage, error.message, "error");
  } finally {
    if (requestId === compareRequestId) {
      compareRunButton.disabled = compareRunSelect.disabled || !compareRunSelect.value;
    }
  }
}

function resetCompareReportPreview() {
  compareReportPreviewRequestId += 1;
  compareReportMarkdown = null;
  compareReportPreview.hidden = true;
  compareReportPreviewButton.disabled = false;
  compareReportPreviewButton.textContent = "预览比较 Markdown";
  compareReportPreviewButton.setAttribute("aria-expanded", "false");
  compareReportPreviewContent.textContent = "";
  message(compareReportPreviewMessage, "");
}

async function toggleCompareReportPreview() {
  if (!compareReportPreview.hidden) {
    compareReportPreview.hidden = true;
    compareReportPreviewButton.setAttribute("aria-expanded", "false");
    compareReportPreviewButton.textContent = "预览比较 Markdown";
    return;
  }

  compareReportPreview.hidden = false;
  compareReportPreviewButton.setAttribute("aria-expanded", "true");
  compareReportPreviewButton.textContent = "隐藏比较 Markdown";
  if (compareReportMarkdown !== null) {
    compareReportPreviewContent.textContent = compareReportMarkdown;
    return;
  }

  compareReportPreviewButton.disabled = true;
  message(compareReportPreviewMessage, "正在加载 Markdown 报告…");
  const requestId = ++compareReportPreviewRequestId;
  const reportUrl = compareReportMarkdownLink.href;
  try {
    const response = await fetch(reportUrl);
    const markdown = await response.text();
    if (requestId !== compareReportPreviewRequestId) return;
    if (!response.ok) {
      let error = markdown || "Markdown 报告加载失败。";
      try { error = JSON.parse(markdown).error || error; } catch {}
      throw new Error(error);
    }
    compareReportMarkdown = markdown;
    compareReportPreviewContent.textContent = markdown;
    message(compareReportPreviewMessage, "");
  } catch (error) {
    if (requestId === compareReportPreviewRequestId) {
      message(compareReportPreviewMessage, error.message, "error");
    }
  } finally {
    if (requestId === compareReportPreviewRequestId) {
      compareReportPreviewButton.disabled = false;
    }
  }
}

function renderRuns(items) {
  runsList.replaceChildren();
  const visibleRuns = favoritesOnly ? items.filter((run) => run.favorite === true) : items;
  runsEmpty.hidden = visibleRuns.length > 0;
  runsEmpty.textContent = favoritesOnly
    ? "还没有收藏的运行记录。"
    : "还没有运行记录。通过 `omniagent run-replay create` 创建的流程运行会显示在这里。";
  for (const run of visibleRuns) {
    const card = el("article", "card rt-card");
    const heading = el("div", "rt-card-heading");
    const copy = el("div");
    copy.append(el("h2", "", run.workflow?.name || run.name || "运行记录"));
    const runId = el("code", "rt-run-id", run.run_id || "");
    copy.append(runId);
    heading.append(copy);
    const link = el("a", "primary-button", run.status === "awaiting_input" ? "填写并继续" : "查看运行详情");
    link.href = `/run-replay/${encodeURIComponent(run.run_id)}`;
    const actions = el("div", "rt-card-actions");
    const favoriteButton = el("button", "text-button", run.favorite ? "取消收藏" : "收藏运行");
    favoriteButton.type = "button";
    favoriteButton.dataset.runFavorite = run.run_id || "";
    favoriteButton.setAttribute("aria-pressed", String(run.favorite === true));
    favoriteButton.addEventListener("click", () => setRunFavorite(run.run_id, run.favorite !== true, favoriteButton));
    actions.append(favoriteButton, link);
    heading.append(actions);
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
    const query = favoritesOnly ? "?favorite=true" : "";
    const data = await request(`/api/run-workflows/runs${query}`);
    listedRuns = Array.isArray(data.runs) ? data.runs : [];
    renderRuns(listedRuns);
    message(runsMessage, "");
  } catch (error) {
    message(runsMessage, error.message, "error");
  }
}

function renderRunFavorite() {
  runFavoriteToggle.disabled = !currentRunId || !runFavoriteKnown;
  runFavoriteToggle.textContent = runFavoriteKnown
    ? currentRunFavorite ? "取消收藏" : "收藏运行"
    : "正在读取收藏状态…";
  runFavoriteToggle.setAttribute("aria-pressed", String(currentRunFavorite));
}

async function setRunFavorite(runId, favorite, button) {
  if (!runId || button.disabled) return;
  button.disabled = true;
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}/favorite`, {
      method: "PATCH",
      body: JSON.stringify({ favorite }),
    });
    const run = data.run || data;
    const savedFavorite = run.favorite === true;
    const listedRun = listedRuns.find((item) => item.run_id === runId);
    if (listedRun) listedRun.favorite = savedFavorite;
    if (currentRunId === runId) {
      currentRunFavorite = savedFavorite;
      if (currentRun) currentRun.favorite = savedFavorite;
      runFavoriteKnown = true;
      renderRunFavorite();
    }
    renderRuns(listedRuns);
  } catch (error) {
    message(currentRunId === runId ? runMessage : runsMessage, error.message, "error");
    button.disabled = false;
  }
}

async function loadRunFavorite(runId) {
  runFavoriteKnown = false;
  renderRunFavorite();
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
    if (currentRunId !== runId) return;
    const run = data.run || data;
    currentRunFavorite = run.favorite === true;
    if (currentRun) currentRun.favorite = currentRunFavorite;
    runFavoriteKnown = true;
    renderRunFavorite();
  } catch (error) {
    if (currentRunId === runId) message(runMessage, error.message, "error");
  }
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
  if (Array.isArray(run.executed_steps)) return new Set(taskIds(run.executed_steps));
  if (Array.isArray(run.steps)) {
    return new Set(run.steps
      .filter((step) => step && String(step.status || "").toLowerCase() !== "missing")
      .map((step) => step.step_id || step.task_id)
      .filter(Boolean));
  }
  if (run.steps && typeof run.steps === "object") {
    return new Set(Object.entries(run.steps)
      .filter(([, step]) => step && String(step.status || "").toLowerCase() !== "missing")
      .map(([stepId]) => stepId));
  }
  return details.size ? new Set(details.keys()) : null;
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
  const failed = states.filter((status) => ["failed", "timed_out"].includes(status)).length;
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
    card.id = `run-step-${encodeURIComponent(id)}`;
    card.dataset.status = status;
    const heading = el("div", "rt-step-heading");
    heading.append(el("strong", "", id));
    heading.append(el("span", "rt-step-state", statusName(status)));
    const depends = Array.isArray(task.depends_on) ? task.depends_on : [];
    heading.append(el("span", "rt-step-deps", depends.length ? `连接：${depends.join("、")}` : "起始步骤"));
    if (canRetryStep(run, step)) {
      const retryButton = el("button", "text-button rt-step-retry", "重试此步骤");
      retryButton.type = "button";
      retryButton.disabled = retryingStepId === id;
      retryButton.addEventListener("click", () => retryRunStep(currentRunId, id));
      heading.append(retryButton);
    }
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
    renderStepAttempts(card, stepAttempts(run, id, step));
    runSteps.append(card);
  }
  if (!tasks.length) {
    runProgressSummary.textContent = "该运行没有可显示的工作流步骤。";
    runSteps.append(el("p", "rt-copy", "该运行没有可显示的工作流步骤。"));
  }
  scrollToRunStepFromHash();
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

function runLogFilters() {
  return {
    stepIds: [...runLogStepFilter.selectedOptions].map((option) => option.value).filter(Boolean),
    status: runLogStatusFilter.value,
    level: runLogLevelFilter.value,
    keywords: runLogKeywordFilter.value.split(",").map((keyword) => keyword.trim()).filter(Boolean),
  };
}

function runLogFilterQuery() {
  const { stepIds, status, level, keywords } = runLogFilters();
  const params = new URLSearchParams();
  for (const stepId of stepIds) params.append("step", stepId);
  if (status) params.set("status", status);
  if (level && level !== "all") params.set("level", level);
  for (const keyword of keywords) params.append("keyword", keyword);
  return params.toString();
}

function runLogsUrl(runId, format = "") {
  const query = runLogFilterQuery();
  const path = `/api/run-replay/${encodeURIComponent(runId)}/logs${format ? `.${format}` : ""}`;
  return query ? `${path}?${query}` : path;
}

function runReportMarkdownUrl(runId) {
  const query = runLogFilterQuery();
  const path = `/api/run-replay/${encodeURIComponent(runId)}/report.md`;
  return query ? `${path}?${query}` : path;
}

function rawRunLogsUrl(runId) {
  return `/api/run-replay/${encodeURIComponent(runId)}/logs`;
}

function updateRunLogExportLinks() {
  const enabled = runLogsAvailable && Boolean(currentRunId);
  if (currentRunId) runReportMarkdownLink.href = runReportMarkdownUrl(currentRunId);
  for (const [link, format] of [[runLogsJsonLink, "json"], [runLogsMarkdownLink, "md"]]) {
    if (enabled) {
      link.href = runLogsUrl(currentRunId, format);
      link.removeAttribute("aria-disabled");
      link.removeAttribute("tabindex");
    } else {
      link.removeAttribute("href");
      link.setAttribute("aria-disabled", "true");
      link.setAttribute("tabindex", "-1");
    }
  }
}

function resetRunLogs() {
  runLogsRequestId += 1;
  runLogContextGeneration += 1;
  runLogsAvailable = false;
  runLogStepFilter.replaceChildren();
  runLogStatusFilter.value = "";
  runLogLevelFilter.value = "all";
  runLogKeywordFilter.value = "";
  for (const control of runLogsForm.elements) control.disabled = true;
  runLogsResults.replaceChildren();
  runLogsEmpty.hidden = true;
  message(runLogsMessage, "");
  updateRunLogExportLinks();
}

function populateRunLogStepFilter(run) {
  const tasks = workflowTasks(run);
  const taskById = new Map(tasks.map((task) => [taskStepId(task), task]));
  const stepIds = tasks.map(taskStepId).filter(Boolean);
  for (const stepId of stepMap(run).keys()) {
    if (!taskById.has(stepId)) stepIds.push(stepId);
  }
  runLogStepFilter.replaceChildren();
  for (const stepId of stepIds) {
    const task = taskById.get(stepId);
    const option = document.createElement("option");
    option.value = stepId;
    option.textContent = task?.name && task.name !== stepId ? `${task.name}（${stepId}）` : stepId;
    runLogStepFilter.append(option);
  }
}

function appendRunLogValue(card, label, value) {
  const section = el("section", "rt-run-log-entry");
  section.append(el("strong", "", label));
  section.append(el("pre", "", formatJson(value)));
  card.append(section);
}

function runLogLevel(step) {
  const level = String(step.level || "").toLowerCase();
  if (["error", "warning", "info"].includes(level)) return level;
  const status = String(step.status || "").toLowerCase();
  if (["failed", "timed_out", "rejected"].includes(status)) return "error";
  if (["skipped", "cancelled", "awaiting_approval", "awaiting_input"].includes(status)) return "warning";
  return "info";
}

function runLogContextText(steps, errorIndex) {
  return steps.map((step, index) => {
    const marker = index === errorIndex ? "【错误步骤】" : "【相邻步骤】";
    const fields = [
      `step_id：${step.step_id ?? "未记录"}`,
      `status：${step.status ?? "未记录"}`,
      `error：${formatJson(step.error)}`,
      `input：${formatJson(step.input)}`,
      `output：${formatJson(step.output)}`,
    ];
    return `${marker}\n${fields.join("\n")}`;
  }).join("\n\n");
}

async function copyRunLogContext(runId, stepId, button, feedback) {
  if (!runId || currentRunId !== runId) return;
  const generation = runLogContextGeneration;
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = "正在读取原始日志…";
  message(feedback, "正在读取未筛选的原始日志…");
  try {
    const data = await request(rawRunLogsUrl(runId));
    if (generation !== runLogContextGeneration || currentRunId !== runId) return;
    const result = data.logs || data.result || data;
    const allSteps = Array.isArray(result)
      ? result
      : Array.isArray(result?.steps)
        ? result.steps
        : [];
    const errorIndex = allSteps.findIndex((step) => step?.step_id === stepId);
    if (errorIndex < 0) throw new Error("原始日志中找不到此步骤，无法生成上下文。");
    const contextSteps = allSteps.slice(Math.max(0, errorIndex - 1), Math.min(allSteps.length, errorIndex + 2));
    const copyText = runLogContextText(contextSteps, errorIndex - Math.max(0, errorIndex - 1));
    if (!navigator.clipboard?.writeText) {
      throw new Error("当前浏览器不支持剪贴板写入，请在安全页面中重试或检查浏览器权限。");
    }
    await navigator.clipboard.writeText(copyText);
    if (generation === runLogContextGeneration && currentRunId === runId) {
      message(feedback, "已复制错误步骤及原始日志中的前后相邻步骤。");
    }
  } catch (error) {
    if (generation === runLogContextGeneration && currentRunId === runId) {
      message(feedback, `复制失败：${error.message || "请检查浏览器剪贴板权限后重试。"}`, "error");
    }
  } finally {
    if (button.isConnected && generation === runLogContextGeneration && currentRunId === runId) {
      button.disabled = false;
      button.textContent = originalText;
    }
  }
}

function renderRunLogs(result) {
  runLogsResults.replaceChildren();
  const steps = Array.isArray(result)
    ? result
    : Array.isArray(result?.steps)
      ? result.steps
      : [];
  runLogsEmpty.hidden = steps.length > 0;
  for (const step of steps) {
    const card = el("article", "rt-run-log");
    const level = runLogLevel(step);
    card.dataset.level = level;
    card.dataset.status = String(step.status || "").toLowerCase();
    const heading = el("div", "rt-run-log-heading");
    heading.append(el("strong", "", step.step_id || step.task_id || "未知步骤"));
    heading.append(el("span", "rt-step-state", statusName(step.status)));
    if (step.duration_ms !== undefined && step.duration_ms !== null) {
      heading.append(el("span", "rt-step-deps", `耗时：${step.duration_ms} 毫秒`));
    }
    card.append(heading);
    if (step.input !== undefined) appendRunLogValue(card, "输入", step.input);
    if (step.output !== undefined) appendRunLogValue(card, "输出", step.output);
    if (step.error !== undefined && step.error !== null && step.error !== "") {
      appendRunLogValue(card, "错误", step.error);
    }
    for (const [key, label] of [["input_artifact", "输入产物"], ["output_artifact", "输出产物"]]) {
      if (step[key]) appendRunLogValue(card, label, step[key]);
    }
    if (level === "error") {
      const actions = el("div", "rt-run-log-actions");
      const copyButton = el("button", "text-button", "复制错误及前后文");
      copyButton.type = "button";
      const copyFeedback = el("p", "message rt-message rt-run-log-copy-message");
      copyFeedback.setAttribute("role", "status");
      copyFeedback.setAttribute("aria-live", "polite");
      copyFeedback.hidden = true;
      copyButton.addEventListener("click", () => {
        void copyRunLogContext(currentRunId, step.step_id, copyButton, copyFeedback);
      });
      actions.append(copyButton);
      card.append(actions, copyFeedback);
    }
    runLogsResults.append(card);
  }
  if (steps.length) message(runLogsMessage, `找到 ${result?.match_count ?? steps.length} 个匹配步骤。`);
  else message(runLogsMessage, "");

  const generatedPaths = result?.generated_output_paths;
  if (Array.isArray(generatedPaths) && generatedPaths.length) {
    const paths = el("section", "rt-run-log-paths");
    paths.append(el("strong", "", "已生成成果路径"));
    const list = el("ul");
    for (const path of generatedPaths) list.append(el("li", "", path));
    paths.append(list);
    runLogsResults.append(paths);
  }
}

async function loadRunLogs() {
  if (!runLogsAvailable || !currentRunId) return;
  const runId = currentRunId;
  const requestId = ++runLogsRequestId;
  runLogsSubmit.disabled = true;
  runLogsEmpty.hidden = true;
  runLogsResults.replaceChildren();
  message(runLogsMessage, "正在加载步骤日志…");
  updateRunLogExportLinks();
  try {
    const data = await request(runLogsUrl(runId));
    if (requestId !== runLogsRequestId || currentRunId !== runId) return;
    const result = data.logs || data.result || data;
    renderRunLogs(result);
  } catch (error) {
    if (requestId === runLogsRequestId && currentRunId === runId) {
      runLogsEmpty.hidden = true;
      message(runLogsMessage, error.message, "error");
    }
  } finally {
    if (requestId === runLogsRequestId && currentRunId === runId) {
      runLogsSubmit.disabled = false;
    }
  }
}

function enableRunLogs(run) {
  runLogsAvailable = true;
  populateRunLogStepFilter(run);
  for (const control of runLogsForm.elements) control.disabled = false;
  updateRunLogExportLinks();
  void loadRunLogs();
}

async function retryRunStep(runId, stepId) {
  if (!runId || currentRunId !== runId || retryingStepId !== null) return;
  const step = stepMap(currentRun).get(stepId);
  if (!step || !canRetryStep(currentRun, step)) return;

  retryingStepId = stepId;
  renderSteps(currentRun);
  message(runMessage, `正在重试步骤 ${stepId}…`);
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}/retry`, {
      method: "POST",
      body: JSON.stringify({ step_id: stepId }),
    });
    if (currentRunId !== runId) return;
    if (!data.run || typeof data.run !== "object") {
      throw new Error("重试响应中缺少运行详情。");
    }

    currentRun = data.run;
    const status = String(currentRun.status || "").toLowerCase();
    updateRunHeader(currentRun, runId);
    renderSteps(currentRun);
    renderApproval(currentRun);
    renderHumanInput(currentRun);
    savePanel.hidden = status !== "succeeded";
    if (status === "succeeded") {
      saveName.value = `${currentRun.workflow?.name || "新工作流"}（复用）`;
      saveDescription.value = "";
      renderVariableChoices(currentRun);
    }
    if (isTerminal(status)) updateResultLink(runId);
    message(runMessage, status === "succeeded"
      ? `步骤 ${stepId} 已重试完成。`
      : status === "failed" || status === "timed_out"
        ? `步骤 ${stepId} 重试后仍未完成。`
        : "步骤重试已提交，进度会自动更新。");
    if (!isTerminal(status)) await refreshProgress(runId);
  } catch (error) {
    if (currentRunId === runId) message(runMessage, error.message, "error");
  } finally {
    if (currentRunId === runId) {
      retryingStepId = null;
      renderSteps(currentRun);
    }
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
  if (typeof run.favorite === "boolean") {
    currentRunFavorite = run.favorite;
    runFavoriteKnown = true;
  }
  renderRunFavorite();
  runTitle.textContent = run.workflow?.name || `运行 ${runId.slice(0, 8)}`;
  runSubtitle.textContent = `运行编号：${run.run_id || runId}`;
  runStatus.textContent = statusName(run.status);
  runStatus.dataset.status = run.status || "";
  retryFailedOpen.hidden = String(run.status || "").toLowerCase() !== "failed";
  const encodedRunId = encodeURIComponent(run.run_id || runId);
  runReportMarkdownLink.href = runReportMarkdownUrl(run.run_id || runId);
  runReportHtmlLink.href = `/api/run-replay/${encodedRunId}/report.html`;
}

function resetRunReportPreview() {
  runReportPreviewRequestId += 1;
  runReportPreview.hidden = true;
  runReportPreviewButton.disabled = false;
  runReportPreviewButton.textContent = "预览当前筛选 Markdown 报告";
  runReportPreviewButton.setAttribute("aria-expanded", "false");
  runReportPreviewContent.textContent = "";
  message(runReportPreviewMessage, "");
}

async function toggleRunReportPreview() {
  if (!runReportPreview.hidden) {
    runReportPreview.hidden = true;
    runReportPreviewButton.setAttribute("aria-expanded", "false");
    runReportPreviewButton.textContent = "预览当前筛选 Markdown 报告";
    return;
  }

  runReportPreview.hidden = false;
  runReportPreviewButton.setAttribute("aria-expanded", "true");
  runReportPreviewButton.textContent = "隐藏 Markdown 报告";

  const runId = currentRunId;
  if (!runId) return;
  const requestId = ++runReportPreviewRequestId;
  message(runReportPreviewMessage, "正在加载 Markdown 报告…");
  try {
    const response = await fetch(runReportMarkdownUrl(runId));
    const markdown = await response.text();
    if (!response.ok) {
      let error = markdown || "Markdown 报告加载失败。";
      try { error = JSON.parse(markdown).error || error; } catch {}
      throw new Error(error);
    }
    if (requestId !== runReportPreviewRequestId || currentRunId !== runId) return;
    runReportPreviewContent.textContent = markdown;
    message(runReportPreviewMessage, "");
  } catch (error) {
    if (requestId === runReportPreviewRequestId && currentRunId === runId) {
      message(runReportPreviewMessage, error.message, "error");
    }
  }
}

function updateResultLink(runId) {
  runResultLink.href = `/run-replay/${encodeURIComponent(runId)}#steps-title`;
  runResultLink.hidden = false;
}

async function loadFinalRun(runId) {
  try {
    const data = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
    if (currentRunId !== runId) return false;
    currentRun = data.run || data;
    updateRunHeader(currentRun, runId);
    renderSteps(currentRun);
    renderApproval(currentRun);
    renderHumanInput(currentRun);
    if (isTerminal(String(currentRun.status || "").toLowerCase())) enableRunLogs(currentRun);
    else resetRunLogs();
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
    if (currentRunId === runId) {
      savePanel.hidden = true;
      message(runMessage, `运行已结束，完整运行记录暂时无法加载，正在重试：${error.message}`, "error");
    }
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
    if (status === "awaiting_approval" || status === "awaiting_input") {
      const result = await request(`/api/run-replay/${encodeURIComponent(runId)}`);
      currentRun = result.run || result;
      updateRunHeader(currentRun, runId);
      renderSteps(currentRun);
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
  closeRetryFailedDialog();
  compareRequestId += 1;
  if (progressTimer) clearTimeout(progressTimer);
  progressTimer = null;
  currentRunId = runId;
  resetRunLogs();
  resetRunReportPreview();
  lastScrolledStepHash = "";
  currentRun = null;
  retryFailedOpen.hidden = true;
  currentRunFavorite = false;
  runFavoriteKnown = false;
  renderRunFavorite();
  progressLoading = false;
  retryingStepId = null;
  runsView.hidden = true;
  runView.hidden = false;
  savePanel.hidden = true;
  runResultLink.hidden = true;
  runComparePanel.hidden = false;
  compareResults.hidden = true;
  compareReportLinks.hidden = true;
  resetCompareReportPreview();
  message(compareMessage, "");
  loadCompareRuns();
  message(runMessage, "正在读取运行进度…");
  loadRunFavorite(runId);
  return refreshProgress(runId);
}

document.querySelector("#approval-record").addEventListener("click", () => submitApproval("comment"));
document.querySelector("#approval-approve").addEventListener("click", () => submitApproval("approve"));
document.querySelector("#approval-reject").addEventListener("click", () => submitApproval("reject"));
humanInputForm.addEventListener("submit", submitHumanInput);
runLogsForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void loadRunLogs();
});
runLogsForm.addEventListener("reset", () => {
  window.setTimeout(() => {
    if (!runLogsAvailable) return;
    updateRunLogExportLinks();
    void loadRunLogs();
  }, 0);
});
runLogStepFilter.addEventListener("change", updateRunLogExportLinks);
runLogStatusFilter.addEventListener("change", updateRunLogExportLinks);
runLogLevelFilter.addEventListener("change", updateRunLogExportLinks);
runLogKeywordFilter.addEventListener("input", updateRunLogExportLinks);
document.querySelector("#run-refresh")?.addEventListener("click", () => {
  if (currentRunId) refreshProgress(currentRunId);
});
runFavoriteToggle.addEventListener("click", () => {
  setRunFavorite(currentRunId, !currentRunFavorite, runFavoriteToggle);
});
runsFavoritesFilter.addEventListener("click", () => {
  favoritesOnly = !favoritesOnly;
  runsFavoritesFilter.setAttribute("aria-pressed", String(favoritesOnly));
  runsFavoritesFilter.textContent = favoritesOnly ? "显示全部" : "只看收藏";
  loadRuns();
});
compareRunSelect.addEventListener("change", () => {
  compareRequestId += 1;
  compareRunButton.disabled = compareRunSelect.disabled || !compareRunSelect.value;
  compareResults.hidden = true;
  compareReportLinks.hidden = true;
  resetCompareReportPreview();
  message(compareMessage, "");
});
compareRunButton.addEventListener("click", compareSelectedRun);
compareReportPreviewButton.addEventListener("click", toggleCompareReportPreview);
runReportPreviewButton.addEventListener("click", toggleRunReportPreview);
retryFailedOpen.addEventListener("click", openRetryFailedDialog);
retryFailedClose.addEventListener("click", closeRetryFailedDialog);
retryFailedForm.addEventListener("submit", submitRetryFailed);
retryFailedDialog.addEventListener("cancel", resetRetryFailedDialog);
retryFailedDialog.addEventListener("close", resetRetryFailedDialog);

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
