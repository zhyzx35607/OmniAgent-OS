const workflowsView = document.querySelector("#workflows-view");
const editorView = document.querySelector("#editor-view");
const workflowsList = document.querySelector("#workflows-list");
const workflowsEmpty = document.querySelector("#workflows-empty");
const workflowsMessage = document.querySelector("#workflows-message");
const editorTitle = document.querySelector("#editor-title");
const editorSubtitle = document.querySelector("#editor-subtitle");
const workflowRunHistory = document.querySelector("#workflow-run-history");
const editorSource = document.querySelector("#editor-source");
const editorForm = document.querySelector("#editor-form");
const editorName = document.querySelector("#editor-name");
const editorDescription = document.querySelector("#editor-description");
const editorConcurrency = document.querySelector("#editor-concurrency");
const editorTasks = document.querySelector("#editor-tasks");
const editorConditionSteps = document.querySelector("#editor-condition-steps");
const editorApprovalAdd = document.querySelector("#editor-approval-add");
const editorApprovalSteps = document.querySelector("#editor-approval-steps");
const editorHumanInputAdd = document.querySelector("#editor-human-input-add");
const editorHumanInputAfter = document.querySelector("#editor-human-input-after");
const editorHumanInputSteps = document.querySelector("#editor-human-input-steps");
const editorInputFields = document.querySelector("#editor-input-fields");
const editorFieldAdd = document.querySelector("#editor-field-add");
const editorMessage = document.querySelector("#editor-message");
const executeForm = document.querySelector("#execute-form");
const executeFields = document.querySelector("#execute-fields");
const executeMessage = document.querySelector("#execute-message");
const executeBatch = document.querySelector("#execute-batch");
const editorSave = document.querySelector("#editor-save");
const executeSubmit = document.querySelector("#execute-submit");
const saveTemplateOpen = document.querySelector("#save-template-open");
const saveTemplateDialog = document.querySelector("#save-template-dialog");
const saveTemplateForm = document.querySelector("#save-template-form");
const saveTemplateName = document.querySelector("#template-name");
const saveTemplateDescription = document.querySelector("#template-description");
const saveTemplateTags = document.querySelector("#template-tags");
const saveTemplateMessage = document.querySelector("#save-template-message");
const saveTemplateSubmit = document.querySelector("#save-template-submit");
let currentWorkflow = null;
let currentWorkflowIsNew = false;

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

function closeSaveTemplateDialog() {
  if (typeof saveTemplateDialog?.close === "function") saveTemplateDialog.close();
  else saveTemplateDialog?.removeAttribute("open");
}

function safeJson(value) {
  return JSON.stringify(value, null, 2);
}

function fieldList(workflow) {
  const fields = workflow.input_fields ?? workflow.fields ?? [];
  return Array.isArray(fields) ? fields : [];
}

function workflowTasks(workflow = currentWorkflow) {
  return Array.isArray(workflow?.tasks) ? workflow.tasks : [];
}

function taskId(task) {
  return task?.id || task?.task_id || "";
}

function editorTaskList() {
  try {
    const tasks = JSON.parse(editorTasks.value);
    return Array.isArray(tasks) ? tasks.filter((task) => task && typeof task === "object") : [];
  } catch {
    return [];
  }
}

function isApprovalTask(task) {
  return task?.payload?.type === "approval";
}

function isHumanInputTask(task) {
  return task?.payload?.type === "human_input";
}

function refreshHumanInputSourceOptions() {
  const selected = editorHumanInputAfter.value;
  const tasks = editorTaskList();
  const options = [el("option", "", "工作流开头")];
  options[0].value = "";
  for (const task of tasks) {
    const id = taskId(task);
    if (!id) continue;
    const option = el("option", "", `${task.name || id}（${id}）`);
    option.value = id;
    options.push(option);
  }
  editorHumanInputAfter.replaceChildren(...options);
  if (tasks.some((task) => taskId(task) === selected)) {
    editorHumanInputAfter.value = selected;
  } else {
    editorHumanInputAfter.value = taskId(tasks[tasks.length - 1]) || "";
  }
}

function renderHumanInputEditor() {
  editorHumanInputSteps.replaceChildren();
  let tasks;
  try {
    tasks = JSON.parse(editorTasks.value);
  } catch {
    editorHumanInputSteps.append(el("p", "rt-copy", "任务定义 JSON 有效后可配置人工输入步骤。"));
    return;
  }
  if (!Array.isArray(tasks)) return;
  const humanInputs = tasks
    .map((task, index) => ({ task, index }))
    .filter(({ task }) => isHumanInputTask(task));
  if (!humanInputs.length) {
    editorHumanInputSteps.append(el("p", "rt-copy", "当前工作流没有人工输入步骤。"));
    return;
  }
  for (const { task, index } of humanInputs) {
    const card = el("article", "rt-human-input-step-card");
    const heading = el("div", "rt-field-card-heading");
    heading.append(el("strong", "", `人工输入：${taskId(task) || `第 ${index + 1} 步`}`));
    const remove = el("button", "text-button rt-human-input-remove", "移除步骤");
    remove.type = "button";
    remove.dataset.taskIndex = String(index);
    heading.append(remove);
    card.append(heading);

    const promptLabel = el("label", "field-label", "填写说明");
    const prompt = el("textarea", "rt-input");
    prompt.rows = 3;
    prompt.required = true;
    prompt.value = task.payload.prompt || "";
    prompt.placeholder = "说明需要填写或修改的内容。";
    prompt.dataset.taskIndex = String(index);
    prompt.dataset.humanInputPrompt = "true";
    promptLabel.append(prompt);
    card.append(promptLabel);

    const defaultLabel = el("label", "rt-human-input-default");
    const usePrevious = el("input");
    usePrevious.type = "checkbox";
    usePrevious.checked = task.payload.default_from_previous === true;
    usePrevious.dataset.taskIndex = String(index);
    usePrevious.dataset.humanInputDefault = "true";
    defaultLabel.append(usePrevious, el("span", "", "将上一步输出作为文本框默认内容"));
    card.append(defaultLabel);
    editorHumanInputSteps.append(card);
  }
}

