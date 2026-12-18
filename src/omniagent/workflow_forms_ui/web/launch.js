const workflowId = decodeURIComponent(location.pathname.split("/").filter(Boolean).at(-1) || "");
const workflowName = document.querySelector("#workflow-name");
const workflowDescription = document.querySelector("#workflow-description");
const configureLink = document.querySelector("#configure-link");
const launchForm = document.querySelector("#launch-form");
const fieldList = document.querySelector("#field-list");
const launchButton = document.querySelector("#submit-form");
const approveButton = document.querySelector("#approve-form-run");
const message = document.querySelector("#form-message");
const presetSelect = document.querySelector("#preset-select");
const presetName = document.querySelector("#preset-name");
const presetMessage = document.querySelector("#preset-message");
const savePresetButton = document.querySelector("#save-preset");
const updatePresetButton = document.querySelector("#update-preset");
const copyPresetButton = document.querySelector("#copy-preset");
const deletePresetButton = document.querySelector("#delete-preset");
const runResult = document.querySelector("#run-result");
const sourceRunContext = document.querySelector("#source-run-context");
const sourceRunIdLabel = document.querySelector("#source-run-id");
const sourceRunLink = document.querySelector("#source-run-link");
const sourceRunReturn = document.querySelector("#source-run-return");
const sourceRunResultLink = document.querySelector("#source-run-result-link");
let submittedValues;
let formFields = [];
let presets = [];
let presetsBusy = false;
const sourceRunId = new URLSearchParams(location.search).get("source_run_id") || "";
let sourceRunReady = !sourceRunId;

configureLink.href = `/workflow-forms/${encodeURIComponent(workflowId)}/configure`;

async function request(path, options) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options?.headers || {}) },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(payload.error || "请求未完成。");
    error.status = response.status;
    throw error;
  }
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

function showPresetMessage(text, kind = "info") {
  presetMessage.textContent = text;
  presetMessage.className = `message preset-message ${kind}`;
  presetMessage.hidden = !text;
}

function selectedPreset() {
  return presets.find((preset) => preset.id === presetSelect.value) || null;
}

function updatePresetButtons() {
  const selected = Boolean(selectedPreset());
  savePresetButton.disabled = presetsBusy || !formFields.length;
  updatePresetButton.disabled = presetsBusy || !selected;
  copyPresetButton.disabled = presetsBusy || !selected;
  deletePresetButton.disabled = presetsBusy || !selected;
  presetSelect.disabled = presetsBusy || presets.length === 0;
  presetName.disabled = presetsBusy;
}

function setPresetsBusy(busy) {
  presetsBusy = busy;
  updatePresetButtons();
}

function renderPresets() {
  const placeholder = element("option", "", presets.length ? "不使用预设" : "暂无已保存的预设");
  placeholder.value = "";
  presetSelect.replaceChildren(placeholder);
  for (const preset of presets) {
    const option = element("option", "", preset.name);
    option.value = preset.id;
    presetSelect.append(option);
  }
  updatePresetButtons();
}

function readPresetValues(fields = formFields) {
  const values = {};
  for (const field of fields) {
    const input = launchForm.elements.namedItem(field.variable);
    if (!input) continue;
    values[field.variable] = input.value;
  }
  return values;
}

function applyPreset(preset) {
  const values = preset && typeof preset.values === "object" && preset.values !== null
    ? preset.values
    : {};
  for (const field of formFields) {
    const input = launchForm.elements.namedItem(field.variable);
    if (!input) continue;
    const value = Object.hasOwn(values, field.variable) ? values[field.variable] : field.default;
    input.value = value === undefined || value === null ? "" : String(value);
  }
}

function applyInputValues(values) {
  if (!values || typeof values !== "object" || Array.isArray(values)) return;
  for (const field of formFields) {
    const input = launchForm.elements.namedItem(field.variable);
    if (!input || !Object.hasOwn(values, field.variable)) continue;
    const value = values[field.variable];
    input.value = value === undefined || value === null ? "" : String(value);
  }
}

function presetNameValue() {
  const name = presetName.value.trim();
  if (!name) throw new Error("请填写预设名称。");
  return name;
}

async function loadPresets() {
  try {
    const payload = await request(`/api/workflow-input-presets/${encodeURIComponent(workflowId)}`);
    presets = Array.isArray(payload.presets) ? payload.presets : [];
    renderPresets();
    if (!presets.length) showPresetMessage("保存常用输入后，下次可直接选择并继续调整。");
  } catch (error) {
    presets = [];
    renderPresets();
    showPresetMessage(`输入预设暂时无法加载，仍可手动填写并运行。${error.message || ""}`, "error");
  }
}

