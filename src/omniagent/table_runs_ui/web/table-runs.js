const workflowSelect = document.querySelector("#workflow");
const csvInput = document.querySelector("#csv-file");
const idColumnSelect = document.querySelector("#id-column");
const providerSelect = document.querySelector("#provider");
const mappingFields = document.querySelector("#mapping-fields");
const mappingList = document.querySelector("#mapping-list");
const previewSection = document.querySelector("#preview-section");
const previewButton = document.querySelector("#preview-button");
const trialButton = document.querySelector("#trial-button");
const startButton = document.querySelector("#start-button");
const formMessage = document.querySelector("#form-message");
const batchList = document.querySelector("#batch-list");
let csvText = "";
let currentPreview = null;
let currentBatchId = null;
let previewVersion = 0;
let trialCompleted = false;
let trialInProgress = false;
let trialVersion = 0;
let batchStartInProgress = false;
let batchSubmitted = false;
let batchVersion = 0;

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

function selectedMapping() {
  return Object.fromEntries(
    [...mappingList.querySelectorAll("select[data-field]")]
      .filter((select) => select.value)
      .map((select) => [select.dataset.field, select.value]),
  );
}

async function selectedCsv() {
  const file = csvInput.files?.[0];
  if (!file) throw new Error("请选择 CSV 文件。");
  if (!workflowSelect.value) throw new Error("请选择工作流。");
  if (csvText) return csvText;
  const contents = (await file.text()).replace(/^\uFEFF/, "");
  if (csvInput.files?.[0] === file) csvText = contents;
  return contents;
}

async function loadWorkflows() {
  const { workflows } = await api("/api/table-runs/workflows");
  workflowSelect.replaceChildren(new Option("选择已有工作流", ""));
  for (const workflow of workflows) {
    workflowSelect.add(new Option(`${workflow.name} · ${workflow.id}`, workflow.id));
  }
  const requestedWorkflowId = new URLSearchParams(window.location.search).get("workflow_id");
  if (requestedWorkflowId && workflows.some((workflow) => workflow.id === requestedWorkflowId)) {
    workflowSelect.value = requestedWorkflowId;
    previewButton.disabled = !csvInput.files?.[0];
  }
  if (workflows.length === 0) {
    message("请先创建或保存一个工作流，再返回这里。");
  }
}

function renderPreview(data) {
  currentPreview = data;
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
    select.addEventListener("change", () => {
      previewVersion += 1;
      clearCurrentBatch();
      currentPreview.mapping = selectedMapping();
      invalidateTrial();
    });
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
  const header = document.createElement("tr");
  for (const column of ["试跑", ...data.columns]) {
    const cell = document.createElement("th");
    cell.textContent = column;
    header.append(cell);
  }
  head.append(header);
  for (const row of data.rows) {
    const tr = document.createElement("tr");
    const selection = document.createElement("td");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.dataset.rowNumber = row.row_number;
    checkbox.checked = body.children.length < 3;
    checkbox.setAttribute("aria-label", `试跑第 ${row.row_number} 行`);
    checkbox.addEventListener("change", invalidateTrial);
    selection.append(checkbox);
    tr.append(selection);
    for (const column of data.columns) {
      const cell = document.createElement("td");
      cell.textContent = row.values[column] || "";
      tr.append(cell);
    }
    body.append(tr);
  }
  document.querySelector("#preview-summary").textContent = `共 ${data.row_count} 行，显示前 ${data.rows.length} 行`;
  previewSection.hidden = false;
  invalidateTrial();
  updateRunButtons();
}

function updateRunButtons() {
  const requiredMapped = Boolean(currentPreview) && currentPreview.fields
    .filter((field) => field.required)
    .every((field) => selectedMapping()[field.name]);
  trialButton.disabled = !requiredMapped || trialInProgress;
  startButton.disabled = !requiredMapped || !trialCompleted || trialInProgress || batchStartInProgress || batchSubmitted;
  const requirement = document.querySelector("#run-requirement");
  if (!currentPreview) {
    requirement.textContent = "请先选择工作流和 CSV 并预览。完成一次真实试跑后，才能提交整批任务。";
  } else if (!requiredMapped) {
    requirement.textContent = "请先完成所有必填字段映射，再进行真实试跑。";
  } else if (trialInProgress) {
    requirement.textContent = "真实试跑进行中；完成前无法提交整批任务。";
  } else if (batchStartInProgress) {
    requirement.textContent = "整批任务正在提交，请稍候。";
  } else if (batchSubmitted) {
    requirement.textContent = "整批任务已提交；为避免重复提交，请重新预览新的 CSV 或工作流。";
  } else if (!trialCompleted) {
    requirement.textContent = "请先完成一次真实试跑，才能提交整批任务。工作流、CSV、字段映射、行标识、执行服务商或试跑行变更后，需要重新试跑。";
  } else {
    requirement.textContent = "真实试跑已完成，可以提交整批任务；更改工作流、CSV、字段映射、行标识、执行服务商或试跑行后，需要重新试跑。";
  }
}

