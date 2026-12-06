const workflowSelect = document.querySelector("#workflow");
const csvInput = document.querySelector("#csv-file");
const idColumnSelect = document.querySelector("#id-column");
const mappingFields = document.querySelector("#mapping-fields");
const mappingList = document.querySelector("#mapping-list");
const previewSection = document.querySelector("#csv-preview");
const previewButton = document.querySelector("#preview-button");
const startButton = document.querySelector("#start-button");
const formMessage = document.querySelector("#form-message");
const batchList = document.querySelector("#batch-list");
let csvText = "";
let currentPreview = null;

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

function message(text, success = false) {
  formMessage.textContent = text;
  formMessage.hidden = !text;
  formMessage.classList.toggle("success", success);
}

async function loadWorkflows() {
  const { workflows } = await api("/api/batch-jobs/workflows");
  workflowSelect.replaceChildren(new Option("选择已有工作流", ""));
  for (const workflow of workflows) {
    workflowSelect.add(new Option(`${workflow.name} · ${workflow.id}`, workflow.id));
  }
  if (workflows.length === 0) message("请先在文件任务页导入一个工作流，再返回这里。请执行 `omniagent recipe import` 导入模板。" );
}

async function selectedCsv() {
  if (!csvInput.files?.[0]) throw new Error("请选择 CSV 文件。");
  if (!workflowSelect.value) throw new Error("请选择工作流。");
  if (!csvText) csvText = await csvInput.files[0].text();
  return csvText;
}

async function preview() {
  const content = await selectedCsv();
  const mapping = {};
  for (const select of mappingList.querySelectorAll("select[data-field]")) {
    if (select.value) mapping[select.dataset.field] = select.value;
  }
  currentPreview = await api("/api/batch-jobs/preview", {
    workflow_id: workflowSelect.value,
    csv_text: content,
    mapping,
    id_column: idColumnSelect.value || null,
  });
  renderPreview(currentPreview);
  startButton.disabled = !currentPreview.fields
    .filter((field) => field.required)
    .every((field) => currentPreview.mapping[field.name]);
  message(`已读取 ${currentPreview.row_count} 行。检查列映射后可确认并启动。`, true);
}

function renderPreview(data) {
  mappingFields.hidden = false;
  mappingList.replaceChildren();
  for (const field of data.fields) {
    const label = document.createElement("label");
    label.textContent = `${field.label}${field.required ? "（必填）" : "（可选）"}`;
    const select = document.createElement("select");
    select.dataset.field = field.name;
    select.add(new Option("不映射", ""));
    for (const column of data.columns) select.add(new Option(column, column));
    select.value = data.mapping[field.name] || "";
    select.addEventListener("change", () => { startButton.disabled = true; });
    label.append(select);
    mappingList.append(label);
  }
  idColumnSelect.replaceChildren(new Option("使用 CSV 行号", ""));
  for (const column of data.columns) idColumnSelect.add(new Option(column, column));
  idColumnSelect.value = data.id_column || "";
  const head = document.querySelector("#preview-head");
  const body = document.querySelector("#preview-body");
  head.replaceChildren();
  body.replaceChildren();
  const headerRow = document.createElement("tr");
  for (const column of data.columns) {
    const cell = document.createElement("th");
    cell.textContent = column;
    headerRow.append(cell);
  }
  head.append(headerRow);
  for (const row of data.rows) {
    const tableRow = document.createElement("tr");
    for (const column of data.columns) {
      const cell = document.createElement("td");
      cell.textContent = row.values[column] || "";
      tableRow.append(cell);
    }
    body.append(tableRow);
  }
  document.querySelector("#preview-summary").textContent = `共 ${data.row_count} 行，显示前 ${data.rows.length} 行`;
  previewSection.hidden = false;
}

async function createAndStart() {
  if (!currentPreview) return;
  const mapping = {};
  for (const select of mappingList.querySelectorAll("select[data-field]")) {
    if (select.value) mapping[select.dataset.field] = select.value;
  }
  const file = csvInput.files[0];
  const batch = await api("/api/batch-jobs", {
    workflow_id: workflowSelect.value,
    csv_text: await selectedCsv(),
    source_name: file.name,
    mapping,
    id_column: idColumnSelect.value || null,
  });
  await api(`/api/batch-jobs/${batch.id}/start`, { provider: "local-text" });
  message(`批次 ${batch.id} 已启动。`, true);
  await refreshBatches(batch.id);
}