function selectPreset(preset, { apply = true } = {}) {
  presetSelect.value = preset?.id || "";
  presetName.value = preset?.name || "";
  if (apply && preset) applyPreset(preset);
  updatePresetButtons();
}

async function saveNewPreset() {
  setPresetsBusy(true);
  showPresetMessage("正在保存预设…");
  try {
    const name = presetNameValue();
    const payload = await request(`/api/workflow-input-presets/${encodeURIComponent(workflowId)}`, {
      method: "POST",
      body: JSON.stringify({ name, values: readPresetValues() }),
    });
    if (!payload.preset) throw new Error("保存结果中没有预设信息。");
    presets.push(payload.preset);
    renderPresets();
    selectPreset(payload.preset, { apply: false });
    showPresetMessage(`已保存预设“${payload.preset.name}”。`, "success");
  } catch (error) {
    showPresetMessage(error.message || "保存预设失败，请重试。", "error");
  } finally {
    setPresetsBusy(false);
  }
}

async function updateSelectedPreset() {
  const selected = selectedPreset();
  if (!selected) return;
  setPresetsBusy(true);
  showPresetMessage("正在更新预设…");
  try {
    const name = presetNameValue();
    const payload = await request(
      `/api/workflow-input-presets/${encodeURIComponent(workflowId)}/${encodeURIComponent(selected.id)}`,
      { method: "PUT", body: JSON.stringify({ name, values: readPresetValues() }) },
    );
    if (!payload.preset) throw new Error("更新结果中没有预设信息。");
    presets = presets.map((preset) => preset.id === selected.id ? payload.preset : preset);
    renderPresets();
    selectPreset(payload.preset, { apply: false });
    showPresetMessage(`已更新预设“${payload.preset.name}”。`, "success");
  } catch (error) {
    showPresetMessage(error.message || "更新预设失败，请重试。", "error");
  } finally {
    setPresetsBusy(false);
  }
}

async function copySelectedPreset() {
  const selected = selectedPreset();
  if (!selected) return;
  const enteredName = presetName.value.trim();
  const name = enteredName && enteredName !== selected.name ? enteredName : null;
  setPresetsBusy(true);
  showPresetMessage("正在复制预设…");
  try {
    const payload = await request(
      `/api/workflow-input-presets/${encodeURIComponent(workflowId)}/${encodeURIComponent(selected.id)}/copy`,
      { method: "POST", body: JSON.stringify(name ? { name } : {}) },
    );
    if (!payload.preset) throw new Error("复制结果中没有预设信息。");
    presets.push(payload.preset);
    renderPresets();
    selectPreset(payload.preset);
    showPresetMessage(`已复制为“${payload.preset.name}”，可继续调整字段。`, "success");
  } catch (error) {
    showPresetMessage(error.message || "复制预设失败，请重试。", "error");
  } finally {
    setPresetsBusy(false);
  }
}