function invalidateTrial() {
  trialVersion += 1;
  trialCompleted = false;
  document.querySelector("#trial-results").hidden = true;
  updateRunButtons();
}

function clearCurrentBatch() {
  batchVersion += 1;
  currentBatchId = null;
  batchSubmitted = false;
}

async function preview() {
  const version = ++previewVersion;
  const workflowId = workflowSelect.value;
  const mapping = selectedMapping();
  const idColumn = idColumnSelect.value || null;
  invalidateTrial();
  const csv = await selectedCsv();
  if (version !== previewVersion) return;
  const data = await api("/api/table-runs/preview", {
    workflow_id: workflowId,
    csv_text: csv,
    mapping,
    id_column: idColumn,
  });
  if (version !== previewVersion) return;
  clearCurrentBatch();
  renderPreview(data);
  message(`已读取 ${data.row_count} 行。确认输入列后，可先试跑所选记录。`, true);
}

async function ensureBatch(version) {
  if (version !== batchVersion) throw new Error("导入内容已变更，请重新预览后再提交。");
  if (currentBatchId) return currentBatchId;
  if (!currentPreview) throw new Error("请先预览 CSV 并确认字段映射。");
  const file = csvInput.files[0];
  const batch = await api("/api/table-runs/batches", {
    workflow_id: workflowSelect.value,
    csv_text: await selectedCsv(),
    source_name: file.name,
    mapping: selectedMapping(),
    id_column: idColumnSelect.value || null,
  });
  if (version !== batchVersion) throw new Error("导入内容已变更，请重新预览后再提交。");
  currentBatchId = batch.id;
  return currentBatchId;
}

async function trialSelected(version) {
  const rowNumbers = [...document.querySelectorAll("#preview-body input[type=checkbox]:checked")]
    .map((checkbox) => Number(checkbox.dataset.rowNumber));
  if (!rowNumbers.length) throw new Error("请至少勾选一行进行试跑。");
  const result = await api("/api/table-runs/trial", {
    workflow_id: workflowSelect.value,
    csv_text: await selectedCsv(),
    mapping: selectedMapping(),
    id_column: idColumnSelect.value || null,
    row_numbers: rowNumbers,
    provider: providerSelect.value || null,
  });
  if (version !== trialVersion) return;
  renderTrials(result.rows || []);
  trialCompleted = true;
  message(`已试跑 ${rowNumbers.length} 行。每条试跑都是真实运行，可打开详情查看。`, true);
  updateRunButtons();
}

async function startRemaining() {
  const version = batchVersion;
  const batchId = await ensureBatch(version);
  await api(`/api/table-runs/batches/${batchId}/start`, {
    provider: providerSelect.value || null,
  });
  if (version === batchVersion && currentBatchId === batchId) batchSubmitted = true;
  updateRunButtons();
  message("已提交待运行记录，页面会持续更新逐行状态。", true);
  await refreshBatches(batchId);
}

