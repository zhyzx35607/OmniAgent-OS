const templatesList = document.querySelector("#templates-list");
const templatesEmpty = document.querySelector("#templates-empty");
const templatesMessage = document.querySelector("#templates-message");
const importForm = document.querySelector("#template-import-form");
const importFile = document.querySelector("#template-file");
const importSubmit = document.querySelector("#template-import-submit");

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

function renderTemplate(template) {
  const card = el("article", "card wt-card");
  const heading = el("div", "wt-card-heading");
  const title = el("div");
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
  meta.append(el("span", "", `步骤：${stepCount}`));
  for (const tag of template.tags || []) meta.append(el("span", "wt-tag", tag));
  card.append(meta);

  const defaults = template.default_inputs || {};
  const defaultsPanel = el("div", "wt-defaults");
  defaultsPanel.append(el("h3", "", "默认输入"));
  const defaultsText = Object.keys(defaults).length ? JSON.stringify(defaults, null, 2) : "无可变输入";
  defaultsPanel.append(el("pre", "", defaultsText));
  card.append(defaultsPanel);
  return card;
}

async function loadTemplates() {
  message("正在加载模板…");
  try {
    const data = await request("/api/workflow-templates");
    const templates = Array.isArray(data.templates) ? data.templates : [];
    templatesList.replaceChildren(...templates.map(renderTemplate));
    templatesEmpty.hidden = templates.length > 0;
    message("");
  } catch (error) {
    templatesList.replaceChildren();
    templatesEmpty.hidden = true;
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

document.querySelector("#templates-refresh")?.addEventListener("click", loadTemplates);
loadTemplates();
