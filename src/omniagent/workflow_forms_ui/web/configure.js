const workflowId = decodeURIComponent(location.pathname.split("/").filter(Boolean).at(-2) || "");
const workflowName = document.querySelector("#workflow-name");
const previewLink = document.querySelector("#preview-link");
const configureForm = document.querySelector("#configure-form");
const fieldList = document.querySelector("#field-list");
const saveButton = document.querySelector("#save-form");
const message = document.querySelector("#form-message");
let recipe;

previewLink.href = `/workflow-forms/${encodeURIComponent(workflowId)}`;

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

function defaultFields(recipeFields) {
  return recipeFields.map((field) => ({
    variable: field.name,
    label: field.label || field.name,
    description: "",
    kind: field.kind === "attachment" ? "textarea" : "text",
    default: field.default ?? "",
    required: Boolean(field.required),
    options: [],
  }));
}

function optionText(options) {
  return (Array.isArray(options) ? options : [])
    .map((option) => `${option.label || option.value} = ${option.value}`)
    .join("\n");
}

function addControl(parent, title, control) {
  const wrapper = element("div", "configure-control");
  const label = element("label", "", title);
  label.htmlFor = control.id;
  wrapper.append(label, control);
  parent.append(wrapper);
  return control;
}

function makeInput(field, name, kind, index) {
  let control;
  if (kind === "textarea") control = document.createElement("textarea");
  else if (kind === "number") {
    control = document.createElement("input");
    control.type = "number";
    control.step = "any";
  } else if (kind === "select") control = document.createElement("select");
  else {
    control = document.createElement("input");
    control.type = "text";
  }
  control.id = `field-${index}-${name}`;
  control.value = field[name] === undefined || field[name] === null ? "" : String(field[name]);
  return control;
}

function renderField(field, index) {
  const card = element("section", "configure-field");
  card.dataset.variable = field.variable;
  const heading = element("div", "configure-field-heading");
  const identity = document.createElement("div");
  identity.append(element("h3", "", field.label || field.variable));
  identity.append(element("code", "variable-name", field.variable));
  heading.append(identity, element("span", "binding-badge", "绑定已有输入"));
  card.append(heading);

  const grid = element("div", "configure-grid");
  const label = makeInput(field, "label", "text", index);
  label.dataset.property = "label";
  addControl(grid, "中文名称", label);
  const kind = document.createElement("select");
  kind.id = `field-${index}-kind`;
  kind.className = "field-kind";
  kind.dataset.kind = "";
  for (const [value, text] of [["text", "单行文本"], ["textarea", "多行文本"], ["number", "数字"], ["select", "选项"]]) {
    const option = element("option", "", text);
    option.value = value;
    kind.append(option);
  }
  kind.value = field.kind || "text";
  addControl(grid, "填写方式", kind);
  const description = makeInput(field, "description", "textarea", index);
  description.dataset.property = "description";
  description.rows = 2;
  addControl(grid, "说明", description);
  const defaultValue = makeInput(field, "default", "text", index);
  defaultValue.dataset.property = "default";
  addControl(grid, "默认值", defaultValue);
  const required = document.createElement("input");
  required.type = "checkbox";
  required.id = `field-${index}-required`;
  required.checked = Boolean(field.required);
  required.dataset.property = "required";
  const requiredLabel = element("label", "required-toggle", "必填");
  requiredLabel.htmlFor = required.id;
  requiredLabel.prepend(required);
  const requiredControl = element("div", "configure-control");
  requiredControl.append(element("label", "", "是否必填"), requiredLabel);
  grid.append(requiredControl);
  card.append(grid);

  const options = makeInput({ options: optionText(field.options) }, "options", "textarea", index);
  options.rows = 4;
  options.dataset.options = "";
  options.placeholder = "简短 = short\n详细 = long";
  const optionsBlock = element("div", "configure-control options-control");
  const optionsLabel = element("label", "", "选项名称与映射值");
  optionsLabel.htmlFor = options.id;
  optionsBlock.append(optionsLabel, options);
  optionsBlock.append(element("p", "field-hint", "每行填写“显示名称 = 传入工作流的值”；等号右侧会原样绑定到此输入变量。"));
  optionsBlock.hidden = kind.value !== "select";
  card.append(optionsBlock);

  kind.addEventListener("change", () => {
    optionsBlock.hidden = kind.value !== "select";
    defaultValue.type = kind.value === "number" ? "number" : "text";
  });
  defaultValue.type = kind.value === "number" ? "number" : "text";
  fieldList.append(card);
}

