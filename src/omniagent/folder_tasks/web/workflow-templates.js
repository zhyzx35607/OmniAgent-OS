const templatesList = document.querySelector("#templates-list");
const templatesEmpty = document.querySelector("#templates-empty");
const templatesNoResults = document.querySelector("#templates-no-results");
const templatesMessage = document.querySelector("#templates-message");
const templatesSearch = document.querySelector("#templates-search");
const templatesPurpose = document.querySelector("#templates-purpose");
const templatesCount = document.querySelector("#templates-count");
const importForm = document.querySelector("#template-import-form");
const importFile = document.querySelector("#template-file");
const importSubmit = document.querySelector("#template-import-submit");
let allTemplates = [];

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

function message(text, kind = "info") {
  templatesMessage.textContent = text;
  templatesMessage.className = `message wt-message ${kind}`;
  templatesMessage.hidden = !text;
}

function textValues(value) {
  const values = Array.isArray(value) ? value : [value];
  return values.filter((item) => typeof item === "string" && item.trim()).map((item) => item.trim());
}

function templateLabels(template) {
  return [...new Set([
    ...textValues(template.purpose),
    ...textValues(template.category),
    ...textValues(template.tags),
  ])];
}

function stepTitle(task) {
  const payload = task.payload || {};
  return [task.name, task.label, task.title, payload.name, payload.label, payload.title, task.id, task.task_id]
    .find((value) => typeof value === "string" && value.trim()) || "未命名步骤";
}

function stepSearchText(task) {
  try {
    return JSON.stringify(task);
  } catch {
    return stepTitle(task);
  }
}

function searchText(template) {
  const workflow = template.workflow || {};
  const fields = Array.isArray(workflow.input_fields) ? workflow.input_fields : [];
  const tasks = Array.isArray(workflow.tasks) ? workflow.tasks : [];
  return [
    template.name,
    template.description,
    ...templateLabels(template),
    ...tasks.map(stepSearchText),
    ...fields.flatMap((field) => [field.label, field.name, field.description, field.task_id]),
  ].filter(Boolean).join(" ").toLocaleLowerCase("zh-CN");
}

function updatePurposeOptions() {
  const selected = templatesPurpose.value;
  const labels = [...new Set(allTemplates.flatMap(templateLabels))].sort((left, right) => left.localeCompare(right, "zh-CN"));
  templatesPurpose.replaceChildren(new Option("所有用途 / 标签", ""));
  for (const label of labels) templatesPurpose.add(new Option(label, label));
  if (labels.includes(selected)) templatesPurpose.value = selected;
}

function renderSteps(template) {
  const tasks = Array.isArray(template.workflow?.tasks) ? template.workflow.tasks : [];
  const section = el("details", "wt-section wt-step-section");
  const summary = el("summary", "wt-section-title", `步骤预览 · ${tasks.length} 步`);
  section.append(summary);
  if (!tasks.length) {
    section.append(el("p", "wt-muted", "此模板没有步骤预览信息。"));
    return section;
  }

  const list = el("ol", "wt-step-list");
  for (const task of tasks) {
    const item = el("li", "wt-step");
    const id = task.id || task.task_id || "";
    const heading = el("div", "wt-step-heading");
    heading.append(el("strong", "", stepTitle(task)));
    if (id) heading.append(el("code", "wt-step-id", id));
    item.append(heading);

    const payload = task.payload || {};
    const details = [];
    const operation = payload.operation || payload.type;
    if (typeof operation === "string" && operation.trim()) details.push(`类型：${operation}`);
    const dependencies = Array.isArray(task.depends_on) ? task.depends_on : [];
    if (dependencies.length) details.push(`依赖：${dependencies.join("、")}`);
    const capabilities = Array.isArray(task.required_capabilities) ? task.required_capabilities : [];
    if (capabilities.length) details.push(`能力：${capabilities.join("、")}`);
    if (details.length) item.append(el("p", "wt-step-detail", details.join(" · ")));
    list.append(item);
  }
  section.append(list);
  return section;
}

function renderInputs(template) {
  const fields = Array.isArray(template.workflow?.input_fields) ? template.workflow.input_fields : [];
  const section = el("section", "wt-section");
  section.append(el("h3", "wt-section-title", "运行时配置"));
  if (!fields.length) {
    section.append(el("p", "wt-muted", "无需填写模板定义的额外运行参数。"));
    return section;
  }

  const requiredCount = fields.filter((field) => field.required).length;
  section.append(el("p", "wt-muted", requiredCount ? `创建后需要填写 ${requiredCount} 项必填配置。` : "这些运行时配置均为可选项。"));
  const list = el("ul", "wt-input-list");
  for (const field of fields) {
    const item = el("li", "wt-input-item");
    const heading = el("div", "wt-input-heading");
    heading.append(el("strong", "", field.label || field.name || field.task_id || "未命名配置"));
    heading.append(el("span", field.required ? "wt-required" : "wt-optional", field.required ? "必填" : "可选"));
    item.append(heading);
    const kind = { json: "JSON", text: "短文本", textarea: "多行文本", number: "数字", select: "选项" }[field.kind] || field.kind;
    const info = [kind, field.task_id ? `步骤：${field.task_id}` : ""].filter(Boolean).join(" · ");
    if (info) item.append(el("p", "wt-step-detail", info));
    if (field.description) item.append(el("p", "wt-input-description", field.description));
    if (Array.isArray(field.options) && field.options.length) {
      item.append(el("p", "wt-input-description", `可选值：${field.options.map((option) => option.label || option.value).join("、")}`));
    }
    list.append(item);
  }
  section.append(list);
  return section;
}