function addHumanInputTask() {
  let tasks;
  try {
    tasks = JSON.parse(editorTasks.value);
  } catch (error) {
    throw new Error(`任务定义 JSON 无效：${error.message}`);
  }
  if (!Array.isArray(tasks)) throw new Error("任务定义必须是 JSON 数组。");
  const sourceId = editorHumanInputAfter.value;
  const sourceIndex = sourceId ? tasks.findIndex((task) => taskId(task) === sourceId) : -1;
  if (sourceId && sourceIndex < 0) throw new Error("插入位置已不存在，请重新选择。");
  const ids = new Set(tasks.map(taskId).filter(Boolean));
  let suffix = 1;
  while (ids.has(`human_input_${suffix}`)) suffix += 1;
  const id = `human_input_${suffix}`;
  const task = {
    id,
    depends_on: sourceId ? [sourceId] : [],
    required_capabilities: [],
    deadline_seconds: null,
    max_attempts: 1,
    payload: {
      type: "human_input",
      prompt: "请检查并填写后续步骤需要使用的正文。",
      default_from_previous: Boolean(sourceId),
    },
  };
  if (sourceId) {
    for (const downstream of tasks) {
      if (!Array.isArray(downstream.depends_on) || !downstream.depends_on.includes(sourceId)) continue;
      downstream.depends_on = [...new Set(downstream.depends_on.map((dependency) => (
        dependency === sourceId ? id : dependency
      )))];
    }
  } else {
    for (const downstream of tasks) {
      if (downstream.depends_on === undefined
        || (Array.isArray(downstream.depends_on) && downstream.depends_on.length === 0)) {
        downstream.depends_on = [id];
      }
    }
  }
  tasks.splice(sourceIndex + 1, 0, task);
  editorTasks.value = safeJson(tasks);
  editorTasks.dispatchEvent(new Event("input", { bubbles: true }));
  editorHumanInputAfter.value = id;
}

function renderConditionEditor() {
  editorConditionSteps.replaceChildren();
  let tasks;
  try {
    tasks = JSON.parse(editorTasks.value);
  } catch {
    editorConditionSteps.append(el("p", "rt-copy", "任务定义 JSON 有效后可配置条件分支。"));
    return;
  }
  if (!Array.isArray(tasks) || !tasks.length) {
    editorConditionSteps.append(el("p", "rt-copy", "添加任务后可为步骤设置执行条件。"));
    return;
  }

  for (const [index, task] of tasks.entries()) {
    const condition = task?.payload?.condition;
    const card = el("article", "rt-condition-step-card");
    card.dataset.taskIndex = String(index);
    const heading = el("div", "rt-field-card-heading");
    heading.append(el("strong", "", `步骤：${task?.name || taskId(task) || `第 ${index + 1} 步`}`));
    card.append(heading);

    const sourceLabel = el("label", "field-label", "根据哪个步骤的结果执行");
    const sourceSelect = el("select", "rt-input");
    sourceSelect.dataset.conditionField = "task";
    const noCondition = el("option", "", "始终执行");
    noCondition.value = "";
    sourceSelect.append(noCondition);
    const precedingTaskIds = tasks.slice(0, index).map(taskId).filter(Boolean);
    if (condition?.task && !precedingTaskIds.includes(condition.task)) {
      const sourceIndex = tasks.findIndex((candidate) => taskId(candidate) === condition.task);
      const reason = sourceIndex < 0 ? "任务编号不存在" : "来源步骤需位于当前步骤之前";
      const missing = el("option", "", `${condition.task}（${reason}）`);
      missing.value = condition.task;
      sourceSelect.append(missing);
    }
    for (const sourceTask of tasks.slice(0, index)) {
      const sourceId = taskId(sourceTask);
      if (!sourceId) continue;
      const option = el("option", "", `${sourceTask.name || sourceId}（${sourceId}）`);
      option.value = sourceId;
      sourceSelect.append(option);
    }
    sourceSelect.value = condition?.task || "";
    sourceLabel.append(sourceSelect);
    card.append(sourceLabel);

    const stateLabel = el("label", "field-label", "来源步骤结果");
    const stateSelect = el("select", "rt-input");
    stateSelect.dataset.conditionField = "state";
    for (const [state, label] of [["succeeded", "成功时执行"], ["failed", "失败时执行"]]) {
      const option = el("option", "", label);
      option.value = state;
      stateSelect.append(option);
    }
    stateSelect.value = condition?.state || "succeeded";
    stateSelect.disabled = !sourceSelect.value;
    stateLabel.append(stateSelect);
    card.append(stateLabel);
    editorConditionSteps.append(card);
  }
}

function renderApprovalEditor() {
  editorApprovalSteps.replaceChildren();
  let tasks;
  try {
    tasks = JSON.parse(editorTasks.value);
  } catch {
    editorApprovalSteps.append(el("p", "rt-copy", "任务定义 JSON 有效后可配置人工确认步骤。"));
    return;
  }
  if (!Array.isArray(tasks)) return;
  const approvals = tasks
    .map((task, index) => ({ task, index }))
    .filter(({ task }) => isApprovalTask(task));
  if (!approvals.length) {
    editorApprovalSteps.append(el("p", "rt-copy", "当前工作流没有人工确认步骤。"));
    return;
  }
  for (const { task, index } of approvals) {
    const card = el("article", "rt-approval-step-card");
    const heading = el("div", "rt-field-card-heading");
    heading.append(el("strong", "", `确认步骤：${taskId(task) || `第 ${index + 1} 步`}`));
    const remove = el("button", "text-button rt-approval-remove", "移除步骤");
    remove.type = "button";
    remove.dataset.taskIndex = String(index);
    heading.append(remove);
    card.append(heading);
    const promptLabel = el("label", "field-label", "确认提示");
    const prompt = el("textarea", "rt-input");
    prompt.rows = 3;
    prompt.required = true;
    prompt.value = task.payload.prompt || "";
    prompt.placeholder = "说明需要检查的结果，以及确认后将继续执行什么。";
    prompt.dataset.taskIndex = String(index);
    prompt.dataset.approvalPrompt = "true";
    promptLabel.append(prompt);
    card.append(promptLabel);
    editorApprovalSteps.append(card);
  }
}