async function deleteSelectedPreset() {
  const selected = selectedPreset();
  if (!selected) return;
  if (!window.confirm(`确定删除输入预设“${selected.name}”吗？`)) return;
  setPresetsBusy(true);
  showPresetMessage("正在删除预设…");
  try {
    await request(
      `/api/workflow-input-presets/${encodeURIComponent(workflowId)}/${encodeURIComponent(selected.id)}`,
      { method: "DELETE" },
    );
    presets = presets.filter((preset) => preset.id !== selected.id);
    renderPresets();
    selectPreset(null);
    showPresetMessage(`已删除预设“${selected.name}”。`, "success");
  } catch (error) {
    showPresetMessage(error.message || "删除预设失败，请重试。", "error");
  } finally {
    setPresetsBusy(false);
  }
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
  const initialValue = sourceRunId ? "" : field.default;
  input.value = initialValue === undefined || initialValue === null ? "" : String(initialValue);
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
  if (sourceRunId && !sourceRunReady) {
    showMessage("尚未载入原运行的输入，请返回历史运行后重试。", "error");
    return;
  }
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
      body: JSON.stringify({
        values: submittedValues,
        ...(sourceRunId ? { source_run_id: sourceRunId } : {}),
        ...(approved ? { approved: true } : {}),
      }),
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
    sourceRunReturn.hidden = !sourceRunId || approvalRequired;
    if (sourceRunId) {
      sourceRunResultLink.href = `/folder-tasks?run_id=${encodeURIComponent(sourceRunId)}`;
    }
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
    if (result.status === "completed" && !sourceRunId) {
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
  const detail = await request(`/api/task-recipes/${encodeURIComponent(workflowId)}`);
  let formPayload;
  try {
    formPayload = await request(`/api/workflow-forms/${encodeURIComponent(workflowId)}`);
  } catch (error) {
    if (error.status === 404) {
      throw new Error("此工作流尚未配置可用的填写表单，请先配置表单后再试。");
    }
    if (error.status === 409) {
      throw new Error(`此工作流的填写表单配置无法使用：${error.message || "请检查表单配置后重试。"}`);
    }
    throw error;
  }
  const recipe = detail.recipe;
  const form = formPayload.form;
  workflowName.textContent = recipe.name;
  workflowDescription.textContent = recipe.description || "填写工作流需要的内容并启动一次新运行。";
  formFields = Array.isArray(form?.fields) ? form.fields : [];
  if (!formFields.length) {
    fieldList.append(element("p", "empty-state", "此工作流还没有可填写的表单字段，请先配置表单。"));
    launchButton.disabled = true;
    return;
  }
  formFields.forEach((field, index) => fieldList.append(renderField(field, index)));
  launchButton.disabled = Boolean(sourceRunId);
  updatePresetButtons();
  if (sourceRunId) {
    sourceRunContext.hidden = false;
    sourceRunIdLabel.textContent = sourceRunId;
    sourceRunLink.href = `/folder-tasks?run_id=${encodeURIComponent(sourceRunId)}`;
    try {
      const source = await request(`/api/runs/${encodeURIComponent(sourceRunId)}`);
      if (source.workflow_id !== workflowId) {
        throw new Error("原运行属于其他工作流，无法复制输入。");
      }
      const sensitiveFields = new Set(Array.isArray(source.sensitive_input_names)
        ? source.sensitive_input_names : []);
      if (!source.inputs || typeof source.inputs !== "object" || Array.isArray(source.inputs)) {
        throw new Error("此历史运行未保存可复用的输入参数，无法再次运行。");
      }
      const missingRequiredFields = formFields.filter((field) => (
        field.required
        && !sensitiveFields.has(field.variable)
        && (!Object.hasOwn(source.inputs, field.variable)
          || source.inputs[field.variable] === null
          || source.inputs[field.variable] === "")
      ));
      applyInputValues({
        ...source.inputs,
        ...Object.fromEntries([...sensitiveFields].map((name) => [name, ""])),
        ...Object.fromEntries(missingRequiredFields.map((field) => [field.variable, ""])),
      });
      sourceRunReady = true;
      launchButton.disabled = false;
      const completionGuidance = [];
      if (missingRequiredFields.length) {
        const labels = missingRequiredFields.map((field) => field.label || field.variable).join("、");
        completionGuidance.push(`以下必填项缺少历史值，请补充：${labels}。`);
      }
      if (sensitiveFields.size) completionGuidance.push("敏感输入未预填，请重新填写。");
      showMessage(completionGuidance.length
        ? `已载入可复用的原运行输入。${completionGuidance.join("")}填写完成后可启动新运行。`
        : "已载入原运行的输入，可按需调整后启动新运行。");
    } catch (error) {
      showMessage(`无法载入原运行输入：${error.message || "请确认运行记录仍可访问。"}`, "error");
    }
  }
  presetSelect.addEventListener("change", () => {
    const preset = selectedPreset();
    selectPreset(preset);
    if (preset) showPresetMessage(`已载入“${preset.name}”，可继续调整后运行。`);
    else showPresetMessage("已切换为手动输入，可直接填写运行内容。");
  });
  savePresetButton.addEventListener("click", saveNewPreset);
  updatePresetButton.addEventListener("click", updateSelectedPreset);
  copyPresetButton.addEventListener("click", copySelectedPreset);
  deletePresetButton.addEventListener("click", deleteSelectedPreset);
  launchForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (sourceRunId && !sourceRunReady) {
      showMessage("尚未载入原运行的输入，请返回历史运行后重试。", "error");
      return;
    }
    if (!launchForm.reportValidity()) return;
    try {
      submittedValues = collectValues(formFields);
      await submitRun(false);
    } catch (error) {
      showMessage(error.message || "工作流启动失败，请检查输入后重试。", "error");
    }
  });
  approveButton.addEventListener("click", () => submitRun(true));
  await loadPresets();
}

load().catch((error) => {
  workflowName.textContent = "无法打开工作流表单";
  showMessage(error.message || "请确认此工作流已经配置表单。", "error");
  fieldList.append(element("p", "empty-state", "返回工作流设置页，配置字段后再试。"));
  launchButton.disabled = true;
});