function makeStatus(status) {
  const badge = document.createElement("span");
  badge.className = `status ${status}`;
  badge.textContent = ({
    waiting: "等待中", running: "运行中", completed: "已完成", failed: "失败",
    stopped: "已停止", completed_with_errors: "部分失败",
  })[status] || status;
  return badge;
}

function renderBatch(batch) {
  const card = document.createElement("article");
  card.className = "batch-item";
  const heading = document.createElement("div");
  heading.className = "batch-item-heading";
  const title = document.createElement("div");
  const name = document.createElement("h3");
  name.textContent = `${batch.workflow_name} · ${batch.source_name}`;
  const id = document.createElement("p");
  id.textContent = `批次 ${batch.id} · ${new Date(batch.created_at).toLocaleString("zh-CN")}`;
  title.append(name, id);
  const tools = document.createElement("div");
  tools.className = "batch-tools";
  const exportLink = document.createElement("a");
  exportLink.href = `/api/batch-jobs/${batch.id}/export.csv`;
  exportLink.textContent = "导出 CSV";
  tools.append(exportLink);
  if (batch.status === "waiting" || batch.status === "running") {
    const stop = document.createElement("button");
    stop.className = "button secondary";
    stop.type = "button";
    stop.textContent = "停止未派发行";
    stop.addEventListener("click", async () => {
      await api(`/api/batch-jobs/${batch.id}/stop`, {});
      await refreshBatches(batch.id);
    });
    tools.append(stop);
  }
  heading.append(title, makeStatus(batch.status), tools);
  const done = batch.rows.filter((row) => ["completed", "failed", "stopped"].includes(row.status)).length;
  const summary = document.createElement("p");
  summary.className = "batch-summary";
  summary.textContent = `${done} / ${batch.rows.length} 行已结束`;
  const table = document.createElement("table");
  const thead = document.createElement("thead");
  const header = document.createElement("tr");
  for (const label of ["原始行标识", "状态", "任务详情", "结果"]) {
    const cell = document.createElement("th");
    cell.textContent = label;
    header.append(cell);
  }
  thead.append(header);
  const tbody = document.createElement("tbody");
  for (const row of batch.rows) {
    const tr = document.createElement("tr");
    const identity = document.createElement("td");
    identity.textContent = row.row_id;
    const status = document.createElement("td");
    status.append(makeStatus(row.status));
    if (row.error?.message) {
      const error = document.createElement("small");
      error.className = "row-error";
      error.textContent = row.error.message;
      status.append(error);
    }
    const task = document.createElement("td");
    if (row.task_url) {
      const link = document.createElement("a");
      link.href = row.task_url;
      link.target = "_blank";
      link.rel = "noreferrer";
      link.textContent = row.task_id;
      task.append(link);
    } else task.textContent = "—";
    const result = document.createElement("td");
    if (row.result_url && row.status === "completed") {
      const link = document.createElement("a");
      link.href = row.result_url;
      link.textContent = "打开结果";
      result.append(link);
    } else result.textContent = "—";
    tr.append(identity, status, task, result);
    tbody.append(tr);
  }
  table.append(thead, tbody);
  const scroll = document.createElement("div");
  scroll.className = "table-scroll";
  scroll.append(table);
  card.append(heading, summary, scroll);
  return card;
}

async function refreshBatches(preferredId) {
  const { batches } = await api("/api/batch-jobs");
  batchList.replaceChildren();
  if (!batches.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "还没有批次。";
    batchList.append(empty);
  }
  for (const batch of batches.reverse()) batchList.append(renderBatch(batch));
  if (batches.some((batch) => ["waiting", "running"].includes(batch.status))) {
    window.setTimeout(() => refreshBatches(preferredId), 1000);
  }
}

workflowSelect.addEventListener("change", () => {
  csvText = "";
  currentPreview = null;
  previewSection.hidden = true;
  mappingFields.hidden = true;
  mappingList.replaceChildren();
  startButton.disabled = true;
  previewButton.disabled = !workflowSelect.value || !csvInput.files?.[0];
});
csvInput.addEventListener("change", () => {
  csvText = "";
  currentPreview = null;
  previewButton.disabled = !workflowSelect.value || !csvInput.files?.[0];
  startButton.disabled = true;
});
previewButton.addEventListener("click", async () => {
  try { await preview(); } catch (error) { message(error.message); }
});
startButton.addEventListener("click", async () => {
  startButton.disabled = true;
  try { await createAndStart(); } catch (error) { message(error.message); }
});
document.querySelector("#refresh-button").addEventListener("click", () => refreshBatches());
loadWorkflows().then(() => refreshBatches()).catch((error) => message(error.message));