function addApprovalTask() {
  let tasks;
  try {
    tasks = JSON.parse(editorTasks.value);
  } catch (error) {
    throw new Error(`任务定义 JSON 无效：${error.message}`);
  }
  if (!Array.isArray(tasks)) throw new Error("任务定义必须是 JSON 数组。");
  const ids = new Set(tasks.map(taskId).filter(Boolean));
  let suffix = 1;
  while (ids.has(`approval_${suffix}`)) suffix += 1;
  tasks.push({
    id: `approval_${suffix}`,
    depends_on: [...ids],
    required_capabilities: [],
    deadline_seconds: null,
    max_attempts: 1,
    payload: {
      type: "approval",
      prompt: "请检查上一步结果，确认后继续执行。",
    },
  });
  editorTasks.value = safeJson(tasks);
  editorTasks.dispatchEvent(new Event("input", { bubbles: true }));
}

function renderWorkflows(items) {
  workflowsList.replaceChildren();
  workflowsEmpty.hidden = items.length > 0;
  for (const workflow of items) {
    const card = el("article", "card rt-card");
    const heading = el("div", "rt-card-heading");
    const copy = el("div");
    copy.append(el("h2", "", workflow.name || "未命名工作流"));
    copy.append(el("p", "", workflow.description || "从成功运行建立的可重复使用流程。"));
    heading.append(copy);
    const link = el("a", "primary-button", "打开并运行");
    link.href = `/run-workflows/${encodeURIComponent(workflow.id)}`;
    heading.append(link);
    card.append(heading);
    const meta = el("div", "rt-meta");
    meta.append(el("span", "", `步骤：${workflowTasks(workflow).length}`));
    meta.append(el("span", "", `输入字段：${fieldList(workflow).length}`));
    if (workflow.source_run_id && workflow.source_run_id !== workflow.id) {
      const source = el("a", "", "查看来源运行");
      source.href = `/run-replay/${encodeURIComponent(workflow.source_run_id)}`;
      meta.append(source);
    } else if (workflow.source_run_id === workflow.id) {
      meta.append(el("span", "", "手动创建"));
    }
    card.append(meta);
    workflowsList.append(card);
  }
}

async function loadWorkflows() {
  message(workflowsMessage, "正在加载工作流…");
  try {
    const data = await request("/api/run-workflows");
    renderWorkflows(Array.isArray(data.workflows) ? data.workflows : []);
    message(workflowsMessage, "");
  } catch (error) {
    message(workflowsMessage, error.message, "error");
  }
}

function optionRows(card) {
  return [...card.querySelectorAll(".rt-field-option")].map((row) => ({
    label: row.querySelector('[data-option="label"]').value.trim(),
    valueText: row.querySelector('[data-option="value"]').value.trim(),
  }));
}

function rawDefaultValue(card) {
  const control = card.querySelector('[data-field="default"]');
  if (control.tagName !== "SELECT") return control.value;
  if (control.value === "") return "";
  const row = optionRows(card)[Number(control.value)];
  return row?.valueText || "";
}

function addTaskOptions(select, selectedTaskId) {
  select.replaceChildren();
  const tasks = editorTaskList();
  const ids = tasks.map(taskId).filter(Boolean);
  if (selectedTaskId && !ids.includes(selectedTaskId)) {
    const missing = el("option", "", `${selectedTaskId}（任务编号不存在）`);
    missing.value = selectedTaskId;
    select.append(missing);
  }
  for (const id of ids) {
    const task = tasks.find((item) => taskId(item) === id);
    const option = el("option", "", `${task.name || id}（${id}）`);
    option.value = id;
    select.append(option);
  }
  if (!ids.length && !selectedTaskId) {
    const empty = el("option", "", "请先在任务定义中添加任务");
    empty.value = "";
    select.append(empty);
  }
  select.value = selectedTaskId || ids[0] || "";
}

function parseOptionValue(raw, index) {
  let value;
  try {
    value = JSON.parse(raw);
  } catch {
    throw new Error(`选项 ${index + 1} 的值必须是 JSON 字符串、数字或布尔值。`);
  }
  if (!["string", "number", "boolean"].includes(typeof value) ||
      (typeof value === "number" && !Number.isFinite(value))) {
    throw new Error(`选项 ${index + 1} 的值必须是字符串、有限数字或布尔值。`);
  }
  return value;
}

function editorDefaultControl(kind, options, rawDefault) {
  let control;
  if (kind === "select") {
    control = el("select", "rt-input rt-field-default");
    control.append(new Option("不设置默认值", ""));
    for (const [index, option] of options.entries()) {
      let label = option.label || `选项 ${index + 1}`;
      try {
        const value = JSON.parse(option.valueText);
        if (rawDefault !== "" && typeof value === typeof JSON.parse(rawDefault) && value === JSON.parse(rawDefault)) {
          control.value = String(index);
        }
      } catch {
        // The option editor reports malformed values when the workflow is saved.
      }
      const element = el("option", "", label);
      element.value = String(index);
      control.append(element);
    }
    if (rawDefault !== "" && control.value === "") {
      try {
        const defaultValue = JSON.parse(rawDefault);
        const selected = options.findIndex((option) => {
          try {
            const value = JSON.parse(option.valueText);
            return typeof value === typeof defaultValue && value === defaultValue;
          } catch {
            return false;
          }
        });
        if (selected >= 0) control.value = String(selected);
      } catch {
        // Keep the empty option selected until the user chooses a valid default.
      }
    }
  } else if (kind === "number") {
    control = el("input", "rt-input rt-field-default");
    control.type = "number";
    control.step = "any";
    control.value = rawDefault;
  } else if (kind === "json" || kind === "textarea") {
    control = el("textarea", "rt-input rt-field-default");
    control.rows = 2;
    control.value = rawDefault;
  } else {
    control = el("input", "rt-input rt-field-default");
    control.type = "text";
    control.value = rawDefault;
  }
  control.dataset.field = "default";
  return control;
}

