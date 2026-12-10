const workflowsView = document.querySelector("#workflows-view");
const editorView = document.querySelector("#editor-view");
const workflowsList = document.querySelector("#workflows-list");
const workflowsEmpty = document.querySelector("#workflows-empty");
const workflowsMessage = document.querySelector("#workflows-message");
const editorTitle = document.querySelector("#editor-title");
const editorSubtitle = document.querySelector("#editor-subtitle");
const editorSource = document.querySelector("#editor-source");
const editorForm = document.querySelector("#editor-form");
const editorName = document.querySelector("#editor-name");
const editorDescription = document.querySelector("#editor-description");
const editorConcurrency = document.querySelector("#editor-concurrency");
const editorTasks = document.querySelector("#editor-tasks");
const editorFields = document.querySelector("#editor-fields");
const editorMessage = document.querySelector("#editor-message");
const executeForm = document.querySelector("#execute-form");
const executeFields = document.querySelector("#execute-fields");
const executeMessage = document.querySelector("#execute-message");
const latestRun = document.querySelector("#latest-run");
const editorSave = document.querySelector("#editor-save");
const executeSubmit = document.querySelector("#execute-submit");
const saveTemplateDialog = document.querySelector("#save-template-dialog");
const saveTemplateForm = document.querySelector("#save-template-form");
const saveTemplateName = document.querySelector("#template-name");
const saveTemplateDescription = document.querySelector("#template-description");
const saveTemplateTags = document.querySelector("#template-tags");
const saveTemplateMessage = document.querySelector("#save-template-message");
const saveTemplateSubmit = document.querySelector("#save-template-submit");
let currentWorkflow = null;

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
    meta.append(el("span", "", `步骤：${(workflow.tasks || []).length}`));
    meta.append(el("span", "", `可变输入：${fieldList(workflow).length}`));
    if (workflow.source_run_id) {
      const source = el("a", "", "查看来源运行");
      source.href = `/run-replay/${encodeURIComponent(workflow.source_run_id)}`;
      meta.append(source);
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

function renderExecuteFields(workflow) {
  executeFields.replaceChildren();
  const fields = fieldList(workflow);
  if (!fields.length) {
    executeFields.append(el("p", "field-hint", "此工作流未配置可变输入，将使用已保存的参数运行。"));
    return;
  }
  for (const field of fields) {
    const taskId = field.task_id || field.taskId;
    const name = field.name || taskId;
    const label = el("label", "field-label", `${field.label || name}（${taskId}）`);
    label.htmlFor = `execute-${name}`;
    const input = el("textarea", "rt-input rt-execute-value");
    input.id = label.htmlFor;
    input.dataset.taskId = taskId;
    input.dataset.name = name;
    input.rows = 3;
    input.placeholder = "留空使用保存的参数；也可输入 JSON 值，例如 \"新的文本\" 或 12";
    const tasks = Array.isArray(workflow.tasks) ? workflow.tasks : [];
    const task = tasks.find((item) => item.id === taskId || item.task_id === taskId);
    if (Object.hasOwn(task?.payload || {}, "input")) input.value = safeJson(task.payload.input);
    label.append(input);
    executeFields.append(label);
  }
}

function showEditor(workflow) {
  currentWorkflow = workflow;
  workflowsView.hidden = true;
  editorView.hidden = false;
  editorTitle.textContent = workflow.name || "工作流编辑器";
  editorSubtitle.textContent = `工作流编号：${workflow.id}`;
  editorSource.textContent = workflow.source_run_id ? `来源运行：${workflow.source_run_id}` : "可编辑工作流";
  editorName.value = workflow.name || "";
  editorDescription.value = workflow.description || "";
  editorConcurrency.value = workflow.max_concurrency || 1;
  editorTasks.value = safeJson(workflow.tasks || []);
  editorFields.value = safeJson(fieldList(workflow));
  renderExecuteFields(workflow);
}

async function loadWorkflow(workflowId) {
  message(editorMessage, "正在加载工作流…");
  try {
    const data = await request(`/api/run-workflows/${encodeURIComponent(workflowId)}`);
    const workflow = data.workflow || data;
    showEditor(workflow);
    message(editorMessage, "");
  } catch (error) {
    workflowsView.hidden = false;
    editorView.hidden = true;
    await loadWorkflows();
    message(workflowsMessage, error.message, "error");
  }
}

function collectEditedWorkflow() {
  let tasks;
  let inputFields;
  try {
    tasks = JSON.parse(editorTasks.value);
    inputFields = JSON.parse(editorFields.value || "[]");
  } catch (error) {
    throw new Error(`任务或输入字段 JSON 无效：${error.message}`);
  }
  if (!Array.isArray(tasks) || !Array.isArray(inputFields)) {
    throw new Error("任务和可变输入字段必须是 JSON 数组。");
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

editorForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentWorkflow || editorSave.disabled) return;
  editorSave.disabled = true;
  try {
    const workflow = collectEditedWorkflow();
    if (!workflow.name) throw new Error("请填写工作流名称。");
    const data = await request(`/api/run-workflows/${encodeURIComponent(currentWorkflow.id)}`, {
      method: "PUT", body: JSON.stringify({ workflow }),
    });
    showEditor(data.workflow || workflow);
    message(editorMessage, "工作流已保存。", "success");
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
      body: JSON.stringify({
        workflow_id: currentWorkflow.id,
        name,
        description: saveTemplateDescription.value.trim(),
        tags,
      }),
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
    if (!input.value.trim()) continue;
    let value;
    try { value = JSON.parse(input.value); }
    catch { value = input.value; }
    values[input.dataset.taskId] = value;
  }
  return values;
}

executeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!currentWorkflow || executeSubmit.disabled) return;
  executeSubmit.disabled = true;
  latestRun.hidden = true;
  message(executeMessage, "正在执行工作流…");
  try {
    const data = await request(`/api/run-workflows/${encodeURIComponent(currentWorkflow.id)}/runs`, {
      method: "POST", body: JSON.stringify({ values: collectValues() }),
    });
    const run = data.run || data;
    const status = run.status === "succeeded" ? "已成功" : run.status || "已提交";
    latestRun.replaceChildren(el("strong", "", `本次运行${status}`));
    if (run.run_id) {
      latestRun.append(el("code", "rt-run-id", `  ${run.run_id}`));
      const link = el("a", "", "查看运行详情");
      link.href = `/run-replay/${encodeURIComponent(run.run_id)}`;
      latestRun.append(link);
    }
    latestRun.hidden = false;
    message(executeMessage, run.status === "succeeded" ? "工作流已执行完成。" : "工作流运行请求已完成。", run.status === "succeeded" ? "success" : "info");
  } catch (error) {
    message(executeMessage, error.message, "error");
  } finally {
    executeSubmit.disabled = false;
  }
});

document.querySelector("#workflows-refresh")?.addEventListener("click", loadWorkflows);
const workflowMatch = window.location.pathname.match(/^\/run-workflows\/([A-Za-z0-9_-]+)\/?$/);
if (workflowMatch) loadWorkflow(workflowMatch[1]);
else loadWorkflows();
