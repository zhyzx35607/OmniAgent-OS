const workflowSelect = document.querySelector("#webhook-workflow");
const providerSelect = document.querySelector("#webhook-provider");
const form = document.querySelector("#webhook-form");
const submitButton = document.querySelector("#webhook-submit");
const message = document.querySelector("#webhook-message");
const list = document.querySelector("#webhook-list");
const emptyState = document.querySelector("#webhook-empty");

const state = { workflows: [], webhooks: [], busy: false };
const statusNames = {
  completed: "已完成", succeeded: "已完成", failed: "失败", running: "运行中",
  queued: "排队中", pending: "排队中", paused: "已暂停", cancelled: "已取消", canceled: "已取消",
};

function element(tag, className, text) {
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

function showMessage(text, kind = "info") {
  message.textContent = text;
  message.className = `message webhook-message ${kind}`;
  message.hidden = !text;
}

function renderWorkflows() {
  workflowSelect.replaceChildren();
  if (!state.workflows.length) {
    workflowSelect.append(element("option", "", "暂无已保存的工作流"));
    workflowSelect.disabled = true;
    submitButton.disabled = true;
    return;
  }
  workflowSelect.disabled = false;
  submitButton.disabled = state.busy;
  for (const workflow of state.workflows) {
    const option = element("option", "", workflow.name || workflow.id);
    option.value = workflow.id;
    workflowSelect.append(option);
  }
}

function formatDate(value) {
  if (!value) return "时间未知";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium", timeStyle: "short",
  }).format(date);
}

function displayValue(value) {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function renderHistory(webhook) {
  const section = element("section", "webhook-history");
  section.append(element("h3", "", "触发记录"));
  const records = Array.isArray(webhook.history) ? webhook.history : [];
  if (!records.length) {
    section.append(element("p", "webhook-empty-inline", "还没有触发记录。"));
    return section;
  }

  const history = element("ul", "webhook-history-list");
  for (const run of records) {
    const item = element("li", "webhook-history-item");
    item.append(element("time", "webhook-history-time", formatDate(run.received_at || run.triggered_at || run.created_at || run.started_at)));
    const status = String(run.status || "unknown").toLowerCase();
    const statusClass = ["completed", "succeeded"].includes(status)
      ? "completed"
      : status === "failed" ? "failed" : "active";
    item.append(element("span", `webhook-history-status ${statusClass}`, statusNames[status] || run.status || "状态未知"));
    if (run.error) item.append(element("span", "webhook-history-error", run.error));
    else item.append(element("span", "webhook-history-error", ""));

    const inputs = run.inputs ?? run.values;
    if (inputs !== undefined && inputs !== null) {
      const details = element("details", "webhook-history-inputs");
      details.append(element("summary", "", "查看提交参数"));
      details.append(element("pre", "", displayValue(inputs)));
      item.append(details);
    }
    if (run.run_id) {
      const view = element("a", "webhook-history-link", "查看运行详情");
      view.href = run.detail_url || `/folder-tasks?run_id=${encodeURIComponent(run.run_id)}`;
      item.append(view);
    }
    history.append(item);
  }
  section.append(history);
  return section;
}

function webhookUrl(webhook) {
  return `${window.location.origin}/webhooks/workflows/${encodeURIComponent(webhook.token)}`;
}

function renderWebhook(webhook) {
  const card = element("article", "webhook-card card");
  const heading = element("div", "webhook-card-heading");
  const title = element("div", "");
  title.append(element("h3", "webhook-title", webhook.workflow_name || "工作流触发链接"));
  title.append(element("p", "webhook-meta", `执行服务商：${webhook.provider || "应用默认配置"}`));
  heading.append(title);
  heading.append(element(
    "span",
    `webhook-state ${webhook.enabled ? "enabled" : "disabled"}`,
    webhook.enabled ? "已启用" : "已停用",
  ));
  card.append(heading);

  const linkRow = element("div", "webhook-link-row");
  const input = element("input", "webhook-url");
  input.type = "text";
  input.readOnly = true;
  input.value = webhookUrl(webhook);
  input.setAttribute("aria-label", `${webhook.workflow_name || "工作流"}的触发链接`);
  linkRow.append(input);
  const copy = element("button", "text-button webhook-copy", "复制链接");
  copy.type = "button";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(input.value);
    } catch {
      input.focus();
      input.select();
      document.execCommand("copy");
    }
    copy.textContent = "已复制";
    window.setTimeout(() => { copy.textContent = "复制链接"; }, 1400);
  });
  linkRow.append(copy);
  card.append(linkRow);

  const example = element("details", "webhook-example");
  example.append(element("summary", "", "查看调用示例"));
  const workflow = state.workflows.find((item) => item.id === webhook.workflow_id);
  const values = Object.fromEntries((workflow?.fields || []).map((field) => [field.name, field.default ?? ""]));
  const command = `curl -X POST '${webhookUrl(webhook)}' \\
  -H 'Content-Type: application/json' \\
  --data-binary @- <<'JSON'
${JSON.stringify(values, null, 2)}
JSON`;
  example.append(element("pre", "", command));
  card.append(example);

  const actions = element("div", "webhook-card-actions");
  const toggle = element("button", "text-button", webhook.enabled ? "停用" : "启用");
  toggle.type = "button";
  toggle.disabled = state.busy;
  toggle.addEventListener("click", () => mutateWebhook(webhook, "toggle"));
  actions.append(toggle);

  const rotate = element("button", "text-button", "轮换链接");
  rotate.type = "button";
  rotate.disabled = state.busy;
  rotate.addEventListener("click", () => mutateWebhook(webhook, "rotate"));
  actions.append(rotate);

  const remove = element("button", "text-button webhook-delete", "删除");
  remove.type = "button";
  remove.disabled = state.busy;
  remove.addEventListener("click", () => mutateWebhook(webhook, "delete"));
  actions.append(remove);
  card.append(actions);
  card.append(renderHistory(webhook));
  return card;
}