function defaultForKindChange(rawValue, fromKind, toKind) {
  if (rawValue === "" || fromKind === toKind) return rawValue;
  if ((toKind === "text" || toKind === "textarea") && (fromKind === "select" || fromKind === "json")) {
    try {
      const value = JSON.parse(rawValue);
      return typeof value === "string" ? value : safeJson(value);
    } catch {
      return rawValue;
    }
  }
  if (toKind === "json" && (fromKind === "text" || fromKind === "textarea")) {
    return safeJson(rawValue);
  }
  if (toKind === "select" && (fromKind === "text" || fromKind === "textarea")) {
    return safeJson(rawValue);
  }
  if (toKind === "number" && (fromKind === "select" || fromKind === "json")) {
    try {
      const value = JSON.parse(rawValue);
      return typeof value === "number" && Number.isFinite(value) ? String(value) : "";
    } catch {
      return "";
    }
  }
  return rawValue;
}

function editorDefaultValue(field) {
  if (field.defaultRaw !== undefined) return field.defaultRaw;
  if (field.default === null || field.default === undefined) return "";
  if (field.kind === "text" || field.kind === "textarea") return String(field.default);
  return safeJson(field.default);
}

function createOptionRow(option = {}) {
  const row = el("div", "rt-field-option");
  const label = el("input", "rt-input");
  label.type = "text";
  label.placeholder = "显示名称";
  label.setAttribute("aria-label", "选项显示名称");
  label.dataset.option = "label";
  label.value = option.label || "";
  const value = el("input", "rt-input");
  value.type = "text";
  value.placeholder = '值，例如 "summary"、1 或 true';
  value.setAttribute("aria-label", "选项值");
  value.dataset.option = "value";
  value.value = option.valueText ?? safeJson(option.value ?? "");
  const remove = el("button", "text-button rt-option-remove", "删除");
  remove.type = "button";
  row.append(label, value, remove);
  return row;
}

function createEditorField(field = {}, index = editorInputFields.children.length) {
  const options = field.optionsRaw || (field.options || []).map((option) => ({
    label: option.label,
    valueText: safeJson(option.value),
  }));
  const defaultValue = editorDefaultValue(field);
  const card = el("article", "rt-input-field-card");
  const heading = el("div", "rt-field-card-heading");
  heading.append(el("strong", "", `输入字段 ${index + 1}`));
  const remove = el("button", "text-button rt-field-remove", "删除字段");
  remove.type = "button";
  heading.append(remove);
  card.append(heading);

  const top = el("div", "rt-field-editor-grid");
  const taskLabel = el("label", "field-label", "关联任务");
  const taskSelect = el("select", "rt-input");
  taskSelect.dataset.field = "task_id";
  addTaskOptions(taskSelect, field.task_id || field.taskId || "");
  taskLabel.append(taskSelect);
  top.append(taskLabel);
  for (const [key, labelText, value] of [
    ["name", "字段编号", field.name || ""],
    ["label", "字段名称", field.label || field.name || ""],
  ]) {
    const label = el("label", "field-label", labelText);
    const input = el("input", "rt-input");
    input.type = "text";
    input.dataset.field = key;
    input.required = true;
    input.value = value;
    label.append(input);
    top.append(label);
  }
  const kindLabel = el("label", "field-label", "输入类型");
  const kindSelect = el("select", "rt-input");
  kindSelect.dataset.field = "kind";
  for (const [kind, label] of [["text", "单行文本"], ["textarea", "多行文本"], ["number", "数字"], ["select", "下拉选项"], ["json", "JSON"]]) {
    const option = el("option", "", label);
    option.value = kind;
    kindSelect.append(option);
  }
  kindSelect.value = field.kind || "json";
  kindLabel.append(kindSelect);
  top.append(kindLabel);
  card.append(top);

  const descriptionLabel = el("label", "field-label", "填写说明");
  const description = el("textarea", "rt-input");
  description.rows = 2;
  description.dataset.field = "description";
  description.value = field.description || "";
  descriptionLabel.append(description);
  card.append(descriptionLabel);

  const requiredLabel = el("label", "rt-required-toggle");
  const required = el("input", "");
  required.type = "checkbox";
  required.dataset.field = "required";
  required.checked = field.required === true;
  requiredLabel.append(required, el("span", "", "必填"));
  card.append(requiredLabel);

  const defaultLabel = el("label", "field-label rt-field-default-wrap", "默认值");
  defaultLabel.append(editorDefaultControl(kindSelect.value, options, defaultValue));
  const defaultHint = el("span", "rt-hint-inline", "留空时使用任务中保存的输入；选项类型的默认值从选项中选择。");
  defaultLabel.append(defaultHint);
  card.append(defaultLabel);

  const optionsSection = el("section", "rt-field-options");
  optionsSection.hidden = kindSelect.value !== "select";
  const optionsHeading = el("div", "rt-field-options-heading");
  optionsHeading.append(el("strong", "", "下拉选项"));
  const addOption = el("button", "text-button rt-option-add", "添加选项");
  addOption.type = "button";
  optionsHeading.append(addOption);
  optionsSection.append(optionsHeading);
  const optionList = el("div", "rt-field-option-list");
  for (const option of options) optionList.append(createOptionRow(option));
  optionsSection.append(optionList);
  card.append(optionsSection);
  card.dataset.fieldIndex = String(index);
  card.dataset.kind = kindSelect.value;
  editorInputFields.append(card);
  return card;
}