function renderExamples(template) {
  const section = el("section", "wt-section wt-examples");
  section.append(el("h3", "wt-section-title", "示例参数"));
  const hasExamples = template.example_inputs && typeof template.example_inputs === "object" && Object.keys(template.example_inputs).length;
  const defaults = template.default_inputs && typeof template.default_inputs === "object" && Object.keys(template.default_inputs).length;
  const examples = hasExamples ? template.example_inputs : defaults ? template.default_inputs : null;
  if (!examples) {
    section.append(el("p", "wt-muted", "模板未提供示例参数；创建副本后可在工作流编辑器中配置。"));
    return section;
  }
  section.append(el("p", "wt-muted", hasExamples ? "模板提供的示例输入。" : "模板默认输入（作为示例）。"));
  section.append(el("pre", "", JSON.stringify(examples, null, 2)));
  return section;
}

function renderTemplate(template) {
  const card = el("article", "card wt-card");
  const heading = el("div", "wt-card-heading");
  const title = el("div", "wt-card-title");
  title.append(el("h2", "", template.name || "未命名模板"));
  title.append(el("p", "wt-description", template.description || "暂无说明。"));
  heading.append(title);

  const actions = el("div", "wt-actions");
  const create = el("button", "primary-button", "创建工作流副本");
  create.type = "button";
  create.addEventListener("click", async () => {
    if (create.disabled) return;
    create.disabled = true;
    message(`正在从“${template.name}”创建工作流副本…`);
    try {
      const data = await request(`/api/workflow-templates/${encodeURIComponent(template.id)}/workflows`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      const workflow = data.workflow || data;
      window.location.href = `/run-workflows/${encodeURIComponent(workflow.id)}`;
    } catch (error) {
      create.disabled = false;
      message(error.message, "error");
    }
  });
  actions.append(create);

  const exportLink = el("a", "text-button", "导出 JSON");
  exportLink.href = `/api/workflow-templates/${encodeURIComponent(template.id)}/export`;
  exportLink.download = `${template.name || "workflow-template"}.json`;
  actions.append(exportLink);
  heading.append(actions);
  card.append(heading);

  const meta = el("div", "wt-meta");
  const stepCount = template.step_count ?? template.workflow?.tasks?.length ?? 0;
  meta.append(el("span", "wt-step-count", `步骤：${stepCount}`));
  const categoryValues = [...new Set([...textValues(template.purpose), ...textValues(template.category)])];
  for (const label of categoryValues) meta.append(el("span", "wt-purpose-tag", label));
  for (const tag of textValues(template.tags)) meta.append(el("span", "wt-tag", tag));
  card.append(meta);

  const details = el("div", "wt-details-grid");
  details.append(renderSteps(template));
  const inputs = el("div", "wt-config-column");
  inputs.append(renderInputs(template));
  inputs.append(renderExamples(template));
  details.append(inputs);
  card.append(details);
  return card;
}

function applyFilters() {
  const query = templatesSearch.value.trim().toLocaleLowerCase("zh-CN");
  const label = templatesPurpose.value;
  const filtered = allTemplates.filter((template) => {
    const matchesQuery = !query || searchText(template).includes(query);
    const matchesLabel = !label || templateLabels(template).includes(label);
    return matchesQuery && matchesLabel;
  });
  templatesList.replaceChildren(...filtered.map(renderTemplate));
  templatesCount.textContent = allTemplates.length
    ? `显示 ${filtered.length} / ${allTemplates.length} 个模板`
    : "";
  templatesEmpty.hidden = allTemplates.length > 0;
  templatesNoResults.hidden = allTemplates.length === 0 || filtered.length > 0;
}

function clearFilters() {
  templatesSearch.value = "";
  templatesPurpose.value = "";
  applyFilters();
  templatesSearch.focus();
}

async function loadTemplates() {
  message("正在加载模板…");
  try {
    const data = await request("/api/workflow-templates");
    allTemplates = Array.isArray(data.templates) ? data.templates : [];
    updatePurposeOptions();
    applyFilters();
    message("");
  } catch (error) {
    allTemplates = [];
    templatesList.replaceChildren();
    templatesCount.textContent = "";
    templatesEmpty.hidden = true;
    templatesNoResults.hidden = true;
    message(error.message, "error");
  }
}

importForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = importFile.files?.[0];
  if (!file || importSubmit.disabled) return;
  importSubmit.disabled = true;
  message("正在导入模板…");
  try {
    const template = JSON.parse(await file.text());
    await request("/api/workflow-templates/import", {
      method: "POST",
      body: JSON.stringify({ template }),
    });
    importForm.reset();
    await loadTemplates();
    message("模板已导入。", "success");
  } catch (error) {
    message(error instanceof SyntaxError ? "所选文件不是有效的 JSON 模板。" : error.message, "error");
  } finally {
    importSubmit.disabled = false;
  }
});

templatesSearch.addEventListener("input", applyFilters);
templatesPurpose.addEventListener("change", applyFilters);
document.querySelector("#templates-clear-filters")?.addEventListener("click", clearFilters);
templatesNoResults.querySelector("[data-clear-template-filters]")?.addEventListener("click", clearFilters);
document.querySelector("#templates-refresh")?.addEventListener("click", loadTemplates);
loadTemplates();