function renderWebhooks() {
  list.replaceChildren();
  emptyState.hidden = state.webhooks.length > 0;
  for (const webhook of state.webhooks) list.append(renderWebhook(webhook));
}

async function load() {
  const refresh = document.querySelector("#webhook-refresh");
  refresh.disabled = true;
  try {
    const payload = await request("/api/workflow-webhooks");
    state.workflows = Array.isArray(payload.workflows) ? payload.workflows : [];
    state.webhooks = Array.isArray(payload.webhooks) ? payload.webhooks : [];
    renderWorkflows();
    renderWebhooks();
    showMessage("");
  } catch (error) {
    showMessage(error.message, "error");
    if (!state.webhooks.length) emptyState.hidden = true;
  } finally {
    refresh.disabled = false;
  }
}

async function mutateWebhook(webhook, action) {
  if (action === "delete" && !window.confirm(`删除“${webhook.workflow_name || "工作流"}”的触发链接？`)) return;
  state.busy = true;
  renderWebhooks();
  try {
    const base = `/api/workflow-webhooks/${encodeURIComponent(webhook.id)}`;
    if (action === "toggle") {
      await request(base, { method: "PATCH", body: JSON.stringify({ enabled: !webhook.enabled }) });
      showMessage(webhook.enabled ? "触发链接已停用。" : "触发链接已启用。", "success");
    } else if (action === "rotate") {
      await request(`${base}/rotate`, { method: "POST", body: "{}" });
      showMessage("触发链接已轮换，请更新使用该链接的外部工具。", "success");
    } else {
      await request(base, { method: "DELETE" });
      showMessage("触发链接已删除。", "success");
    }
    const payload = await request("/api/workflow-webhooks");
    state.workflows = Array.isArray(payload.workflows) ? payload.workflows : [];
    state.webhooks = Array.isArray(payload.webhooks) ? payload.webhooks : [];
    renderWorkflows();
    renderWebhooks();
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    state.busy = false;
    renderWorkflows();
    renderWebhooks();
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!workflowSelect.value || state.busy) return;
  state.busy = true;
  submitButton.disabled = true;
  showMessage("");
  try {
    await request("/api/workflow-webhooks", {
      method: "POST",
      body: JSON.stringify({ workflow_id: workflowSelect.value, provider: providerSelect.value }),
    });
    showMessage("触发链接已创建。", "success");
    await load();
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    state.busy = false;
    renderWorkflows();
  }
});

document.querySelector("#webhook-refresh").addEventListener("click", load);
load();