function renumberEditorFields() {
  for (const [index, card] of [...editorInputFields.children].entries()) {
    card.dataset.fieldIndex = String(index);
    card.querySelector(".rt-field-card-heading strong").textContent = `输入字段 ${index + 1}`;
  }
}

function readEditorCard(card) {
  const read = (key) => card.querySelector(`[data-field="${key}"]`);
  const kind = read("kind").value;
  const options = optionRows(card);
  const field = {
    task_id: read("task_id").value,
    name: read("name").value.trim(),
    label: read("label").value.trim(),
    description: read("description").value.trim(),
    kind,
    required: read("required").checked,
    default: null,
    options: [],
  };
  if (kind === "select") {
    if (!options.length) throw new Error(`字段“${field.label || field.name}”至少需要一个下拉选项。`);
    field.options = options.map((option, index) => {
      if (!option.label) throw new Error(`字段“${field.label || field.name}”的第 ${index + 1} 个选项缺少名称。`);
      return { label: option.label, value: parseOptionValue(option.valueText, index) };
    });
    const selected = read("default").value;
    if (selected !== "") field.default = field.options[Number(selected)].value;
  } else {
    const value = read("default").value;
    if (value !== "") {
      if (kind === "number") {
        field.default = Number(value);
        if (!Number.isFinite(field.default)) throw new Error(`字段“${field.label || field.name}”的默认值必须是数字。`);
      } else if (kind === "json") {
        try { field.default = JSON.parse(value); }
        catch { throw new Error(`字段“${field.label || field.name}”的默认值不是有效 JSON。`); }
      } else {
        field.default = value;
      }
    }
  }
  return field;
}

function refreshEditorTaskOptions() {
  for (const card of editorInputFields.querySelectorAll(".rt-input-field-card")) {
    const select = card.querySelector('[data-field="task_id"]');
    const selected = select.value;
    addTaskOptions(select, selected);
  }
}

function renderInputFieldEditor(fields) {
  editorInputFields.replaceChildren();
  fields.forEach((field, index) => createEditorField(field, index));
}

function runControl(field, index, workflow) {
  const kind = field.kind || "json";
  const task = workflowTasks(workflow).find((item) => taskId(item) === (field.task_id || field.taskId));
  const initialValue = field.default !== null && field.default !== undefined
    ? field.default
    : task?.payload && Object.hasOwn(task.payload, "input") ? task.payload.input : null;
  let input;
  if (kind === "select") {
    input = el("select", "rt-input rt-execute-value");
    input.append(new Option("请选择…", ""));
    for (const [optionIndex, option] of (field.options || []).entries()) {
      const element = el("option", "", option.label);
      element.value = String(optionIndex);
      input.append(element);
      if (initialValue !== null && typeof initialValue === typeof option.value && initialValue === option.value) {
        input.value = String(optionIndex);
      }
    }
    input.dataset.options = JSON.stringify(field.options || []);
    if (field.required) input.required = true;
  } else if (kind === "number") {
    input = el("input", "rt-input rt-execute-value");
    input.type = "number";
    input.step = "any";
    if (initialValue !== null && initialValue !== undefined && initialValue !== "") input.value = String(initialValue);
    if (field.required) input.required = true;
  } else if (kind === "textarea" || kind === "json") {
    input = el("textarea", "rt-input rt-execute-value");
    input.rows = kind === "json" ? 4 : 3;
    if (initialValue !== null && initialValue !== undefined) {
      input.value = kind === "json" ? safeJson(initialValue) : String(initialValue);
    }
    input.placeholder = kind === "json" ? "输入有效 JSON" : "请输入内容";
    if (field.required) input.required = true;
  } else {
    input = el("input", "rt-input rt-execute-value");
    input.type = "text";
    if (initialValue !== null && initialValue !== undefined) input.value = String(initialValue);
    input.placeholder = "请输入内容";
    if (field.required) input.required = true;
  }
  const taskIdValue = field.task_id || field.taskId || "";
  input.id = `execute-field-${index + 1}`;
  input.dataset.taskId = taskIdValue;
  input.dataset.kind = kind;
  return input;
}

function renderExecuteFields(workflow) {
  executeFields.replaceChildren();
  const fields = fieldList(workflow);
  if (!fields.length) {
    executeFields.append(el("p", "field-hint", "此工作流未配置输入字段，将使用已保存的参数运行。"));
    return;
  }
  for (const [index, field] of fields.entries()) {
    const group = el("div", "rt-execute-field");
    const label = el("label", "field-label", `${field.label || field.name || "输入字段"}${field.required ? "（必填）" : ""}`);
    const input = runControl(field, index, workflow);
    label.htmlFor = input.id;
    group.append(label, input);
    if (field.description) group.append(el("p", "rt-execute-description", field.description));
    executeFields.append(group);
  }
}