function parseOptions(value, variable) {
  const options = [];
  for (const line of value.split(/\r?\n/)) {
    const row = line.trim();
    if (!row) continue;
    const equals = row.indexOf("=");
    const label = (equals < 0 ? row : row.slice(0, equals)).trim();
    const optionValue = (equals < 0 ? row : row.slice(equals + 1)).trim();
    if (!label || !optionValue) throw new Error(`“${variable}”的选项名称和映射值都不能为空。`);
    options.push({ label, value: optionValue });
  }
  if (options.length < 2) throw new Error(`选项字段“${variable}”至少需要两个选项。`);
  if (new Set(options.map((option) => option.value)).size !== options.length) {
    throw new Error(`“${variable}”的选项映射值不能重复。`);
  }
  return options;
}

function collectFields() {
  return [...fieldList.querySelectorAll(".configure-field")].map((card) => {
    const variable = card.querySelector(".variable-name").textContent;
    const kind = card.querySelector(".field-kind");
    const fieldIndex = [...fieldList.children].indexOf(card);
    const label = card.querySelector(`#field-${fieldIndex}-label`).value.trim();
    const description = card.querySelector(`#field-${fieldIndex}-description`).value.trim();
    const defaultInput = card.querySelector(`#field-${fieldIndex}-default`);
    const required = card.querySelector(`#field-${fieldIndex}-required`).checked;
    if (!label) throw new Error(`请为“${variable}”填写中文名称。`);
    let defaultValue = defaultInput.value;
    if (kind.value === "number" && defaultValue !== "") {
      defaultValue = Number(defaultValue);
      if (!Number.isFinite(defaultValue)) throw new Error(`“${variable}”的默认值必须是数字。`);
    }
    return {
      variable,
      label,
      description,
      kind: kind.value,
      default: defaultValue,
      required,
      options: kind.value === "select"
        ? parseOptions(card.querySelector(`#field-${fieldIndex}-options`).value, variable)
        : [],
    };
  });
}

async function load() {
  if (!/^[A-Za-z0-9_-]+$/.test(workflowId)) throw new Error("工作流编号无效。");
  const detail = await request(`/api/task-recipes/${encodeURIComponent(workflowId)}`);
  recipe = detail.recipe;
  workflowName.textContent = `配置：${recipe.name}`;
  const configured = new Map();
  try {
    const response = await request(`/api/workflow-forms/${encodeURIComponent(workflowId)}`);
    for (const field of response.form?.fields || []) configured.set(field.variable, field);
  } catch (error) {
    if (error.status !== 404) throw error;
  }
  const fields = defaultFields(recipe.fields || []).map((field) => ({ ...field, ...(configured.get(field.variable) || {}) }));
  if (!fields.length) {
    fieldList.append(element("p", "empty-state", "此工作流没有可配置的输入变量。"));
    saveButton.disabled = true;
    return;
  }
  fields.forEach(renderField);
  saveButton.disabled = false;
}

configureForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  saveButton.disabled = true;
  showMessage("正在保存表单配置…");
  try {
    const fields = collectFields();
    await request(`/api/workflow-forms/${encodeURIComponent(workflowId)}`, {
      method: "PUT",
      body: JSON.stringify({ fields }),
    });
    showMessage("表单配置已保存。重新打开页面后仍可继续编辑。", "success");
  } catch (error) {
    showMessage(error.message || "保存失败，请检查字段配置。", "error");
  } finally {
    saveButton.disabled = false;
  }
});

load().catch((error) => {
  workflowName.textContent = "无法加载工作流配置";
  showMessage(error.message || "请确认工作流存在并重试。", "error");
  fieldList.append(element("p", "empty-state", "返回文件任务页，重新打开已保存的工作流后再试。"));
  saveButton.disabled = true;
});
