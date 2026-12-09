const directoryInput = document.querySelector("#directory");
const extensionInput = document.querySelector("#extensions");
const workflowSelect = document.querySelector("#workflow");
const mappingPanel = document.querySelector("#mapping-panel");
const mappingList = document.querySelector("#mapping-list");
const processExistingInput = document.querySelector("#process-existing");
const statePill = document.querySelector("#inbox-state");
const recordList = document.querySelector("#record-list");
const messageBox = document.querySelector("#form-message");
const startButton = document.querySelector("#start-button");
const stopButton = document.querySelector("#stop-button");
const processExistingButton = document.querySelector("#process-existing-button");
const reprocessButton = document.querySelector("#reprocess-button");
const chooseDirectoryButton = document.querySelector("#choose-directory");

let workflows = [];
let records = [];
let config = {};
let enabled = false;
let pollHandle = null;
let requestInProgress = false;
let formDirty = false;

async function api(path, payload) {
  const response = await fetch(path, {
    method: payload === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || `请求失败（${response.status}）`);
  return value;
}

function showMessage(text, success = false) {
  messageBox.textContent = text;
  messageBox.hidden = !text;
  messageBox.classList.toggle("success", success);
}

function selectedWorkflow() {
  return workflows.find((workflow) => workflow.id === workflowSelect.value) || null;
}

function currentMapping() {
  return Object.fromEntries(
    [...mappingList.querySelectorAll("select[data-field]")]
      .filter((select) => select.value)
      .map((select) => [select.dataset.field, select.value]),
  );
}

function renderMapping(workflow, savedMapping = {}) {
  mappingList.replaceChildren();
  const fields = workflow?.fields || [];
  mappingPanel.hidden = fields.length === 0;
  for (const field of fields) {
    const row = document.createElement("div");
    row.className = "mapping-row";
    const label = document.createElement("label");
    const name = document.createElement("span");
    name.textContent = field.label || field.name;
    const variable = document.createElement("small");
    variable.className = "field-hint";
    variable.textContent = `变量 ${field.name}`;
    label.append(name, variable);
    if (field.required && (field.default == null || field.default === "")) {
      const required = document.createElement("span");
      required.className = "required";
      required.textContent = "必填";
      label.append(required);
    }
    const select = document.createElement("select");
    select.setAttribute("aria-label", `为输入字段 ${field.label || field.name} 选择文件来源`);
    select.dataset.field = field.name;
    select.add(new Option("不映射", ""));
    select.add(new Option("文件内容（UTF-8）", "content"));
    select.add(new Option("文件名", "name"));
    select.add(new Option("完整路径", "path"));
    select.value = savedMapping[field.name] || "";
    row.append(label, select);
    mappingList.append(row);
  }
}

function configFromForm() {
  return {
    workflow_id: workflowSelect.value,
    directory: directoryInput.value.trim().replace(/^['"]|['"]$/g, ""),
    extensions: extensionInput.value.split(",").map((item) => item.trim().replace(/^\./, "")).filter(Boolean),
    input_mapping: currentMapping(),
  };
}

function validateConfig(value) {
  if (!value.directory) throw new Error("请填写本机目录路径。");
  if (!value.workflow_id) throw new Error("请选择已有工作流。");
  if (!value.extensions.length) throw new Error("请至少填写一个文件扩展名。");
  const workflow = selectedWorkflow();
  const missing = (workflow?.fields || []).find((field) =>
    field.required && (field.default == null || field.default === "") && !value.input_mapping[field.name],
  );
  if (missing) throw new Error(`请为必填输入“${missing.label || missing.name}”选择文件映射。`);
}

function statusLabel(status) {
  const labels = {
    discovered: "已发现",
    pending: "等待处理",
    waiting: "等待处理",
    queued: "等待运行",
    processing: "运行中",
    running: "运行中",
    succeeded: "已完成",
    completed: "已完成",
    failed: "启动失败",
    error: "处理失败",
    skipped: "已跳过",
    ignored: "已忽略",
  };
  return labels[status] || status || "状态未知";
}

function statusStyle(status) {
  if (["running", "processing", "queued"].includes(status)) return "running";
  if (["succeeded", "completed"].includes(status)) return "succeeded";
  if (["failed", "error"].includes(status)) return "failed";
  return "pending";
}

function discoveredTime(value) {
  if (!value) return "时间未知";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(date);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function addLink(parent, label, href) {
  if (!href) return;
  const link = element("a", "", label);
  link.href = href;
  parent.append(link);
}

function renderRecords() {
  const selectedIds = new Set(
    [...recordList.querySelectorAll("input[data-record-id]:checked")].map((input) => input.dataset.recordId),
  );
  recordList.replaceChildren();
  if (!records.length) {
    recordList.append(element("p", "empty-state", "还没有处理记录。开启收件箱后，符合扩展名的文件会显示在这里。"));
    reprocessButton.disabled = true;
    return;
  }
  for (const record of records) {
    const row = element("article", "record");
    const checkCell = element("label", "record-check");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.dataset.recordId = record.id;
    const canReprocess = ["completed", "ignored"].includes(record.status);
    checkbox.disabled = !canReprocess;
    checkbox.checked = canReprocess && selectedIds.has(record.id);
    checkbox.setAttribute(
      "aria-label",
      canReprocess
        ? `选择文件 ${record.file_name || record.path} 以再次处理`
        : `${record.file_name || record.path} 当前状态不支持再次处理`,
    );
    checkbox.addEventListener("change", updateSelectionButton);
    checkCell.append(checkbox);

    const file = element("div", "record-file");
    file.append(element("strong", "", record.file_name || record.path || "未命名文件"));
    file.append(element("small", "", record.path || ""));
    const time = element("time", "record-time", discoveredTime(record.discovered_at));
    if (record.discovered_at) time.dateTime = record.discovered_at;
    const status = element("span", "record-status", statusLabel(record.status));
    status.dataset.status = statusStyle(record.status);
    const actions = element("div", "record-actions");
    addLink(actions, "运行详情", record.run_url || (record.run_id ? `/folder-tasks?run_id=${encodeURIComponent(record.run_id)}` : ""));
    addLink(actions, "查看成果", record.result_url);
    if (["failed", "error"].includes(record.status)) {
      const retry = element("button", "", "重试启动");
      retry.type = "button";
      retry.addEventListener("click", () => runRecordAction(
        record.id,
        "retry",
        "已重新提交失败文件。",
        true,
      ));
      actions.append(retry);
    }
    const details = element("div", "record-error", record.error || "");
    row.append(checkCell, file, time, status, details, actions);
    recordList.append(row);
  }
  updateSelectionButton();
}

function updateSelectionButton() {
  const selected = recordList.querySelectorAll("input[data-record-id]:checked").length;
  reprocessButton.disabled = selected === 0 || requestInProgress;
  reprocessButton.textContent = selected ? `再次处理所选文件（${selected}）` : "再次处理所选文件";
}

function renderState() {
  statePill.textContent = enabled ? "正在监听" : "已停止";
  statePill.dataset.state = enabled ? "running" : "stopped";
  startButton.hidden = enabled;
  stopButton.hidden = !enabled;
  processExistingButton.disabled = !enabled || requestInProgress;
}

function applyConfig(saved = {}) {
  config = saved || {};
  directoryInput.value = config.directory || "";
  extensionInput.value = Array.isArray(config.extensions) ? config.extensions.join(", ") : (config.extensions || "");
  workflowSelect.value = config.workflow_id || "";
  renderMapping(selectedWorkflow(), config.input_mapping || {});
  formDirty = false;
}

async function loadWorkflows() {
  const result = await api("/api/folder-inbox/workflows");
  workflows = result.workflows || [];
  workflowSelect.replaceChildren(new Option("选择已有工作流", ""));
  for (const workflow of workflows) {
    workflowSelect.add(new Option(`${workflow.name} · ${workflow.id}`, workflow.id));
  }
  if (workflows.length === 0) {
    showMessage("当前没有可用工作流。请先导入已有工作流，再返回这里设置。", false);
  }
}

async function refreshInbox(silent = false) {
  try {
    const result = await api("/api/folder-inbox");
    records = result.records || [];
    enabled = Boolean(result.enabled ?? result.running);
    if (result.config && !formDirty) applyConfig(result.config);
    renderRecords();
    renderState();
  } catch (error) {
    if (!silent) showMessage(error.message);
  }
}

async function saveConfig() {
  const value = configFromForm();
  validateConfig(value);
  await api("/api/folder-inbox/config", value);
  config = value;
  formDirty = false;
  showMessage("设置已保存。", true);
  return value;
}

async function withBusy(action) {
  if (requestInProgress) return;
  requestInProgress = true;
  startButton.disabled = true;
  stopButton.disabled = true;
  reprocessButton.disabled = true;
  processExistingButton.disabled = true;
  try {
    await action();
    await refreshInbox(true);
  } catch (error) {
    showMessage(error.message);
  } finally {
    requestInProgress = false;
    startButton.disabled = false;
    stopButton.disabled = false;
    renderState();
    updateSelectionButton();
  }
}

async function runRecordAction(id, action, successText, saveChanges = false) {
  await withBusy(async () => {
    if (saveChanges && formDirty) await saveConfig();
    await api(`/api/folder-inbox/records/${encodeURIComponent(id)}/${action}`, {});
    showMessage(successText, true);
  });
}

workflowSelect.addEventListener("change", () => renderMapping(selectedWorkflow(), {}));
document.querySelector(".setup-card").addEventListener("input", () => { formDirty = true; });
document.querySelector(".setup-card").addEventListener("change", () => { formDirty = true; });
document.querySelector("#save-button").addEventListener("click", () => withBusy(saveConfig));
startButton.addEventListener("click", () => withBusy(async () => {
  const value = await saveConfig();
  await api("/api/folder-inbox/start", { process_existing: processExistingInput.checked });
  showMessage(processExistingInput.checked ? "收件箱已开启，正在检查目录内的已有文件。" : "收件箱已开启，只处理之后放入的文件。", true);
  applyConfig(value);
}));
stopButton.addEventListener("click", () => withBusy(async () => {
  await api("/api/folder-inbox/stop", {});
  showMessage("收件箱已停止。之后新增的文件不会启动工作流。", true);
}));
processExistingButton.addEventListener("click", () => withBusy(async () => {
  if (formDirty) await saveConfig();
  await api("/api/folder-inbox/process-existing", {});
  showMessage("已开始检查目录内尚未处理的文件。", true);
}));
reprocessButton.addEventListener("click", () => withBusy(async () => {
  const selectedRecords = [...recordList.querySelectorAll("input[data-record-id]:checked")]
    .map((input) => records.find((record) => record.id === input.dataset.recordId))
    .filter(Boolean);
  const ids = selectedRecords.map((record) => record.id);
  if (ids.length === 0 || selectedRecords.some((record) => !["completed", "ignored"].includes(record.status))) {
    throw new Error("请选择已完成或已忽略的文件再次处理。");
  }
  for (const id of ids) await api(`/api/folder-inbox/records/${encodeURIComponent(id)}/reprocess`, {});
  showMessage(`已重新提交 ${ids.length} 个文件。`, true);
}));
document.querySelector("#refresh-button").addEventListener("click", () => refreshInbox());
chooseDirectoryButton.addEventListener("click", async () => {
  chooseDirectoryButton.disabled = true;
  try {
    const result = await api("/api/folder-inbox/choose-directory", {});
    if (result.cancelled || !result.directory) return;
    directoryInput.value = result.directory;
    formDirty = true;
    showMessage("已选择本机目录。请保存设置或开启收件箱。", true);
  } catch (error) {
    showMessage(error.message);
  } finally {
    chooseDirectoryButton.disabled = false;
  }
});
document.querySelector("#paste-directory").addEventListener("click", async () => {
  try {
    if (!navigator.clipboard?.readText) throw new Error("当前浏览器无法读取剪贴板，请直接粘贴路径。");
    const path = await navigator.clipboard.readText();
    if (path.trim()) {
      directoryInput.value = path.trim().replace(/^['"]|['"]$/g, "");
      formDirty = true;
      showMessage("已粘贴目录路径。请保存设置或开启收件箱。", true);
    }
  } catch (error) {
    showMessage(error.message || "请直接粘贴目录路径。");
    directoryInput.focus();
  }
});

async function initialize() {
  try {
    await loadWorkflows();
    await refreshInbox(true);
    if (pollHandle) clearInterval(pollHandle);
    pollHandle = setInterval(() => refreshInbox(true), 4000);
  } catch (error) {
    showMessage(error.message);
  }
}

initialize();