function showEditor(workflow) {
  currentWorkflow = workflow;
  workflowsView.hidden = true;
  editorView.hidden = false;
  editorSave.textContent = currentWorkflowIsNew ? "创建工作流" : "保存修改";
  saveTemplateOpen.disabled = currentWorkflowIsNew;
  executeSubmit.disabled = currentWorkflowIsNew || !workflowTasks(workflow).length;
  editorTitle.textContent = workflow.name || "工作流编辑器";
  editorSubtitle.textContent = `工作流编号：${workflow.id}`;
  workflowRunHistory.href = `/run-replay?workflow_id=${encodeURIComponent(workflow.id)}`;
  workflowRunHistory.hidden = currentWorkflowIsNew;
  executeBatch.href = `/table-runs?workflow_id=${encodeURIComponent(workflow.id)}`;
  editorSource.textContent = workflow.source_run_id === workflow.id
    ? "手动创建工作流"
    : workflow.source_run_id ? `来源运行：${workflow.source_run_id}` : "可编辑工作流";
  editorName.value = workflow.name || "";
  editorDescription.value = workflow.description || "";
  editorConcurrency.value = workflow.max_concurrency || 1;
  editorTasks.value = safeJson(workflow.tasks || []);
  refreshHumanInputSourceOptions();
  renderConditionEditor();
  renderApprovalEditor();
  renderHumanInputEditor();
  renderInputFieldEditor(fieldList(workflow));
  renderExecuteFields(workflow);
}

async function loadWorkflow(workflowId) {
  message(editorMessage, "正在加载工作流…");
  try {
    const data = await request(`/api/run-workflows/${encodeURIComponent(workflowId)}`);
    const workflow = data.workflow || data;
    currentWorkflowIsNew = false;
    showEditor(workflow);
    message(editorMessage, "");
  } catch (error) {
    workflowsView.hidden = false;
    editorView.hidden = true;
    await loadWorkflows();
    message(workflowsMessage, error.message, "error");
  }
}

function createWorkflowDraft() {
  const id = `manual_${crypto.randomUUID()}`;
  currentWorkflowIsNew = true;
  showEditor({
    schema_version: 1,
    id,
    name: "新建工作流",
    description: "",
    source_run_id: id,
    max_concurrency: 1,
    tasks: [],
    input_fields: [],
  });
  message(editorMessage, "添加任务并保存后即可运行工作流。");
}

function collectEditedWorkflow() {
  let tasks;
  try {
    tasks = JSON.parse(editorTasks.value);
  } catch (error) {
    throw new Error(`任务定义 JSON 无效：${error.message}`);
  }
  if (!Array.isArray(tasks)) throw new Error("任务定义必须是 JSON 数组。");
  for (const [index, task] of tasks.entries()) {
    const condition = task?.payload?.condition;
    if (condition === undefined || condition === null) continue;
    if (!condition || typeof condition !== "object" || Array.isArray(condition)) {
      throw new Error(`步骤“${taskId(task) || "未命名步骤"}”的条件配置无效。`);
    }
    const sourceIndex = tasks.findIndex((candidate) => taskId(candidate) === condition.task);
    if (!condition.task || sourceIndex < 0 || sourceIndex >= index) {
      throw new Error(`步骤“${taskId(task) || "未命名步骤"}”的条件来源必须是前置步骤。`);
    }
    if (!["succeeded", "failed"].includes(condition.state)) {
      throw new Error(`步骤“${taskId(task) || "未命名步骤"}”的条件结果必须是成功或失败。`);
    }
    if (task.depends_on !== undefined && !Array.isArray(task.depends_on)) {
      throw new Error(`步骤“${taskId(task) || "未命名步骤"}”的依赖关系必须是数组。`);
    }
    task.depends_on = task.depends_on || [];
    if (!task.depends_on.includes(condition.task)) task.depends_on.push(condition.task);
  }
  for (const prompt of editorApprovalSteps.querySelectorAll("[data-approval-prompt]")) {
    const index = Number(prompt.dataset.taskIndex);
    const task = tasks[index];
    const value = prompt.value.trim();
    if (!value) throw new Error(`确认步骤“${taskId(task) || `第 ${index + 1} 步`}”需要填写确认提示。`);
    task.payload = { ...(task.payload || {}), prompt: value };
  }
  for (const prompt of editorHumanInputSteps.querySelectorAll("[data-human-input-prompt]")) {
    const index = Number(prompt.dataset.taskIndex);
    const task = tasks[index];
    const value = prompt.value.trim();
    if (!value) throw new Error(`人工输入步骤“${taskId(task) || `第 ${index + 1} 步`}”需要填写说明。`);
    task.payload = { ...(task.payload || {}), prompt: value };
  }
  for (const usePrevious of editorHumanInputSteps.querySelectorAll("[data-human-input-default]")) {
    const task = tasks[Number(usePrevious.dataset.taskIndex)];
    if (task) task.payload = { ...(task.payload || {}), default_from_previous: usePrevious.checked };
  }
  const inputFields = [...editorInputFields.querySelectorAll(".rt-input-field-card")].map(readEditorCard);
  const taskIds = new Set(tasks.map(taskId).filter(Boolean));
  const names = new Set();
  const assignedTasks = new Set();
  for (const field of inputFields) {
    if (!field.task_id || !taskIds.has(field.task_id)) throw new Error(`字段“${field.label || field.name}”关联的任务不存在。`);
    if (!/^[A-Za-z][A-Za-z0-9_-]{0,127}$/.test(field.name)) throw new Error(`字段编号“${field.name}”格式无效，请使用英文字母开头的字母、数字、下划线或连字符。`);
    if (!field.label) throw new Error(`字段“${field.name}”需要填写名称。`);
    if (names.has(field.name)) throw new Error(`字段编号“${field.name}”重复。`);
    if (assignedTasks.has(field.task_id)) throw new Error(`任务“${field.task_id}”只能关联一个输入字段。`);
    names.add(field.name);
    assignedTasks.add(field.task_id);
  }
  const concurrency = Number(editorConcurrency.value);
  if (!Number.isInteger(concurrency) || concurrency < 1) throw new Error("最大并发数必须是正整数。");
  return {
    ...currentWorkflow,
    name: editorName.value.trim(),
    description: editorDescription.value.trim(),
    max_concurrency: concurrency,
    tasks,
    input_fields: inputFields,
  };
}