function renderTrials(rows) {
  const section = document.querySelector("#trial-results");
  section.replaceChildren();
  const title = document.createElement("h3");
  title.textContent = "试跑结果";
  section.append(title);
  const list = document.createElement("ul");
  for (const row of rows) {
    const item = document.createElement("li");
    item.append(document.createTextNode(`${row.row_id} · `), makeStatus(row.status), document.createTextNode(" · "));
    if (row.run_id) item.append(linkToRun(row.run_id, "打开真实运行详情"));
    if (row.error?.message) item.append(document.createTextNode(` · ${row.error.message}`));
    list.append(item);
  }
  section.append(list);
  section.hidden = false;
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

function linkToRun(runId, label) {
  const link = document.createElement("a");
  link.href = `/run-replay/${runId}`;
  link.target = "_blank";
  link.rel = "noreferrer";
  link.textContent = label || runId;
  return link;
}

function valueForOutput(row, field) {
  const values = row.outputs || row.output_fields || {};
  if (field in values) return values[field] ?? "";
  return field === "输出" ? row.output || "" : "";
}

function renderOutputFieldChoices(batch, holder) {
  const label = document.createElement("label");
  label.className = "field-hint";
  label.textContent = "结果字段（可选）";
  const fields = document.createElement("span");
  fields.className = "batch-tools";
  const outputFields = batch.output_fields || [];
  if (!outputFields.length) {
    const empty = document.createElement("span");
    empty.textContent = "暂无结果字段，CSV 仍会包含输入、运行状态和链接。";
    fields.append(empty);
  }
  for (const field of outputFields) {
    const choice = document.createElement("label");
    choice.className = "inline-choice";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.dataset.outputField = field;
    checkbox.checked = true;
    const name = document.createElement("span");
    name.textContent = field === "输出" ? "工作流输出" : field;
    choice.append(checkbox, name);
    fields.append(choice);
  }
  label.append(fields);
  holder.append(label);
}

function rowEditor(batch, row) {
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "修正本行输入";
  details.append(summary);
  const editor = document.createElement("div");
  editor.className = "row-edit";
  const mapping = batch.mapping || {};
  for (const [field, column] of Object.entries(mapping)) {
    if (column === batch.id_column) continue;
    const label = document.createElement("label");
    label.textContent = field;
    const input = document.createElement("input");
    input.dataset.column = column;
    input.value = row.original?.[column] || "";
    label.append(input);
    editor.append(label);
  }
  details.append(editor);
  return details;
}

function renderBatch(batch) {
  const card = document.createElement("article");
  card.className = "batch-item";
  const heading = document.createElement("div");
  heading.className = "batch-heading";
  const title = document.createElement("div");
  const name = document.createElement("h3");
  name.textContent = `${batch.workflow_name} · ${batch.source_name}`;
  const identity = document.createElement("p");
  identity.textContent = `批次 ${batch.id} · ${new Date(batch.created_at).toLocaleString("zh-CN")}`;
  title.append(name, identity);
  const tools = document.createElement("div");
  tools.className = "batch-tools";
  const exportLink = document.createElement("a");
  const selectedFields = () => [...card.querySelectorAll("input[data-output-field]:checked")]
    .map((checkbox) => checkbox.dataset.outputField);
  const setExportUrl = () => {
    const fields = selectedFields();
    const query = new URLSearchParams();
    if (fields.length) {
      for (const field of fields) query.append("fields", field);
    } else {
      query.set("fields", "");
    }
    exportLink.href = `/api/table-runs/batches/${batch.id}/export.csv?${query}`;
  };
  exportLink.textContent = "下载结果 CSV";
  tools.append(exportLink, makeStatus(batch.status));
  heading.append(title, tools);
  const rows = batch.rows || [];
  const ended = rows.filter((row) => ["completed", "failed", "stopped"].includes(row.status)).length;
  const summary = document.createElement("p");
  summary.className = "batch-summary";
  summary.textContent = `${ended} / ${rows.length} 行已结束`;
  card.append(heading, summary);
  renderOutputFieldChoices(batch, card);
  card.addEventListener("change", (event) => {
    if (event.target.matches("input[data-output-field]")) setExportUrl();
  });
  setExportUrl();

  const table = document.createElement("table");
  const head = document.createElement("thead");
  const header = document.createElement("tr");
  for (const text of ["重试", "原始标识", "状态", "运行详情", "工作流输出", "重试操作"]) {
    const cell = document.createElement("th");
    cell.textContent = text;
    header.append(cell);
  }
  head.append(header);
  const body = document.createElement("tbody");
  for (const row of rows) {
    const tr = document.createElement("tr");
    const selectCell = document.createElement("td");
    const select = document.createElement("input");
    select.type = "checkbox";
    select.dataset.retryRow = row.row_number;
    select.disabled = !["failed", "stopped"].includes(row.status);
    select.setAttribute("aria-label", `选择重试 ${row.row_id}`);
    selectCell.append(select);
    const rowId = document.createElement("td");
    rowId.textContent = row.row_id;
    const status = document.createElement("td");
    status.append(makeStatus(row.status));
    if (row.error?.message) {
      const error = document.createElement("small");
      error.className = "row-error";
      error.textContent = row.error.message;
      status.append(error);
    }
    const detail = document.createElement("td");
    const latestRunId = row.run_id || row.attempts?.at(-1)?.run_id;
    if (latestRunId) detail.append(linkToRun(latestRunId, latestRunId));
    const output = document.createElement("td");
    output.className = "row-result";
    const fields = batch.output_fields || [];
    output.textContent = fields.map((field) => String(valueForOutput(row, field))).filter(Boolean).join("\n");
    const operation = document.createElement("td");
    operation.className = "row-actions";
    if (["failed", "stopped"].includes(row.status)) {
      operation.append(rowEditor(batch, row));
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "button secondary";
      retry.textContent = "修正后重试";
      retry.addEventListener("click", async () => {
        try {
          const updates = Object.fromEntries(
            [...operation.querySelectorAll("input[data-column]")]
              .map((input) => [input.dataset.column, input.value]),
          );
          await api(`/api/table-runs/batches/${batch.id}/retry`, {
            row_numbers: [row.row_number],
            row_updates: { [row.row_number]: updates },
            provider: batch.provider || "local-text",
          });
          await refreshBatches(batch.id);
        } catch (error) { message(error.message); }
      });
      operation.append(retry);
    }
    tr.append(selectCell, rowId, status, detail, output, operation);
    body.append(tr);

    if (row.attempts?.length > 1) {
      const historyRow = document.createElement("tr");
      const historyCell = document.createElement("td");
      historyCell.colSpan = 6;
      const list = document.createElement("ul");
      list.className = "attempt-history";
      for (const attempt of row.attempts) {
        const item = document.createElement("li");
        item.append(makeStatus(attempt.status), document.createTextNode(" "));
        if (attempt.run_id) item.append(linkToRun(attempt.run_id, attempt.run_id));
        list.append(item);
      }
      historyCell.append(list);
      historyRow.append(historyCell);
      body.append(historyRow);
    }
  }
  table.append(head, body);
  const scroll = document.createElement("div");
  scroll.className = "table-scroll";
  scroll.append(table);
  card.append(scroll);

  const retrySelected = document.createElement("button");
  retrySelected.type = "button";
  retrySelected.className = "button secondary";
  retrySelected.textContent = "重试所选未成功行";
  retrySelected.disabled = !rows.some((row) => ["failed", "stopped"].includes(row.status));
  retrySelected.addEventListener("click", async () => {
    const rowNumbers = [...card.querySelectorAll("input[data-retry-row]:checked")]
      .map((checkbox) => Number(checkbox.dataset.retryRow));
    if (!rowNumbers.length) return;
    try {
      await api(`/api/table-runs/batches/${batch.id}/retry`, {
        row_numbers: rowNumbers,
        provider: batch.provider || "local-text",
      });
      await refreshBatches(batch.id);
    } catch (error) { message(error.message); }
  });
  card.append(retrySelected);
  return card;
}

async function refreshBatches(preferredId) {
  const { batches } = await api("/api/table-runs/batches");
  batchList.replaceChildren();
  if (!batches.length) {
    const empty = document.createElement("p");
    empty.className = "empty-state";
    empty.textContent = "还没有表格运行。";
    batchList.append(empty);
  }
  for (const batch of batches.slice().reverse()) batchList.append(renderBatch(batch));
  const active = batches.find((batch) => batch.id === preferredId);
  if (active) currentBatchId = active.id;
  if (batches.some((batch) => ["waiting", "running"].includes(batch.status))) {
    window.setTimeout(() => refreshBatches(preferredId), 1000);
  }
}

function resetImport() {
  previewVersion += 1;
  csvText = "";
  currentPreview = null;
  clearCurrentBatch();
  previewSection.hidden = true;
  mappingFields.hidden = true;
  mappingList.replaceChildren();
  idColumnSelect.replaceChildren(new Option("使用 CSV 行号", ""));
  previewButton.disabled = !workflowSelect.value || !csvInput.files?.[0];
  invalidateTrial();
}
workflowSelect.addEventListener("change", resetImport);
csvInput.addEventListener("change", resetImport);
idColumnSelect.addEventListener("change", () => {
  previewVersion += 1;
  clearCurrentBatch();
  invalidateTrial();
});
providerSelect.addEventListener("change", invalidateTrial);
previewButton.addEventListener("click", async () => {
  const request = preview();
  const version = previewVersion;
  try { await request; } catch (error) {
    if (version === previewVersion) message(error.message);
  }
});
trialButton.addEventListener("click", async () => {
  trialInProgress = true;
  trialCompleted = false;
  document.querySelector("#trial-results").hidden = true;
  const version = ++trialVersion;
  updateRunButtons();
  try { await trialSelected(version); } catch (error) { message(error.message); }
  finally {
    trialInProgress = false;
    updateRunButtons();
  }
});
startButton.addEventListener("click", async () => {
  batchStartInProgress = true;
  updateRunButtons();
  try { await startRemaining(); } catch (error) { message(error.message); }
  finally {
    batchStartInProgress = false;
    updateRunButtons();
  }
});
document.querySelector("#refresh-button").addEventListener("click", () => refreshBatches());
loadWorkflows().then(() => refreshBatches()).catch((error) => message(error.message));
