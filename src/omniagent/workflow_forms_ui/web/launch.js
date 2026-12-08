const workflowId = decodeURIComponent(location.pathname.split("/").filter(Boolean).at(-1) || "");
const workflowName = document.querySelector("#workflow-name");
const workflowDescription = document.querySelector("#workflow-description");
const configureLink = document.querySelector("#configure-link");
const launchForm = document.querySelector("#launch-form");
const fieldList = document.querySelector("#field-list");
const launchButton = document.querySelector("#submit-form");
const approveButton = document.querySelector("#approve-form-run");
const message = document.querySelector("#form-message");
const runResult = document.querySelector("#run-result");
let submittedValues;

configureLink.href = `/workflow-forms/${encodeURIComponent(workflowId)}/configure`;

async function request(path, options) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options?.headers || {}) },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || "请求未完成。");
  return payload;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function showMessage(text, kind = "info") {
  message.textContent = text;
  message.className = `message ${kind}`;
  message.hidden = !text;
}

function renderField(field, index) {
  const wrapper = element("div", "user-field");
  const controlId = `workflow-input-${index}`;
  const label = element("label", "user-field-label", field.label || field.variable);
  label.htmlFor = controlId;
  if (field.required) label.append(element("span", "required-mark", "必填"));

  let input;
  if (field.kind === "textarea") {
    input = document.createElement("textarea");
    input.rows = 5;
  } else if (field.kind === "number") {
    input = document.createElement("input");
    input.type = "number";
    input.step = "any";
  } else if (field.kind === "select") {
    input = document.createElement("select");
    const placeholder = element("option", "", "请选择");
    placeholder.value = "";
    input.append(placeholder);
    for (const option of Array.isArray(field.options) ? field.options : []) {
      if (!option || typeof option.value !== "string") continue;
      const choice = element("option", "", option.label || option.value);
      choice.value = option.value;
      input.append(choice);
    }
  } else {
    input = document.createElement("input");
    input.type = "text";
  }
  input.id = controlId;
  input.name = field.variable;
  input.required = Boolean(field.required);
  input.value = field.default === undefined || field.default === null ? "" : String(field.default);
  wrapper.append(label, input);
  if (field.description) wrapper.append(element("p", "field-hint", field.description));
  return wrapper;
}

function collectValues(fields) {
  const values = {};
  for (const field of fields) {
    const input = launchForm.elements.namedItem(field.variable);
    if (!input || !input.checkValidity()) {
      input?.reportValidity();
      throw new Error(`请检查“${field.label || field.variable}”字段。`);
    }
    if (field.kind === "number" && input.value !== "") {
      values[field.variable] = Number(input.value);
    } else {
      values[field.variable] = input.value;
    }
  }
  return values;
}

function statusLabel(status) {
  return ({
    completed: "已完成",
    running: "运行中",
    approval_required: "等待审批",
    queued: "等待运行",
    failed: "运行失败",
  })[status] || `运行状态：${status || "已提交"}`;
}

async function submitRun(approved) {
  approveButton.disabled = true;
  launchButton.disabled = true;
  if (approved && !runResult.hidden) {
    document.querySelector("#run-status").textContent = "正在批准并启动…";
  } else {
    showMessage("正在提交工作流…");
  }
  try {
    const result = await request(`/api/workflow-forms/${encodeURIComponent(workflowId)}/runs`, {
      method: "POST",
      body: JSON.stringify({ values: submittedValues, ...(approved ? { approved: true } : {}) }),
    });
    const approvalRequired = result.status === "approval_required";
    if (!approvalRequired && !result.run_id) throw new Error("提交结果中没有运行编号。");
    const fallbackUrl = `/folder-tasks?run_id=${encodeURIComponent(result.run_id || "")}`;
    const detailUrl = typeof result.task_url === "string"
      && result.task_url.startsWith("/folder-tasks?run_id=")
      ? result.task_url
      : fallbackUrl;
    document.querySelector("#run-status").textContent = statusLabel(result.status);
    document.querySelector("#result-eyebrow").textContent = approvalRequired
      ? "需要审批"
      : "真实运行已创建";
    document.querySelector("#run-id").textContent = result.run_id || "";
    document.querySelector("#run-id-line").hidden = approvalRequired;
    const runLink = document.querySelector("#run-link");
    runLink.href = detailUrl;
    runLink.hidden = approvalRequired;
    const approvalNote = document.querySelector("#approval-note");
    approvalNote.hidden = !approvalRequired;
    if (approvalRequired) {
      const reason = result.decision?.reason || result.approval_reason;
      approvalNote.textContent = reason
        ? `当前工作流需要审批才能继续。审批原因：${reason}。批准后会继续启动同一组输入。`
        : "当前工作区策略要求先批准此工作流。确认后会继续启动同一组输入。";
    }
    approveButton.hidden = !approvalRequired;
    approveButton.disabled = !approvalRequired;
    runResult.hidden = false;
    launchForm.hidden = true;
    showMessage("");
    if (result.status === "completed") {
      const redirectNote = document.querySelector("#redirect-note");
      redirectNote.hidden = false;
      window.setTimeout(() => location.assign(detailUrl), 1200);
    }
  } catch (error) {
    const errorMessage = error.message || "工作流启动失败，请检查输入后重试。";
    if (approved && !runResult.hidden) {
      document.querySelector("#run-status").textContent = statusLabel("approval_required");
      const approvalNote = document.querySelector("#approval-note");
      approvalNote.textContent = `批准后启动失败：${errorMessage}`;
      approvalNote.hidden = false;
    } else {
      showMessage(errorMessage, "error");
      launchButton.disabled = false;
    }
    approveButton.disabled = false;
  }
}

async function load() {
  if (!/^[A-Za-z0-9_-]+$/.test(workflowId)) throw new Error("工作流编号无效。");
  const [detail, formPayload] = await Promise.all([
    request(`/api/task-recipes/${encodeURIComponent(workflowId)}`),
    request(`/api/workflow-forms/${encodeURIComponent(workflowId)}`),
  ]);
  const recipe = detail.recipe;
  const form = formPayload.form;
  workflowName.textContent = recipe.name;
  workflowDescription.textContent = recipe.description || "填写工作流需要的内容并启动一次新运行。";
  const fields = Array.isArray(form?.fields) ? form.fields : [];
  if (!fields.length) {
    fieldList.append(element("p", "empty-state", "此工作流还没有可填写的表单字段，请先配置表单。"));
    launchButton.disabled = true;
    return;
  }
  fields.forEach((field, index) => fieldList.append(renderField(field, index)));
  launchButton.disabled = false;
  launchForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!launchForm.reportValidity()) return;
    try {
      submittedValues = collectValues(fields);
      await submitRun(false);
    } catch (error) {
      showMessage(error.message || "工作流启动失败，请检查输入后重试。", "error");
    }
  });
  approveButton.addEventListener("click", () => submitRun(true));
}

load().catch((error) => {
  workflowName.textContent = "无法打开工作流表单";
  showMessage(error.message || "请确认此工作流已经配置表单。", "error");
  fieldList.append(element("p", "empty-state", "返回工作流设置页，配置字段后再试。"));
  launchButton.disabled = true;
});