editorInputFields.addEventListener("change", (event) => {
  if (!event.target.matches('[data-field="kind"]')) return;
  const card = event.target.closest(".rt-input-field-card");
  const nextCard = card.nextElementSibling;
  const previousKind = card.dataset.kind;
  const state = {
    task_id: card.querySelector('[data-field="task_id"]').value,
    name: card.querySelector('[data-field="name"]').value,
    label: card.querySelector('[data-field="label"]').value,
    description: card.querySelector('[data-field="description"]').value,
    required: card.querySelector('[data-field="required"]').checked,
    kind: event.target.value,
    defaultRaw: defaultForKindChange(rawDefaultValue(card), previousKind, event.target.value),
    optionsRaw: optionRows(card),
  };
  const index = [...editorInputFields.children].indexOf(card);
  card.remove();
  const replacement = createEditorField(state, index);
  if (nextCard) editorInputFields.insertBefore(replacement, nextCard);
  renumberEditorFields();
});

editorInputFields.addEventListener("click", (event) => {
  if (event.target.closest(".rt-field-remove")) {
    event.target.closest(".rt-input-field-card").remove();
    renumberEditorFields();
  } else if (event.target.closest(".rt-option-add")) {
    const card = event.target.closest(".rt-input-field-card");
    const options = card.querySelector(".rt-field-option-list");
    const index = options.children.length + 1;
    options.append(createOptionRow({ label: `选项 ${index}`, value: `option_${index}` }));
  } else if (event.target.closest(".rt-option-remove")) {
    event.target.closest(".rt-field-option").remove();
  }
});

editorTasks.addEventListener("input", () => {
  refreshHumanInputSourceOptions();
  refreshEditorTaskOptions();
  renderConditionEditor();
  renderApprovalEditor();
  renderHumanInputEditor();
});
editorConditionSteps.addEventListener("change", (event) => {
  if (!event.target.matches("[data-condition-field]")) return;
  const card = event.target.closest(".rt-condition-step-card");
  const tasks = editorTaskList();
  const task = tasks[Number(card.dataset.taskIndex)];
  if (!task) return;
  const source = card.querySelector('[data-condition-field="task"]').value;
  const state = card.querySelector('[data-condition-field="state"]').value;
  if (!source) {
    if (task.payload && Object.hasOwn(task.payload, "condition")) {
      task.payload = { ...task.payload };
      delete task.payload.condition;
    }
  } else {
    task.payload = { ...(task.payload || {}), condition: { task: source, state } };
    if (task.depends_on !== undefined && !Array.isArray(task.depends_on)) {
      message(editorMessage, `步骤“${taskId(task) || "未命名步骤"}”的依赖关系必须是数组。`, "error");
      return;
    }
    task.depends_on = task.depends_on || [];
    if (!task.depends_on.includes(source)) task.depends_on.push(source);
  }
  editorTasks.value = safeJson(tasks);
  editorTasks.dispatchEvent(new Event("input", { bubbles: true }));
});
editorApprovalSteps.addEventListener("input", (event) => {
  if (!event.target.matches("[data-approval-prompt]")) return;
  const tasks = editorTaskList();
  const task = tasks[Number(event.target.dataset.taskIndex)];
  if (!task) return;
  task.payload = { ...(task.payload || {}), prompt: event.target.value };
  editorTasks.value = safeJson(tasks);
});
editorApprovalAdd.addEventListener("click", () => {
  try {
    addApprovalTask();
    message(editorMessage, "已添加人工确认步骤，请填写确认提示并设置后续步骤依赖。", "success");
  } catch (error) {
    message(editorMessage, error.message, "error");
  }
});
editorHumanInputSteps.addEventListener("input", (event) => {
  if (!event.target.matches("[data-human-input-prompt]")) return;
  const tasks = editorTaskList();
  const task = tasks[Number(event.target.dataset.taskIndex)];
  if (!task) return;
  task.payload = { ...(task.payload || {}), prompt: event.target.value };
  editorTasks.value = safeJson(tasks);
});
editorHumanInputSteps.addEventListener("change", (event) => {
  if (!event.target.matches("[data-human-input-default]")) return;
  const tasks = editorTaskList();
  const task = tasks[Number(event.target.dataset.taskIndex)];
  if (!task) return;
  task.payload = { ...(task.payload || {}), default_from_previous: event.target.checked };
  editorTasks.value = safeJson(tasks);
});
editorHumanInputAdd.addEventListener("click", () => {
  try {
    addHumanInputTask();
    message(editorMessage, "已插入人工输入步骤，并将直接下游步骤接续到该步骤。", "success");
  } catch (error) {
    message(editorMessage, error.message, "error");
  }
});
editorHumanInputSteps.addEventListener("click", (event) => {
  const remove = event.target.closest(".rt-human-input-remove");
  if (!remove) return;
  const tasks = editorTaskList();
  const index = Number(remove.dataset.taskIndex);
  const task = tasks[index];
  if (!Number.isInteger(index) || index < 0 || index >= tasks.length || !isHumanInputTask(task)) return;
  const removedId = taskId(task);
  const priorDependencies = Array.isArray(task.depends_on) ? task.depends_on : [];
  for (const downstream of tasks) {
    if (!Array.isArray(downstream.depends_on) || !downstream.depends_on.includes(removedId)) continue;
    downstream.depends_on = [...new Set(downstream.depends_on.flatMap((dependency) => (
      dependency === removedId ? priorDependencies : [dependency]
    )))];
  }
  tasks.splice(index, 1);
  editorTasks.value = safeJson(tasks);
  editorTasks.dispatchEvent(new Event("input", { bubbles: true }));
});
editorApprovalSteps.addEventListener("click", (event) => {
  const remove = event.target.closest(".rt-approval-remove");
  if (!remove) return;
  const tasks = editorTaskList();
  const index = Number(remove.dataset.taskIndex);
  if (!Number.isInteger(index) || index < 0 || index >= tasks.length) return;
  tasks.splice(index, 1);
  editorTasks.value = safeJson(tasks);
  editorTasks.dispatchEvent(new Event("input", { bubbles: true }));
});
editorFieldAdd.addEventListener("click", () => {
  const index = editorInputFields.children.length;
  const usedNames = new Set([...editorInputFields.querySelectorAll('[data-field="name"]')].map((input) => input.value.trim()));
  const assignedTasks = new Set([...editorInputFields.querySelectorAll('[data-field="task_id"]')].map((select) => select.value));
  const tasks = editorTaskList();
  let nameIndex = 1;
  while (usedNames.has(`input_${nameIndex}`)) nameIndex += 1;
  const task = tasks.find((item) => !assignedTasks.has(taskId(item))) || tasks[0];
  createEditorField({
    task_id: task ? taskId(task) : "",
    name: `input_${nameIndex}`,
    label: `输入字段 ${index + 1}`,
    kind: "text",
    required: false,
    options: [],
  }, index);
  renumberEditorFields();
});

editorForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentWorkflow || editorSave.disabled) return;
  editorSave.disabled = true;
  try {
    const workflow = collectEditedWorkflow();
    if (!workflow.name) throw new Error("请填写工作流名称。");
    const isNew = currentWorkflowIsNew;
    const data = await request(
      isNew ? "/api/run-workflows" : `/api/run-workflows/${encodeURIComponent(currentWorkflow.id)}`,
      { method: isNew ? "POST" : "PUT", body: JSON.stringify({ workflow }) },
    );
    currentWorkflowIsNew = false;
    showEditor(data.workflow || workflow);
    if (isNew) window.history.replaceState(null, "", `/run-workflows/${encodeURIComponent(workflow.id)}`);
    message(editorMessage, isNew ? "工作流已创建。" : "工作流已保存。", "success");
  } catch (error) {
    message(editorMessage, error.message, "error");
  } finally {
    editorSave.disabled = false;
  }
});

document.querySelector("#save-template-open")?.addEventListener("click", () => {
  if (!currentWorkflow || !saveTemplateDialog) return;
  saveTemplateName.value = `${editorName.value.trim() || currentWorkflow.name} 模板`;
  saveTemplateDescription.value = editorDescription.value.trim();
  saveTemplateTags.value = "";
  message(saveTemplateMessage, "");
  if (typeof saveTemplateDialog.showModal === "function") saveTemplateDialog.showModal();
  else saveTemplateDialog.setAttribute("open", "");
  saveTemplateName.focus();
});

document.querySelector("#save-template-close")?.addEventListener("click", () => {
  closeSaveTemplateDialog();
});

saveTemplateForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentWorkflow || saveTemplateSubmit.disabled) return;
  const name = saveTemplateName.value.trim();
  if (!name) {
    message(saveTemplateMessage, "请填写模板名称。", "error");
    return;
  }
  saveTemplateSubmit.disabled = true;
  message(saveTemplateMessage, "正在保存工作流并创建模板…");
  try {
    const workflow = collectEditedWorkflow();
    const updated = await request(`/api/run-workflows/${encodeURIComponent(currentWorkflow.id)}`, {
      method: "PUT", body: JSON.stringify({ workflow }),
    });
    currentWorkflow = updated.workflow || workflow;
    showEditor(currentWorkflow);
    const tags = saveTemplateTags.value.split(/[，,]/).map((tag) => tag.trim()).filter(Boolean);
    await request("/api/workflow-templates", {
      method: "POST",
      body: JSON.stringify({ workflow_id: currentWorkflow.id, name,
        description: saveTemplateDescription.value.trim(), tags }),
    });
    closeSaveTemplateDialog();
    message(editorMessage, "模板已保存，可在模板库中查看。", "success");
  } catch (error) {
    message(saveTemplateMessage, error.message, "error");
  } finally {
    saveTemplateSubmit.disabled = false;
  }
});

function collectValues() {
  const values = {};
  for (const input of executeFields.querySelectorAll(".rt-execute-value")) {
    if (input.value === "") continue;
    let value;
    if (input.dataset.kind === "json") {
      try { value = JSON.parse(input.value); }
      catch { throw new Error(`“${input.closest(".rt-execute-field").querySelector("label").textContent}”必须填写有效 JSON。`); }
    } else if (input.dataset.kind === "number") {
      value = Number(input.value);
      if (!Number.isFinite(value)) throw new Error("数字字段必须填写有限数字。");
    } else if (input.dataset.kind === "select") {
      const options = JSON.parse(input.dataset.options || "[]");
      value = options[Number(input.value)]?.value;
    } else {
      value = input.value;
    }
    values[input.dataset.taskId] = value;
  }
  return values;
}

executeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentWorkflow || executeSubmit.disabled) return;
  executeSubmit.disabled = true;
  message(executeMessage, "正在启动工作流…");
  try {
    const data = await request(`/api/run-workflows/${encodeURIComponent(currentWorkflow.id)}/runs`, {
      method: "POST", body: JSON.stringify({ values: collectValues() }),
    });
    const run = data.run || data;
    if (!run.run_id) throw new Error("服务端没有返回运行编号。");
    window.location.assign(`/run-replay/${encodeURIComponent(run.run_id)}`);
  } catch (error) {
    message(executeMessage, error.message, "error");
  } finally {
    executeSubmit.disabled = false;
  }
});

document.querySelector("#workflows-refresh")?.addEventListener("click", loadWorkflows);
document.querySelector("#workflow-create")?.addEventListener("click", () => {
  window.location.assign("/run-workflows?new=1");
});
const workflowMatch = window.location.pathname.match(/^\/run-workflows\/([A-Za-z0-9_-]+)\/?$/);
if (workflowMatch) loadWorkflow(workflowMatch[1]);
else if (new URLSearchParams(window.location.search).get("new") === "1") createWorkflowDraft();
else loadWorkflows();
