const folderInput = document.querySelector("#folder-input");
const attachmentInput = document.querySelector("#attachment-input");
const fileSummary = document.querySelector("#file-summary");
const selectedFilesList = document.querySelector("#selected-files");
const attachmentSummary = document.querySelector("#attachment-summary");
const attachedFilesList = document.querySelector("#attached-files");
const executionChoice = document.querySelector("#execution-choice");
const attachmentExecution = document.querySelector("#attachment-execution");
const executionHint = document.querySelector("#execution-hint");
const uploadProgress = document.querySelector("#upload-progress");
const uploadBar = document.querySelector("#upload-bar");
const uploadLabel = document.querySelector("#upload-label");
const uploadPercent = document.querySelector("#upload-percent");
const instructionInput = document.querySelector("#instruction");
const characterCount = document.querySelector("#character-count");
const runButton = document.querySelector("#run-button");
const instructionHint = document.querySelector("#instruction-hint");
const runNoteCopy = document.querySelector("#run-note-copy");
const formMessage = document.querySelector("#form-message");
const modelSelection = document.querySelector("#model-selection");
const modelSelectionStatus = document.querySelector("#model-selection-status");
const openRunForm = document.querySelector("#open-run-form");
const openRunId = document.querySelector("#open-run-id");
const runSection = document.querySelector("#run-section");
const runState = document.querySelector("#run-state");
const runSummary = document.querySelector("#run-summary");
const runControlButtons = document.querySelector("#run-control-buttons");
const pauseRunButton = document.querySelector("#pause-run");
const resumeRunButton = document.querySelector("#resume-run");
const cancelRunButton = document.querySelector("#cancel-run");
const runControlMessage = document.querySelector("#run-control-message");
const runControlLog = document.querySelector("#run-control-log");
const runReportMarkdownLink = document.querySelector("#run-report-markdown");
const runReportHtmlLink = document.querySelector("#run-report-html");
const runReportPreviewButton = document.querySelector("#run-report-preview-button");
const runReportPreview = document.querySelector("#run-report-preview");
const runReportPreviewMessage = document.querySelector("#run-report-preview-message");
const runReportPreviewContent = document.querySelector("#run-report-preview-content");
const runArtifactsLink = document.createElement("a");
runArtifactsLink.className = "text-button primary";
runArtifactsLink.textContent = "查看运行成果";
runArtifactsLink.hidden = true;
document.querySelector(".run-overview-actions").append(runArtifactsLink);
const runAgainLink = document.createElement("a");
runAgainLink.className = "text-button primary";
runAgainLink.textContent = "使用原参数重跑";
runAgainLink.title = "打开可编辑的原参数表单，确认后创建新运行";
runAgainLink.hidden = true;
document.querySelector(".run-overview-actions").append(runAgainLink);
const runReplayInfo = document.createElement("div");
runReplayInfo.className = "run-replay-info";
runReplayInfo.hidden = true;
runSummary.after(runReplayInfo);
const executionBadge = document.querySelector("#execution-badge");
const runProgress = document.querySelector("#run-progress");
const progressLabel = document.querySelector("#progress-label");
const fileRunPanel = document.querySelector("#file-run-panel");
const fileTaskStatus = document.querySelector("#file-task-status");
const fileTaskStatusLabel = document.querySelector("#file-task-status-label");
const fileTaskStatusMessage = document.querySelector("#file-task-status-message");
const fileTaskStatusActions = document.querySelector("#file-task-status-actions");
const fileTaskClarifications = document.querySelector("#file-task-clarifications");
const resultsLayout = document.querySelector(".results-layout");
const artifactGallery = document.querySelector("#artifact-gallery");
const artifactFilter = document.querySelector("#artifact-filter");
const artifactCount = document.querySelector("#artifact-count");
const artifactList = document.querySelector("#generated-artifact-list");
const artifactEmpty = document.querySelector("#artifact-empty");
const deliveryForm = document.querySelector("#delivery-form");
const deliverySelectionCount = document.querySelector("#delivery-selection-count");
const deliverySelectAll = document.querySelector("#delivery-select-all");
const deliveryClearSelection = document.querySelector("#delivery-clear-selection");
const deliveryPackageName = document.querySelector("#delivery-package-name");
const deliveryNote = document.querySelector("#delivery-note");
const deliveryFileList = document.querySelector("#delivery-file-list");
const deliveryMessage = document.querySelector("#delivery-message");
const deliverySubmit = document.querySelector("#delivery-submit");
const inputFileCount = document.querySelector("#input-file-count");
const inputFileList = document.querySelector("#input-file-list");
const sourceList = document.querySelector("#source-list");
const sourceCount = document.querySelector("#source-count");
const documentDetail = document.querySelector("#document-detail");
const recipeLibrary = document.querySelector("#recipe-library");
const recipeEmpty = document.querySelector("#recipe-empty");
const recipeEditor = document.querySelector("#recipe-editor");
const recipeName = document.querySelector("#recipe-name");
const recipeTemplate = document.querySelector("#recipe-template");
const recipeFields = document.querySelector("#recipe-fields");
const recipePreview = document.querySelector("#recipe-preview");
const recipeSource = document.querySelector("#recipe-source");
const recipeSave = document.querySelector("#recipe-save");
const recipeRun = document.querySelector("#recipe-run");
const recipeFormConfigure = document.querySelector("#recipe-form-configure");
const recipeFormOpen = document.querySelector("#recipe-form-open");
const recipeMessage = document.querySelector("#recipe-message");
const recipeApprovalMessage = document.querySelector("#recipe-approval-message");
const recipeResult = document.querySelector("#recipe-result");
const recipeResultRun = document.querySelector("#recipe-result-run");
const recipeResultOutput = document.querySelector("#recipe-result-output");
const recipeResultDetail = document.querySelector("#recipe-result-detail");
const recipeResultArtifact = document.querySelector("#recipe-result-artifact");
const recipeHistory = document.querySelector("#recipe-history");
const recipeHistoryEmpty = document.querySelector("#recipe-history-empty");
const recipeScheduleFrequency = document.querySelector("#recipe-schedule-frequency");
const recipeScheduleStart = document.querySelector("#recipe-schedule-start");
const recipeScheduleTimezone = document.querySelector("#recipe-schedule-timezone");
const recipeScheduleCreate = document.querySelector("#recipe-schedule-create");
const recipeScheduleMessage = document.querySelector("#recipe-schedule-message");
const recipeScheduleList = document.querySelector("#recipe-schedule-list");
const recipeScheduleEmpty = document.querySelector("#recipe-schedule-empty");
const recipeCreateDialog = document.querySelector("#recipe-create-dialog");
const recipeCreateForm = document.querySelector("#recipe-create-form");
const recipeCreateName = document.querySelector("#recipe-create-name");
const recipeCreateDescription = document.querySelector("#recipe-create-description");
const recipeCreateInstruction = document.querySelector("#recipe-create-instruction");
const recipeAddVariable = document.querySelector("#recipe-add-variable");
const recipeCreateFields = document.querySelector("#recipe-create-fields");
const recipeUseAttachment = document.querySelector("#recipe-use-attachment");
const recipeSourceLabel = document.querySelector("#recipe-source-label");
const recipeAttachmentLabelWrap = document.querySelector("#recipe-attachment-label-wrap");
const recipeAttachmentLabel = document.querySelector("#recipe-attachment-label");
const recipeCreateMessage = document.querySelector("#recipe-create-message");
const recipeCreateSave = document.querySelector("#recipe-create-save");

const state = {
  files: [],
  attachments: [],
  models: [],
  selectedModelId: "",
  executionManuallyChosen: false,
  run: null,
  selectedDocumentId: null,
  selectedArtifactIds: new Set(),
  deliveryExporting: false,
  submitting: false,
  retrying: new Set(),
  previewCache: new Map(),
  previewLoading: new Set(),
  artifactPreviewCache: new Map(),
  artifactPreviewLoading: new Set(),
  inputPreviewCache: new Map(),
  inputPreviewLoading: new Set(),
  inputPreviewOpen: new Set(),
  pollTimer: null,
  controlAction: null,
  runReportRunId: "",
  runReportPreviewRequest: 0,
  recipes: [],
  recipe: null,
  recipeHistory: [],
  recipeSchedules: [],
  recipeValues: {},
  recipeFileNames: {},
  recipeSourceDocument: null,
  recipeSourceInstruction: "",
  recipeVariableFields: [],
  recipeSourceRequest: 0,
  recipePreviewTimer: null,
  recipePreviewSequence: 0,
  recipeBusy: false,
  recipeScheduleBusy: false,
  pendingRecipeApproval: null,
  latestRecipeRun: null,
  focusedArtifactStep: null,
};

const successStatuses = new Set(["success", "succeeded", "complete", "completed"]);
const failedStatuses = new Set(["failed", "error", "unsuccessful", "cancelled", "canceled", "blocked"]);
const activeStatuses = new Set(["pending", "queued", "running", "processing", "retrying"]);
const activeRunStatuses = new Set(["pending", "queued", "running", "processing", "retrying", "paused", "cancelling"]);
const approvalStatuses = new Set(["awaiting_approval"]);
const answerStatuses = new Set([
  "awaiting_answer",
  "awaiting_user_answer",
  "waiting_for_answer",
  "needs_answer",
  "needs_your_answer",
  "clarification_needed",
]);

function statusOf(document) {
  const status = String(document.status || "pending").toLowerCase();
  if (successStatuses.has(status)) return "succeeded";
  if (failedStatuses.has(status)) return "failed";
  if (activeStatuses.has(status)) return status === "queued" ? "pending" : status;
  if (answerStatuses.has(status)) return "awaiting_answer";
  return status;
}

function localizedStatus(status) {
  return ({
    succeeded: "已完成",
    completed: "已完成",
    failed: "失败",
    paused: "已暂停",
    cancelling: "正在取消",
    cancelled: "已取消",
    canceled: "已取消",
    awaiting_approval: "等待审批",
    awaiting_answer: "等待答复",
    running: "运行中",
    pending: "排队中",
    queued: "排队中",
  })[status] || status;
}

function documentRows(run) {
  const raw = run.documents ?? run.results ?? run.items ?? [];
  const entries = Array.isArray(raw) ? raw : Object.entries(raw).map(([path, value]) => ({ path, ...value }));
  return entries.map((item, index) => {
    const source = typeof item === "string" ? { path: item } : item;
    const path = String(source.path ?? source.source_path ?? source.filename ?? source.name ?? `Document ${index + 1}`);
    const id = String(source.id ?? source.document_id ?? source.task_id ?? path);
    return {
      ...source,
      id,
      path,
      status: statusOf(source),
    };
  });
}

function normalizeRun(payload) {
  const run = payload.run && typeof payload.run === "object" ? payload.run : payload;
  return {
    ...run,
    run_id: String(run.run_id ?? run.id ?? ""),
    documents: documentRows(run),
    inputs: run.inputs && typeof run.inputs === "object" && !Array.isArray(run.inputs)
      ? run.inputs
      : [],
    artifacts: Array.isArray(run.artifacts) ? run.artifacts : [],
  };
}

function safeDocumentId(document) {
  return encodeURIComponent(document.id);
}

function resultUrl(document) {
  if (document.result_url) return document.result_url;
  return `/api/runs/${encodeURIComponent(state.run.run_id)}/documents/${safeDocumentId(document)}/result`;
}

function isFileRun(run = state.run) {
  return Boolean(run && run.execution && Array.isArray(run.inputs) && run.inputs.length > 0);
}

function selectedComposerMode() {
  if (state.attachments.length) return "attachments";
  if (state.files.length) return "folder";
  return null;
}

function setUploadProgress(value, label) {
  const progress = Math.max(0, Math.min(100, Math.round(value)));
  uploadBar.value = progress;
  uploadPercent.textContent = `${progress}%`;
  uploadLabel.textContent = label;
}

async function apiRequest(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: { Accept: "application/json", ...(options.headers || {}) },
  });
  if (!response.ok) {
    const detail = await response.text();
    let message = detail.trim();
    try {
      message = JSON.parse(detail).error || message;
    } catch {
      // Error bodies may also be plain text.
    }
    throw new Error(message || `请求失败（${response.status}）`);
  }
  if (response.status === 204) return {};
  const contentType = response.headers.get("content-type") || "";
  return contentType.includes("application/json") ? response.json() : {};
}

function renderModelCatalog(catalog) {
  const models = Array.isArray(catalog?.models)
    ? catalog.models.filter((model) => (
      model && typeof model.id === "string" && typeof model.provider === "string"
      && typeof model.model === "string"
    ))
    : [];
  const selectedModelId = typeof catalog?.selected_model_id === "string"
    ? catalog.selected_model_id
    : "";
  state.models = models;
  state.selectedModelId = selectedModelId;
  modelSelection.replaceChildren();
  for (const model of models) {
    const option = document.createElement("option");
    option.value = model.id;
    option.textContent = `${model.provider} · ${model.model}${model.available ? "" : "（当前不可用）"}`;
    modelSelection.append(option);
  }
  if (!models.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "未配置模型";
    modelSelection.append(option);
  }
  modelSelection.value = selectedModelId;
  modelSelection.disabled = models.length === 0;
}

async function loadModelCatalog() {
  try {
    renderModelCatalog(await apiRequest("/api/models"));
    modelSelectionStatus.classList.remove("model-selection-status-error");
    modelSelectionStatus.textContent = state.models.length
      ? "切换只影响新运行；历史运行会保留实际使用的模型。"
      : "当前没有已配置的模型。";
  } catch (error) {
    modelSelection.disabled = true;
    modelSelectionStatus.classList.add("model-selection-status-error");
    modelSelectionStatus.textContent = `无法加载模型列表。${error.message}`;
  }
}

async function selectModel() {
  const modelId = modelSelection.value;
  if (!modelId || modelId === state.selectedModelId) return;
  const previousModelId = state.selectedModelId;
  modelSelection.disabled = true;
  modelSelectionStatus.classList.remove("model-selection-status-error");
  modelSelectionStatus.textContent = "正在切换模型…";
  try {
    const catalog = await apiRequest("/api/models/selection", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model_id: modelId }),
    });
    renderModelCatalog(catalog);
    modelSelectionStatus.textContent = "模型已切换；此设置只影响新运行。";
  } catch (error) {
    modelSelection.value = previousModelId;
    modelSelectionStatus.classList.add("model-selection-status-error");
    modelSelectionStatus.textContent = `无法切换模型。${error.message}`;
    modelSelection.disabled = state.models.length === 0;
  }
}

function actualModelLabel(actualModel) {
  if (typeof actualModel === "string" && actualModel.trim()) return actualModel;
  if (!actualModel || typeof actualModel !== "object" || Array.isArray(actualModel)) return "";
  const provider = typeof actualModel.provider === "string" ? actualModel.provider : "";
  const model = typeof actualModel.model === "string" ? actualModel.model : "";
  if (provider && model) return `${provider} · ${model}`;
  for (const key of ["id", "profile_id", "model"]) {
    if (typeof actualModel[key] === "string" && actualModel[key].trim()) return actualModel[key];
  }
  return "";
}

function fallbackHint(reason) {
  if (typeof reason !== "string" || !reason.trim()) return "";
  const normalized = reason.trim().toLowerCase();
  if (normalized === "unavailable") return "所选模型不可用，系统已切换至备用模型。";
  if (normalized === "circuit open") return "所选模型暂时无法使用，系统已切换至备用模型。";
  if (normalized === "timeout") return "所选模型请求超时，系统已切换至备用模型。";
  if (normalized === "provider error") return "所选模型请求失败，系统已切换至备用模型。";
  if (/^http\s+\d{3}$/i.test(reason.trim())) {
    return `所选模型请求失败（${reason.trim().toUpperCase()}），系统已切换至备用模型。`;
  }
  return "所选模型未能完成请求，系统已切换至备用模型。";
}

function setMessage(message, kind = "error") {
  formMessage.textContent = message;
  formMessage.classList.toggle("success", kind === "success");
  formMessage.hidden = !message;
}

function updateSubmitButton() {
  const runBusy = state.run && state.run.documents.some((document) =>
    activeStatuses.has(document.status) || approvalStatuses.has(document.status) || answerStatuses.has(document.status));
  const mode = selectedComposerMode();
  runButton.disabled = state.submitting || runBusy || !mode || !instructionInput.value.trim();
  runButton.querySelector("span:first-child").textContent = state.submitting
    ? state.attachments.length ? "正在上传…" : "正在启动…"
    : mode === "attachments" ? "运行文件任务" : "处理文件夹";
}

function renderSelectedFiles() {
  const count = state.files.length;
  fileSummary.textContent = count
    ? `已选择 ${count} 份受支持的文档。`
    : "选择文件夹后可查看支持的文档。";
  selectedFilesList.replaceChildren();
  selectedFilesList.hidden = count === 0;
  state.files.slice(0, 6).forEach((file) => {
    const item = document.createElement("li");
    item.textContent = file.path;
    item.title = file.path;
    selectedFilesList.append(item);
  });
  if (count > 6) {
    const more = document.createElement("li");
    more.textContent = `另有 ${count - 6} 份`;
    selectedFilesList.append(more);
  }
  updateSubmitButton();
}

function localCsvAvailable() {
  return state.attachments.length === 2 && state.attachments.every((item) => /\.csv$/i.test(item.path));
}

function renderAttachments() {
  const count = state.attachments.length;
  attachmentSummary.textContent = count
    ? `已添加 ${count} 个文件，这些文件会一并提供给任务。`
    : "添加一个或多个文件作为任务输入。";
  attachedFilesList.replaceChildren();
  attachedFilesList.hidden = count === 0;
  for (const attachment of state.attachments) {
    const item = document.createElement("li");
    item.className = "attached-file-row";

    const details = document.createElement("details");
    details.className = "attached-file-preview";
    const summary = document.createElement("summary");
    const name = document.createElement("strong");
    name.textContent = attachment.path;
    name.title = attachment.path;
    const meta = document.createElement("span");
    meta.textContent = `${formatBytes(attachment.file.size)} · ${attachment.file.type || "file"}`;
    summary.append(name, meta);
    const preview = document.createElement("pre");
    preview.className = "preview-content";
    preview.textContent = attachment.preview || "此文件类型暂不支持文本预览。";
    details.append(summary, preview);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-file-button";
    remove.textContent = "移除";
    remove.setAttribute("aria-label", `移除 ${attachment.path}`);
    remove.addEventListener("click", () => {
      state.attachments = state.attachments.filter((candidate) => candidate.path !== attachment.path);
      if (!state.executionManuallyChosen) {
        attachmentExecution.value = localCsvAvailable() ? "local" : "agent";
      }
      renderAttachments();
    });

    item.append(details, remove);
    attachedFilesList.append(item);
  }

  executionChoice.hidden = count === 0;
  const localAvailable = localCsvAvailable();
  attachmentExecution.querySelector('option[value="local"]').disabled = !localAvailable;
  if (!localAvailable && attachmentExecution.value === "local") {
    attachmentExecution.value = "agent";
  } else if (!state.executionManuallyChosen) {
    attachmentExecution.value = localAvailable ? "local" : "agent";
  }
  executionHint.textContent = attachmentExecution.value === "local"
    ? "在本工作区本地运行，不调用模型。选择两个 CSV 文件即可合并表格并生成摘要。"
    : "通过现有审批策略将所选文件和指令发送给已配置的模型。";

  if (count) {
    instructionHint.textContent = "代理会同时收到所有已添加文件和这条指令。";
    runNoteCopy.textContent = "输入文件与生成的成果分开保存。";
  } else {
    instructionHint.textContent = "同一条指令将应用于每份所选文档。";
    runNoteCopy.textContent = "每份源文件都会生成独立结果。";
  }
  updateSubmitButton();
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function availableRunArtifacts() {
  return (state.run?.artifacts || []).filter((artifact) => artifact.status !== "missing");
}

function setRunReportPreviewMessage(message, kind = "") {
  runReportPreviewMessage.textContent = message;
  runReportPreviewMessage.classList.toggle("error", kind === "error");
  runReportPreviewMessage.hidden = !message;
}

function resetRunReportPreview(runId = "") {
  state.runReportRunId = runId;
  state.runReportPreviewRequest += 1;
  runReportPreview.hidden = true;
  runReportPreview.setAttribute("aria-busy", "false");
  runReportPreviewButton.disabled = !runId;
  runReportPreviewButton.textContent = "预览运行报告";
  runReportPreviewButton.setAttribute("aria-expanded", "false");
  runReportPreviewContent.textContent = "";
  runReportPreviewContent.hidden = true;
  setRunReportPreviewMessage("");
}

function renderRunReportControls() {
  const runId = state.run?.run_id || "";
  if (state.runReportRunId !== runId) resetRunReportPreview(runId);
  const encodedRunId = encodeURIComponent(runId);
  runReportMarkdownLink.hidden = !runId;
  runReportHtmlLink.hidden = !runId;
  runReportMarkdownLink.href = `/api/runs/${encodedRunId}/report.md`;
  runReportHtmlLink.href = `/api/runs/${encodedRunId}/report.html`;
}

async function toggleRunReportPreview() {
  const runId = state.runReportRunId;
  if (!runId) return;
  if (!runReportPreview.hidden) {
    resetRunReportPreview(runId);
    return;
  }

  runReportPreview.hidden = false;
  runReportPreview.setAttribute("aria-busy", "true");
  runReportPreviewButton.textContent = "隐藏运行报告";
  runReportPreviewButton.setAttribute("aria-expanded", "true");
  runReportPreviewContent.hidden = true;
  setRunReportPreviewMessage("正在加载运行报告…");
  const requestId = ++state.runReportPreviewRequest;
  let failureMessage = "无法加载运行报告，请检查本地服务后重试。";
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/report.md`, {
      headers: { Accept: "text/markdown" },
    });
    const markdown = await response.text();
    if (!response.ok) {
      failureMessage = response.status === 404
        ? "未找到此运行的报告，运行记录可能已被移除。"
        : "运行报告暂时无法生成，请稍后重试。";
      throw new Error(failureMessage);
    }
    if (!markdown.trim()) {
      failureMessage = "运行报告暂无可显示的内容，请稍后重试。";
      throw new Error(failureMessage);
    }
    if (requestId !== state.runReportPreviewRequest || state.run?.run_id !== runId) return;
    runReportPreviewContent.textContent = markdown;
    runReportPreviewContent.hidden = false;
    setRunReportPreviewMessage("");
  } catch {
    if (requestId !== state.runReportPreviewRequest || state.run?.run_id !== runId) return;
    setRunReportPreviewMessage(failureMessage, "error");
  } finally {
    if (requestId === state.runReportPreviewRequest) {
      runReportPreview.setAttribute("aria-busy", "false");
    }
  }
}

function renderRun() {
  if (!state.run) return;
  const fileRun = isFileRun();
  const documents = state.run.documents;
  const successes = documents.filter((document) => document.status === "succeeded").length;
  const failures = documents.filter((document) => document.status === "failed").length;
  const approvals = documents.filter((document) => approvalStatuses.has(document.status)).length;
  const answers = documents.filter((document) => answerStatuses.has(document.status)).length;
  const finished = successes + failures;
  const total = documents.length;
  const status = String(state.run.status || "").toLowerCase();
  const paused = status === "paused";
  const cancelling = status === "cancelling";
  const cancelled = status === "cancelled" || status === "canceled";
  const terminal = cancelled || successStatuses.has(status) || failedStatuses.has(status);
  const active = !terminal && (finished < total || activeRunStatuses.has(status));
  const working = documents.filter((document) => activeStatuses.has(document.status)).length;

  runSection.hidden = false;
  const availableArtifacts = availableRunArtifacts();
  runArtifactsLink.hidden = availableArtifacts.length === 0;
  runArtifactsLink.href = `/run-artifacts?run_id=${encodeURIComponent(state.run.run_id)}`;
  runArtifactsLink.textContent = `查看运行成果（${availableArtifacts.length}）`;
  renderRunReportControls();
  const hasWorkflowInputs = state.run.inputs
    && typeof state.run.inputs === "object"
    && !Array.isArray(state.run.inputs);
  const workflowId = typeof state.run.workflow_id === "string" ? state.run.workflow_id : "";
  runAgainLink.hidden = !workflowId || !hasWorkflowInputs;
  if (!runAgainLink.hidden) {
    const query = new URLSearchParams({ source_run_id: state.run.run_id });
    runAgainLink.href = `/workflow-forms/${encodeURIComponent(workflowId)}?${query}`;
  }
  const compareCurrent = document.querySelector("#compare-current");
  if (compareCurrent) {
    compareCurrent.hidden = active || failures > 0 || cancelled;
    compareCurrent.dataset.runId = state.run.run_id;
  }
  renderRunControls(active, paused, terminal, cancelling);
  sourceCount.textContent = String(total);
  runProgress.max = Math.max(1, total);
  runProgress.value = finished;
  progressLabel.textContent = `${finished} / ${total}`;
  runState.dataset.busy = String(active && !paused);
  runState.classList.toggle(
    "complete",
    !active && failures === 0 && !cancelled && !failedStatuses.has(status),
  );
  runState.classList.toggle(
    "failed",
    cancelled || (!active && (failedStatuses.has(status) || (failures > 0 && successes === 0))),
  );
  runState.classList.toggle("paused", paused);
  runState.classList.toggle("cancelled", cancelled);
  runState.querySelector("span:last-child").textContent = cancelled
    ? "已取消"
    : cancelling
      ? "正在取消"
    : paused
      ? "已暂停"
      : active
        ? answers ? "等待你的答复" : approvals && !working ? "等待审批" : "运行中"
        : failures
          ? "需要检查"
          : failedStatuses.has(status)
            ? "运行失败"
          : "已完成";

  if (cancelled) {
    runSummary.textContent = `运行已取消，${successes} 项已完成，${total - successes} 项未完成。已生成的产物仍可查看。`;
  } else if (cancelling) {
    runSummary.textContent = `已提交取消请求，正在等待当前步骤停止。${successes} 项已完成，已生成的产物仍可查看。`;
  } else if (paused) {
    runSummary.textContent = `运行已暂停，${successes} 项已完成，${working} 项处理中，${answers} 项等待答复，${approvals} 项等待审批。`;
  } else if (active) {
    runSummary.textContent = `${successes} 项已完成 · ${working} 项处理中 · ${answers} 项等待答复 · ${approvals} 项等待审批 · ${failures} 项需处理`;
  } else if (failures) {
    runSummary.textContent = `${successes} 项结果已就绪 · ${failures} 项未成功，可单独重试。`;
  } else if (failedStatuses.has(status)) {
    runSummary.textContent = "工作流运行失败，可查看失败详情并使用已保存输入重新运行。";
  } else if (fileRun) {
    runSummary.textContent = `已提供 ${state.run.inputs.length} 个附件，生成 ${availableArtifacts.length} 项产物。`;
  } else if (state.run.execution === "task-recipe") {
    runSummary.textContent = "工作流已完成，可查看或下载本次运行成果。";
  } else {
    runSummary.textContent = `${total} 份文档均已完成，可打开源文档查看或下载结果。`;
  }

  renderRunReplayInfo();
  executionBadge.hidden = !fileRun;
  executionBadge.textContent = state.run.execution === "local"
    ? "本地执行 · 不调用模型"
    : "模型代理 · 遵循审批策略";
  fileRunPanel.hidden = !fileRun;
  resultsLayout.hidden = fileRun;
  artifactGallery.hidden = false;
  renderArtifacts();
  focusArtifactStepFromHash();
  if (fileRun) {
    renderFileRun();
  } else {
    renderSourceList();
    renderDocumentDetail();
  }
  updateSubmitButton();
}

function renderRunReplayInfo() {
  const run = state.run;
  const workflowId = typeof run?.workflow_id === "string" ? run.workflow_id : "";
  if (!workflowId) {
    runReplayInfo.hidden = true;
    runReplayInfo.replaceChildren();
    return;
  }

  const openDetails = new Set(
    [...runReplayInfo.querySelectorAll("details[open]")].map((details) => details.dataset.replayDetails),
  );
  runReplayInfo.replaceChildren();
  const sourceRunId = typeof run.source_run_id === "string" ? run.source_run_id : "";
  if (sourceRunId) {
    const source = document.createElement("p");
    source.className = "run-replay-relation";
    source.append(document.createTextNode("来源运行："));
    const link = document.createElement("a");
    link.href = `/folder-tasks?run_id=${encodeURIComponent(sourceRunId)}`;
    link.textContent = `${sourceRunId} · 查看详情`;
    source.append(link);
    runReplayInfo.append(source);
    runReplayInfo.append(renderInputDifferences(run.input_differences));
    const differenceDetails = runReplayInfo.querySelector(".run-input-differences details");
    if (differenceDetails) {
      differenceDetails.dataset.replayDetails = "input-differences";
      differenceDetails.open = openDetails.has("input-differences");
    }
  }

  const replayIds = Array.isArray(run.replay_run_ids)
    ? run.replay_run_ids.filter((id) => typeof id === "string" && id)
    : [];
  if (replayIds.length) {
    const replays = document.createElement("div");
    replays.className = "run-replay-relation";
    const label = document.createElement("span");
    label.textContent = "基于此运行创建的新运行：";
    replays.append(label);
    const links = document.createElement("span");
    links.className = "run-replay-links";
    for (const runId of replayIds) {
      const link = document.createElement("a");
      link.href = `/folder-tasks?run_id=${encodeURIComponent(runId)}`;
      link.textContent = `${runId} · 查看详情`;
      links.append(link);
    }
    replays.append(links);
    runReplayInfo.append(replays);
  }

  if (run.inputs && typeof run.inputs === "object" && !Array.isArray(run.inputs)) {
    const details = document.createElement("details");
    details.dataset.replayDetails = "current-inputs";
    details.open = openDetails.has("current-inputs");
    const summary = document.createElement("summary");
    summary.textContent = "查看本次输入参数";
    const inputs = document.createElement("pre");
    inputs.className = "recipe-history-output";
    inputs.textContent = JSON.stringify(run.inputs, null, 2);
    details.append(summary, inputs);
    runReplayInfo.append(details);
  }
  runReplayInfo.hidden = runReplayInfo.childElementCount === 0;
}

function renderInputDifferences(differences) {
  const container = document.createElement("div");
  container.className = "run-input-differences";
  if (!Array.isArray(differences)) {
    container.textContent = "未提供参数差异记录。";
    return container;
  }
  if (differences.length === 0) {
    container.textContent = "参数与原运行相同。";
    return container;
  }
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = `查看参数差异（${differences.length}）`;
  const table = document.createElement("table");
  table.className = "run-input-difference-table";
  const header = document.createElement("tr");
  for (const label of ["参数", "原值", "当前值"]) {
    const cell = document.createElement("th");
    cell.textContent = label;
    header.append(cell);
  }
  const head = document.createElement("thead");
  head.append(header);
  const body = document.createElement("tbody");
  for (const difference of differences) {
    if (!difference || typeof difference !== "object") continue;
    const row = document.createElement("tr");
    for (const value of [difference.field, difference.original, difference.current]) {
      const cell = document.createElement("td");
      cell.textContent = value === undefined ? "（未提供）"
        : typeof value === "string" ? value
          : JSON.stringify(value);
      row.append(cell);
    }
    body.append(row);
  }
  table.append(head, body);
  const tableWrap = document.createElement("div");
  tableWrap.className = "run-input-difference-table-wrap";
  tableWrap.append(table);
  details.append(summary, tableWrap);
  container.append(details);
  return container;
}

function renderRunControls(active, paused, terminal, cancelling = false) {
  const canControl = state.run.execution === "agent" && !terminal && !cancelling && (active || paused);
  runControlButtons.hidden = !canControl;
  pauseRunButton.hidden = paused;
  resumeRunButton.hidden = !paused;
  cancelRunButton.hidden = !canControl;
  for (const button of [pauseRunButton, resumeRunButton, cancelRunButton]) {
    button.disabled = Boolean(state.controlAction) || cancelling;
  }
  if (state.controlAction) {
    runControlMessage.textContent = state.controlAction === "pause"
      ? "正在暂停运行……"
      : state.controlAction === "resume"
        ? "正在继续运行……"
        : "正在取消运行……";
    runControlMessage.hidden = false;
  } else if (cancelling) {
    runControlMessage.textContent = "已提交取消请求，等待当前步骤停止。";
    runControlMessage.hidden = false;
  } else if (runControlMessage.textContent === "已提交取消请求，等待当前步骤停止。") {
    runControlMessage.textContent = "";
    runControlMessage.hidden = true;
  }
  renderRunControlLog();
}

function renderRunControlLog() {
  const entries = Array.isArray(state.run.control_log) ? state.run.control_log : [];
  runControlLog.replaceChildren();
  runControlLog.hidden = entries.length === 0;
  for (const entry of entries) {
    const item = document.createElement("li");
    const actionText = ({ pause: "已暂停运行", resume: "已继续运行", cancel: "已取消运行" })[entry.action]
      || "运行状态已更新";
    const timestamp = Number(entry.timestamp);
    const date = Number.isFinite(timestamp)
      ? new Date(timestamp < 1e12 ? timestamp * 1000 : timestamp)
      : new Date(entry.timestamp);
    const timeText = Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN");
    item.textContent = timeText ? `${timeText} · ${actionText}` : actionText;
    runControlLog.append(item);
  }
}

function renderFileRun() {
  renderFileTaskStatus();
  const inputs = state.run.inputs;
  inputFileCount.textContent = String(inputs.length);
  inputFileList.replaceChildren();

  for (const input of inputs) {
    const card = document.createElement("article");
    card.className = "file-run-item input-file-item";
    const heading = document.createElement("div");
    heading.className = "file-run-item-heading";
    const name = document.createElement("strong");
    name.textContent = input.path;
    name.title = input.path;
    const size = document.createElement("span");
    size.textContent = formatBytes(Number(input.size || 0));
    heading.append(name, size);
    const actions = document.createElement("div");
    actions.className = "artifact-actions";
    const download = document.createElement("a");
    download.className = "download-link";
    download.href = input.download_url || inputDownloadUrl(input);
    download.download = inputName(input).split("/").pop();
    download.textContent = "下载本次副本";
    actions.append(download);

    const details = document.createElement("details");
    const key = `${state.run.run_id}:${input.id ?? input.path}`;
    details.open = state.inputPreviewOpen.has(key);
    const summary = document.createElement("summary");
    summary.textContent = "预览本次运行使用的内容";
    const preview = document.createElement("div");
    preview.className = "artifact-preview input-preview";
    preview.textContent = "展开后读取已保存的附件副本。";
    details.addEventListener("toggle", () => {
      if (details.open) {
        state.inputPreviewOpen.add(key);
        renderInputPreview(input, preview);
      } else {
        state.inputPreviewOpen.delete(key);
      }
    });
    details.append(summary, preview);
    card.append(heading, actions, details);
    inputFileList.append(card);
    if (details.open) renderInputPreview(input, preview);
  }
}

function inputName(input) {
  return String(input.path ?? input.name ?? "未命名附件");
}

function inputDownloadUrl(input) {
  if (!input.id || !state.run?.run_id) return "#";
  return `/api/runs/${encodeURIComponent(state.run.run_id)}/inputs/${encodeURIComponent(input.id)}/download`;
}

function inputPreviewUrl(input) {
  if (input.preview_url) return input.preview_url;
  if (!input.id || !state.run?.run_id) return "";
  return `/api/runs/${encodeURIComponent(state.run.run_id)}/inputs/${encodeURIComponent(input.id)}/preview`;
}

function inputKind(input) {
  const path = String(input.path || "").toLowerCase();
  const mediaType = String(input.media_type || "").toLowerCase();
  if (path.endsWith(".csv") || mediaType.includes("csv")) return "csv";
  if (
    [".md", ".markdown"].some((extension) => path.endsWith(extension)) ||
    mediaType.includes("markdown")
  ) {
    return "markdown";
  }
  if (
    [".txt", ".text"].some((extension) => path.endsWith(extension)) ||
    mediaType.startsWith("text/")
  ) {
    return "text";
  }
  return "other";
}

function renderInputPreview(input, container) {
  const key = `${state.run.run_id}:${input.id ?? input.path}`;
  const content = state.inputPreviewCache.get(key);
  if (content !== undefined) {
    container.replaceChildren();
    if (inputKind(input) === "csv") {
      renderCsvPreview(container, content);
    } else if (inputKind(input) === "markdown" || inputKind(input) === "text") {
      const text = document.createElement("pre");
      text.className = "preview-content";
      text.textContent = content;
      container.append(text);
    } else {
      container.textContent = "此文件类型暂不支持文本预览。";
    }
    return;
  }
  if (state.inputPreviewLoading.has(key)) {
    container.textContent = "正在读取附件副本…";
    return;
  }
  container.textContent = inputKind(input) === "other"
    ? "此文件类型暂不支持文本预览。"
    : "正在读取附件副本…";
  if (inputKind(input) !== "other") void loadInputPreview(input, key);
}

async function loadInputPreview(input, key) {
  const url = inputPreviewUrl(input);
  if (!url) {
    state.inputPreviewCache.set(key, "附件预览不可用。");
    renderRun();
    return;
  }
  state.inputPreviewLoading.add(key);
  try {
    const response = await fetch(url, { headers: { Accept: "text/plain" } });
    if (!response.ok) throw new Error(`预览加载失败（${response.status}）`);
    state.inputPreviewCache.set(key, await response.text());
  } catch (error) {
    state.inputPreviewCache.set(key, `附件预览不可用，请下载本次副本查看。\n\n${error.message}`);
  } finally {
    state.inputPreviewLoading.delete(key);
    renderRun();
  }
}

function renderArtifacts() {
  const artifacts = state.run?.artifacts || [];
  const availableArtifacts = artifacts.filter((artifact) => artifact.status !== "missing");
  const registeredIds = new Set(availableArtifacts.map((artifact) => String(artifact.artifact_id ?? artifact.id)));
  state.selectedArtifactIds = new Set(
    [...state.selectedArtifactIds].filter((artifactId) => registeredIds.has(artifactId)),
  );
  const selectedKind = artifactFilter.value;
  const visible = artifacts.filter((artifact) =>
    selectedKind === "all" || artifactDisplayKind(artifact) === selectedKind);
  artifactCount.textContent = String(availableArtifacts.length);
  artifactList.replaceChildren();
  artifactEmpty.hidden = artifacts.length > 0 && visible.length > 0;
  artifactEmpty.textContent = artifacts.length
    ? "此类型下没有产物。"
    : "本次运行暂无已登记且存在的产物。";

  const stepGroups = new Map();
  for (const artifact of visible) {
    const stepKey = String(artifact.source_step || artifact.source_step_name || "未记录");
    const stepLabel = String(artifact.source_step_name || artifact.source_step || "未记录");
    if (!stepGroups.has(stepKey)) stepGroups.set(stepKey, { label: stepLabel, artifacts: [] });
    stepGroups.get(stepKey).artifacts.push(artifact);
  }

  for (const [stepKey, group] of stepGroups) {
    const section = document.createElement("section");
    section.className = "artifact-step-group";
    section.dataset.sourceStep = stepKey;
    const stepHeading = document.createElement("h3");
    stepHeading.className = "artifact-step-heading";
    stepHeading.textContent = group.label;
    const stepList = document.createElement("div");
    stepList.className = "artifact-step-list";

    for (const artifact of group.artifacts) {
      const artifactId = String(artifact.artifact_id ?? artifact.id ?? artifact.path);
      const path = String(artifact.path ?? artifact.name ?? "未命名产物");
      const displayName = String(artifact.display_name || path);
      const missing = artifact.status === "missing";
      const card = document.createElement("article");
      card.className = `file-run-item artifact-item${missing ? " artifact-missing" : ""}`;
      card.dataset.sourceStep = stepKey;
      const heading = document.createElement("div");
      heading.className = "artifact-item-heading";
      const name = document.createElement("strong");
      name.textContent = displayName;
      name.title = path;
      const metadata = document.createElement("span");
      metadata.textContent = missing
        ? `${artifactKindLabel(artifactDisplayKind(artifact))} · 未生成`
        : `${artifactKindLabel(artifactDisplayKind(artifact))} · ${formatBytes(Number(artifact.size || 0))}`;

      if (missing) {
        heading.append(name, metadata);
        const source = document.createElement("p");
        source.className = "artifact-source";
        source.textContent = path;
        card.append(heading, source);
      } else {
        const selection = document.createElement("label");
        selection.className = "artifact-select";
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.disabled = isRunActive() || state.deliveryExporting;
        checkbox.checked = state.selectedArtifactIds.has(artifactId);
        checkbox.setAttribute("aria-label", `选择交付成果：${path}`);
        checkbox.addEventListener("change", () => {
          if (checkbox.checked) state.selectedArtifactIds.add(artifactId);
          else state.selectedArtifactIds.delete(artifactId);
          updateDeliveryControls();
        });
        selection.append(checkbox, name);
        heading.append(selection, metadata);

        const source = document.createElement("p");
        source.className = "artifact-source";
        source.textContent = path;

        const actions = document.createElement("div");
        actions.className = "artifact-actions";
        const download = document.createElement("a");
        download.className = "download-link";
        download.href = artifact.download_url || "#";
        download.download = path.split("/").pop();
        download.textContent = "下载文件";
        actions.append(download);

        const preview = createArtifactPreview(artifact, artifactId, path);
        card.append(heading, source, actions, preview);
      }
      stepList.append(card);
    }
    section.append(stepHeading, stepList);
    artifactList.append(section);
  }
  deliveryForm.hidden = availableArtifacts.length === 0;
  updateDeliveryControls();
}

function focusArtifactStepFromHash() {
  const sourceStep = new URLSearchParams(window.location.hash.slice(1)).get("step");
  if (!sourceStep || !state.run) return;
  const focusKey = `${state.run.run_id}:${sourceStep}`;
  if (state.focusedArtifactStep === focusKey) return;
  const card = [...artifactList.children].find((item) => item.dataset.sourceStep === sourceStep);
  if (!card) return;
  state.focusedArtifactStep = focusKey;
  card.tabIndex = -1;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.focus({ preventScroll: true });
}

function updateDeliveryControls() {
  const artifacts = state.run?.artifacts || [];
  const selectedArtifacts = artifacts.filter((artifact) =>
    state.selectedArtifactIds.has(String(artifact.artifact_id ?? artifact.id)));
  const selectedCount = selectedArtifacts.length;
  const busy = isRunActive() || state.deliveryExporting;
  deliverySelectionCount.textContent = selectedCount
    ? `已选择 ${selectedCount} 项成果，保留原有相对目录。`
    : "请勾选要交付的成果，并核对下方包内文件。";
  deliveryFileList.replaceChildren();
  for (const path of [
    ...selectedArtifacts.map((artifact) => String(artifact.path ?? artifact.name)),
    "交付说明.md",
    "文件清单.md",
  ]) {
    const item = document.createElement("li");
    item.textContent = path;
    deliveryFileList.append(item);
  }
  deliverySubmit.disabled = busy || selectedCount === 0;
  deliverySubmit.querySelector("span:first-child").textContent = state.deliveryExporting
    ? "正在生成 ZIP…"
    : isRunActive() ? "运行完成后可下载" : "下载 ZIP 交付包";
  deliverySelectAll.disabled = busy || artifacts.length === 0;
  deliveryClearSelection.disabled = busy || selectedCount === 0;
  deliveryPackageName.disabled = state.deliveryExporting;
  deliveryNote.disabled = state.deliveryExporting;
  for (const checkbox of artifactList.querySelectorAll(".artifact-select input")) {
    checkbox.disabled = busy;
  }
}

function setDeliveryMessage(message, kind = "error") {
  deliveryMessage.textContent = message;
  deliveryMessage.classList.toggle("success", kind === "success");
  deliveryMessage.hidden = !message;
}

function downloadFilename(response, packageName) {
  const disposition = response.headers.get("content-disposition") || "";
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (encoded) {
    try {
      return decodeURIComponent(encoded);
    } catch {
      return encoded;
    }
  }
  const fallback = packageName || "运行成果交付包";
  return /\.zip$/i.test(fallback) ? fallback : `${fallback}.zip`;
}

async function exportDeliveryBundle(event) {
  event.preventDefault();
  if (deliverySubmit.disabled || !state.run) return;
  const runId = state.run.run_id;
  const artifactIds = [...state.selectedArtifactIds];
  const packageName = deliveryPackageName.value.trim();
  const note = deliveryNote.value.trim();
  setDeliveryMessage("");
  state.deliveryExporting = true;
  updateDeliveryControls();
  try {
    const response = await fetch(
      `/api/runs/${encodeURIComponent(runId)}/delivery-bundle`,
      {
        method: "POST",
        headers: { Accept: "application/zip", "Content-Type": "application/json" },
        body: JSON.stringify({
          artifact_ids: artifactIds,
          package_name: packageName,
          note,
        }),
      },
    );
    if (!response.ok) {
      const detail = await response.text();
      let message = detail.trim();
      try {
        message = JSON.parse(detail).error || message;
      } catch {
        // 服务端也可能直接返回文本错误。
      }
      throw new Error(message || `导出失败（${response.status}）`);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = downloadFilename(response, packageName);
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    setDeliveryMessage(`已下载 ${link.download}，包含 ${artifactIds.length} 项成果及中文交付说明、文件清单。`, "success");
  } catch (error) {
    setDeliveryMessage(`无法生成交付包：${error.message}`);
  } finally {
    state.deliveryExporting = false;
    updateDeliveryControls();
  }
}

deliverySelectAll.addEventListener("click", () => {
  if (isRunActive() || state.deliveryExporting) return;
  state.selectedArtifactIds = new Set(
    (state.run?.artifacts || []).map((artifact) => String(artifact.artifact_id ?? artifact.id)),
  );
  renderArtifacts();
});

deliveryClearSelection.addEventListener("click", () => {
  if (isRunActive() || state.deliveryExporting) return;
  state.selectedArtifactIds.clear();
  renderArtifacts();
});

deliveryForm.addEventListener("submit", exportDeliveryBundle);

function artifactKindLabel(kind) {
  return ({ text: "文本", markdown: "Markdown", image: "图片", csv: "CSV 表格", other: "其他文件" })[kind] || "其他文件";
}

function artifactDisplayKind(artifact) {
  if (["markdown", "csv", "image"].includes(artifact.kind)) return artifact.kind;
  if (artifact.kind === "text" || artifactSupportsTextPreview(artifact)) return "text";
  const path = String(artifact.path || artifact.name || "").toLowerCase();
  const mediaType = String(artifact.media_type || "").toLowerCase();
  if (mediaType.startsWith("image/") || /\.(avif|bmp|gif|jpe?g|png|svg|webp)$/.test(path)) return "image";
  if (mediaType.includes("csv") || path.endsWith(".csv")) return "csv";
  if (mediaType.includes("markdown") || /\.(md|markdown)$/.test(path)) return "markdown";
  return "other";
}

function createArtifactPreview(artifact, artifactId, name) {
  const preview = document.createElement("div");
  preview.className = "artifact-preview";
  const kind = artifactDisplayKind(artifact);
  if (kind === "image") {
    const image = document.createElement("img");
    image.src = artifact.preview_url;
    image.alt = name;
    image.loading = "lazy";
    image.addEventListener("error", () => {
      preview.textContent = "图片预览暂不可用。";
    }, { once: true });
    preview.append(image);
    return preview;
  }
  if (kind !== "markdown" && kind !== "csv" && kind !== "text") {
    preview.textContent = "此文件类型暂不支持在线预览。";
    return preview;
  }

  const content = state.artifactPreviewCache.get(artifactId);
  if (content !== undefined) {
    if (kind === "csv") renderCsvPreview(preview, content);
    else {
      const text = document.createElement("pre");
      text.className = "preview-content";
      text.textContent = content;
      preview.append(text);
    }
  } else if (!state.artifactPreviewLoading.has(artifactId)) {
    preview.textContent = "正在加载预览…";
    preview.classList.add("preview-placeholder");
    void loadArtifactPreview(artifact);
  } else {
    preview.textContent = "正在加载预览…";
    preview.classList.add("preview-placeholder");
  }
  return preview;
}

function artifactSupportsTextPreview(artifact) {
  const mediaType = String(artifact.media_type || "").split(";", 1)[0].toLowerCase();
  return mediaType.startsWith("text/")
    || [".txt", ".text", ".json", ".xml", ".yaml", ".yml", ".log", ".py", ".js", ".css"]
      .some((extension) => String(artifact.path || artifact.name || "").toLowerCase().endsWith(extension));
}

function renderCsvPreview(container, content) {
  const rows = parseCsv(content);
  if (!rows.length) {
    container.textContent = "表格没有可显示的内容。";
    return;
  }
  const table = document.createElement("table");
  table.className = "artifact-csv-table";
  const header = document.createElement("thead");
  const headerRow = document.createElement("tr");
  rows[0].slice(0, 12).forEach((cell) => {
    const heading = document.createElement("th");
    heading.textContent = cell;
    headerRow.append(heading);
  });
  header.append(headerRow);
  const body = document.createElement("tbody");
  rows.slice(1, 31).forEach((row) => {
    const tableRow = document.createElement("tr");
    row.slice(0, 12).forEach((cell) => {
      const item = document.createElement("td");
      item.textContent = cell;
      tableRow.append(item);
    });
    body.append(tableRow);
  });
  table.append(header, body);
  container.append(table);
  if (rows.length > 31 || rows.some((row) => row.length > 12)) {
    const note = document.createElement("p");
    note.className = "field-hint";
    note.textContent = `仅预览前 ${Math.min(rows.length - 1, 30)} 行和前 12 列，下载文件可查看完整表格。`;
    container.append(note);
  }
}

function parseCsv(content) {
  const rows = [];
  let row = [];
  let cell = "";
  let quoted = false;
  for (let index = 0; index < content.length; index += 1) {
    const character = content[index];
    if (quoted && character === '"' && content[index + 1] === '"') {
      cell += '"';
      index += 1;
    } else if (character === '"') {
      quoted = !quoted;
    } else if (!quoted && character === ",") {
      row.push(cell);
      cell = "";
    } else if (!quoted && (character === "\n" || character === "\r")) {
      if (character === "\r" && content[index + 1] === "\n") index += 1;
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += character;
    }
  }
  if (cell || row.length || content.endsWith(",")) {
    row.push(cell);
    rows.push(row);
  }
  if (rows.at(-1)?.every((value) => value === "")) rows.pop();
  return rows;
}

function renderFileTaskStatus() {
  const task = state.run.documents[0];
  fileTaskStatus.hidden = !task;
  if (!task) return;

  const status = task.status;
  fileTaskStatusLabel.textContent = status === "succeeded" ? "任务已完成"
    : status === "awaiting_approval" ? "需要审批"
      : answerStatuses.has(status) ? "等待你的答复"
        : status === "failed" ? "任务需要处理"
          : status === "running" ? "任务运行中" : "任务排队中";
  fileTaskStatusMessage.textContent = status === "awaiting_approval"
    ? task.approval_reason || "在配置的服务接收这些文件前，请先完成审批。"
    : answerStatuses.has(status)
      ? "任务已暂停，请回答下方问题后继续。"
      : status === "failed"
        ? task.error?.message || textForPreview(task.error) || "任务运行失败。"
        : status === "succeeded"
          ? "已完成的文件可在本次运行成果中查看。"
          : "正在一并处理已添加的文件。";

  fileTaskStatusActions.replaceChildren();
  if (status === "awaiting_approval") {
    const approve = document.createElement("button");
    approve.type = "button";
    approve.className = "text-button primary";
    approve.textContent = state.retrying.has(task.id) ? "正在批准…" : "批准并处理";
    approve.disabled = state.retrying.has(task.id);
    approve.addEventListener("click", () => decideApproval(task, "approve"));
    const reject = document.createElement("button");
    reject.type = "button";
    reject.className = "text-button";
    reject.textContent = "拒绝";
    reject.disabled = state.retrying.has(task.id);
    reject.addEventListener("click", () => decideApproval(task, "reject"));
    fileTaskStatusActions.append(approve, reject);
  } else if (status === "failed" && task.retryable !== false) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "text-button primary";
    retry.textContent = state.retrying.has(task.id) ? "正在重试…" : "重试任务";
    retry.disabled = state.retrying.has(task.id);
    retry.addEventListener("click", () => retryDocument(task));
    fileTaskStatusActions.append(retry);
  }
  fileTaskStatusActions.hidden = fileTaskStatusActions.childElementCount === 0;

  const clarifications = Array.isArray(task.clarifications) ? task.clarifications : [];
  fileTaskClarifications.replaceChildren();
  fileTaskClarifications.hidden = clarifications.length === 0;
  for (const question of clarifications) {
    const context = {
      ...question,
      run_id: question.run_id ?? state.run.run_id,
      document_id: question.document_id ?? task.id,
      document_path: question.document_path ?? task.path,
    };
    fileTaskClarifications.append(window.OmniClarifications.createCard(context, {
      showTaskLink: false,
      onAnswered: (result) => {
        if (result.run) state.run = normalizeRun(result.run);
        renderRun();
        schedulePoll(350);
      },
    }));
  }
}

async function loadArtifactPreview(artifact) {
  const artifactId = String(artifact.artifact_id ?? artifact.id);
  state.artifactPreviewLoading.add(artifactId);
  try {
    const response = await fetch(artifact.preview_url, { headers: { Accept: "text/plain, application/json" } });
    if (!response.ok) throw new Error(`预览加载失败（${response.status}）`);
    const contentType = response.headers.get("content-type") || "";
    const content = contentType.includes("application/json")
      ? textForPreview(await response.json())
      : await response.text();
    state.artifactPreviewCache.set(artifactId, content);
  } catch (error) {
    state.artifactPreviewCache.set(artifactId, `预览不可用，请下载文件查看。\n\n${error.message}`);
  } finally {
    state.artifactPreviewLoading.delete(artifactId);
    renderArtifacts();
  }
}

function renderSourceList() {
  const list = document.createDocumentFragment();
  for (const item of state.run.documents) {
    const status = item.status;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "source-item";
    button.setAttribute("role", "option");
    button.setAttribute("aria-selected", String(item.id === state.selectedDocumentId));
    button.setAttribute("aria-label", `${item.path}，${localizedStatus(status)}`);
    button.addEventListener("click", () => {
      state.selectedDocumentId = item.id;
      renderSourceList();
      renderDocumentDetail();
    });

    const extension = item.path.split(".").pop().toLowerCase();
    const fileType = document.createElement("span");
    fileType.className = "file-type";
    fileType.setAttribute("aria-hidden", "true");
    fileType.textContent = extension === "txt" || extension === "text" ? "TXT" : "MD";

    const copy = document.createElement("span");
    copy.className = "source-copy";
    const name = document.createElement("span");
    name.className = "source-name";
    name.textContent = item.path;
    name.title = item.path;
    const statusLine = document.createElement("span");
    statusLine.className = "source-status";
    const statusDot = document.createElement("span");
    statusDot.className = `mini-status ${status}`;
    statusDot.setAttribute("aria-hidden", "true");
    const statusLabel = document.createElement("span");
    statusLabel.textContent = status === "succeeded"
      ? "结果已就绪"
      : status === "awaiting_approval" ? "等待审批"
        : answerStatuses.has(status) ? "等待答复" : localizedStatus(status);
    statusLine.append(statusDot, statusLabel);
    copy.append(name, statusLine);

    const arrow = document.createElement("span");
    arrow.className = "item-arrow";
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "›";
    button.append(fileType, copy, arrow);
    list.append(button);
  }
  sourceList.replaceChildren(list);
}

function textForPreview(value) {
  if (value == null) return "";
  if (typeof value === "string") return value;
  for (const key of ["text", "content", "markdown", "output", "result"]) {
    if (typeof value[key] === "string") return value[key];
  }
  return JSON.stringify(value, null, 2);
}

function makePreview(title, text, className = "") {
  const section = document.createElement("section");
  section.className = `preview-section ${className}`.trim();
  const label = document.createElement("p");
  label.className = "preview-label";
  label.textContent = title;
  const content = document.createElement("pre");
  content.className = "preview-content";
  content.textContent = text;
  section.append(label, content);
  return section;
}

function renderDocumentDetail() {
  const item = state.run.documents.find((document) => document.id === state.selectedDocumentId);
  if (!item) {
    documentDetail.innerHTML = '<div class="empty-detail"><span class="empty-icon" aria-hidden="true">▤</span><h2>选择文档</h2><p>从列表中选择源文件以查看单独的运行结果。</p></div>';
    return;
  }

  const status = item.status;
  const header = document.createElement("div");
  header.className = "detail-header";
  const heading = document.createElement("div");
  const title = document.createElement("h2");
  title.textContent = item.path.split("/").pop();
  title.title = item.path;
  const path = document.createElement("p");
  path.className = "detail-path";
  path.textContent = item.path;
  heading.append(title, path);
  const actualModel = actualModelLabel(item.actual_model);
  const fallback = fallbackHint(item.fallback_reason);
  if (actualModel || fallback) {
    const modelInfo = document.createElement("p");
    modelInfo.className = `detail-model-info${fallback ? " fallback" : ""}`;
    modelInfo.textContent = [
      actualModel ? `本次实际模型：${actualModel}` : "",
      fallback,
    ].filter(Boolean).join(" · ");
    heading.append(modelInfo);
  }
  const badge = document.createElement("span");
  badge.className = `detail-state ${status}`;
  badge.textContent = status === "succeeded" ? "结果已就绪"
    : status === "awaiting_approval" ? "等待审批"
      : answerStatuses.has(status) ? "等待答复"
        : status === "failed" ? "运行失败" : status;
  header.append(heading, badge);

  const actions = document.createElement("div");
  actions.className = "detail-actions";
  if (status === "succeeded") {
    const download = document.createElement("a");
    download.className = "download-link";
    download.href = resultUrl(item);
    download.setAttribute("download", "");
    download.innerHTML = '<span aria-hidden="true">↓</span> 下载结果';
    const reusable = document.createElement("button");
    reusable.type = "button";
    reusable.className = "text-button primary";
    reusable.textContent = "保存为工作流";
    reusable.addEventListener("click", () => openRecipeCreate(item));
    actions.append(download, reusable);
  }
  if (status === "awaiting_approval") {
    const approve = document.createElement("button");
    approve.type = "button";
    approve.className = "text-button primary";
    approve.textContent = state.retrying.has(item.id) ? "正在批准…" : "批准并处理";
    approve.disabled = state.retrying.has(item.id);
    approve.addEventListener("click", () => decideApproval(item, "approve"));
    const reject = document.createElement("button");
    reject.type = "button";
    reject.className = "text-button";
    reject.textContent = "拒绝";
    reject.disabled = state.retrying.has(item.id);
    reject.addEventListener("click", () => decideApproval(item, "reject"));
    actions.append(approve, reject);
  }
  if (status === "failed" && item.retryable !== false) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "text-button primary";
    retry.textContent = state.retrying.has(item.id) ? "正在重试…" : "重试文档";
    retry.disabled = state.retrying.has(item.id);
    retry.title = "仅重试此源文件，已完成的文档会保留。";
    retry.addEventListener("click", () => retryDocument(item));
    actions.append(retry);
  }

  const content = document.createElement("div");
  content.className = "result-preview";
  if (status === "succeeded") {
    const embedded = textForPreview(item.result ?? item.output ?? item.content);
    const cached = state.previewCache.get(item.id);
    content.append(makePreview("运行结果", cached ?? embedded ?? ""));
    if (cached === undefined && !embedded && !state.previewLoading.has(item.id)) {
      const placeholder = content.querySelector(".preview-content");
      placeholder.classList.add("preview-placeholder");
      placeholder.textContent = "正在加载结果预览…";
      void loadPreview(item);
    } else if (cached === undefined && !embedded && state.previewLoading.has(item.id)) {
      const placeholder = content.querySelector(".preview-content");
      placeholder.classList.add("preview-placeholder");
      placeholder.textContent = "正在加载结果预览…";
    }
  } else if (status === "failed") {
    const error = textForPreview(item.error);
    if (error) {
      const message = document.createElement("p");
      message.className = "error-copy";
      message.textContent = error;
      content.append(message);
    }
    if (item.retryable !== false) {
      const explanation = document.createElement("p");
      explanation.className = "field-hint";
      explanation.textContent = "重试时只会重新处理此文档，其他已完成结果会保留。";
      content.append(explanation);
    }
  } else if (status === "awaiting_approval") {
    const message = document.createElement("p");
    message.className = "preview-placeholder";
    message.textContent = item.approval_reason || "根据策略，在将源文件发送给配置的服务前需要完成审批。";
    content.append(message);
  } else if (answerStatuses.has(status)) {
    const message = document.createElement("p");
    message.className = "preview-placeholder";
    message.textContent = "任务已暂停，请回答下方问题后继续。已有工作已保存。";
    content.append(message);
  } else {
    const message = document.createElement("p");
    message.className = "preview-placeholder";
    message.textContent = status === "running" ? "正在处理此文档。" : "等待开始处理此文档。";
    content.append(message);
  }

  const clarificationItems = Array.isArray(item.clarifications) ? item.clarifications : [];
  for (const question of clarificationItems) {
    const context = {
      ...question,
      run_id: question.run_id ?? state.run.run_id,
      document_id: question.document_id ?? item.id,
      document_path: question.document_path ?? item.path,
    };
    content.append(window.OmniClarifications.createCard(context, {
      showTaskLink: false,
      onAnswered: (result) => {
        if (result.run) state.run = normalizeRun(result.run);
        renderRun();
        schedulePoll(350);
      },
    }));
  }

  const original = state.files.find((file) => file.path === item.path);
  if (original) {
    const details = document.createElement("details");
    details.className = "source-preview-block";
    const summary = document.createElement("summary");
    summary.textContent = "查看源文档";
    const source = document.createElement("pre");
    source.className = "preview-content";
    source.textContent = original.content;
    details.append(summary, source);
    content.append(details);
  }

  documentDetail.replaceChildren(header, actions, content);
}

async function loadPreview(item) {
  state.previewLoading.add(item.id);
  try {
    const response = await fetch(resultUrl(item), { headers: { Accept: "text/plain, application/json" } });
    if (!response.ok) throw new Error(`预览加载失败（${response.status}）`);
    const contentType = response.headers.get("content-type") || "";
    const content = contentType.includes("application/json")
      ? textForPreview(await response.json())
      : await response.text();
    state.previewCache.set(item.id, content);
  } catch (error) {
    state.previewCache.set(item.id, `预览不可用，请下载结果查看。\n\n${error.message}`);
  } finally {
    state.previewLoading.delete(item.id);
    if (state.selectedDocumentId === item.id) renderDocumentDetail();
  }
}

function isRunActive() {
  if (!state.run) return false;
  const status = String(state.run.status || "").toLowerCase();
  if (successStatuses.has(status) || failedStatuses.has(status)) return false;
  return state.run.documents.some((document) =>
    activeStatuses.has(document.status) || approvalStatuses.has(document.status) || answerStatuses.has(document.status))
    || ["queued", "running", "paused", "cancelling", "awaiting_approval", "awaiting_answer"].includes(status);
}

function schedulePoll(delay = 1200) {
  clearTimeout(state.pollTimer);
  if (!state.run?.run_id || !isRunActive()) return;
  state.pollTimer = setTimeout(refreshRun, delay);
}

async function controlRun(action) {
  if (!state.run?.run_id || state.controlAction) return;
  const runId = state.run.run_id;
  state.controlAction = action;
  renderRunControls(
    true,
    String(state.run.status || "").toLowerCase() === "paused",
    false,
  );
  try {
    const payload = await apiRequest(`/api/runs/${encodeURIComponent(runId)}/control`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    if (state.run?.run_id === runId) {
      const updated = normalizeRun(payload);
      if (updated.run_id) state.run = updated;
      else if (payload.status) state.run = { ...state.run, ...payload };
    }
    const currentStatus = String(state.run?.status || "").toLowerCase();
    runControlMessage.textContent = action === "pause"
      ? "运行已暂停，当前进度已保留。"
      : action === "resume"
        ? "运行已继续。"
        : currentStatus === "cancelling"
          ? "已提交取消请求，等待当前步骤停止。"
          : "运行已取消，已生成的产物仍可查看。";
    runControlMessage.hidden = false;
  } catch (error) {
    runControlMessage.textContent = `操作失败：${error.message}`;
    runControlMessage.hidden = false;
  } finally {
    state.controlAction = null;
    if (state.run?.run_id === runId) renderRun();
    schedulePoll(350);
  }
}

async function refreshRun() {
  if (!state.run?.run_id) return;
  try {
    const payload = await apiRequest(`/api/runs/${encodeURIComponent(state.run.run_id)}`);
    const updated = normalizeRun(payload);
    if (updated.run_id) state.run = updated;
    renderRun();
    schedulePoll();
  } catch (error) {
    runSummary.textContent = `无法刷新运行状态，将稍后重试。${error.message}`;
    schedulePoll(2500);
  }
}

async function retryDocument(item) {
  if (state.retrying.has(item.id)) return;
  state.retrying.add(item.id);
  renderDocumentDetail();
  if (isFileRun()) renderFileTaskStatus();
  try {
    const payload = await apiRequest(
      `/api/runs/${encodeURIComponent(state.run.run_id)}/documents/${safeDocumentId(item)}/retry`,
      { method: "POST" },
    );
    const updated = normalizeRun(payload);
    if (updated.documents.length) state.run = updated;
    state.retrying.delete(item.id);
    state.selectedDocumentId = item.id;
    state.previewCache.delete(item.id);
    renderRun();
    schedulePoll(350);
  } catch (error) {
    state.retrying.delete(item.id);
    renderDocumentDetail();
    if (isFileRun()) renderFileTaskStatus();
    setMessage(`重试 ${item.path} 失败：${error.message}`);
  }
}

async function decideApproval(item, decision) {
  if (state.retrying.has(item.id)) return;
  state.retrying.add(item.id);
  renderDocumentDetail();
  if (isFileRun()) renderFileTaskStatus();
  try {
    const payload = await apiRequest(
      `/api/runs/${encodeURIComponent(state.run.run_id)}/documents/${safeDocumentId(item)}/approval`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      },
    );
    const updated = normalizeRun(payload);
    if (updated.documents.length) state.run = updated;
    state.retrying.delete(item.id);
    renderRun();
    schedulePoll(350);
  } catch (error) {
    state.retrying.delete(item.id);
    renderDocumentDetail();
    if (isFileRun()) renderFileTaskStatus();
    setMessage(`无法记录 ${item.path} 的审批结果：${error.message}`);
  }
}

async function startRun() {
  if (runButton.disabled) return;
  state.submitting = true;
  updateSubmitButton();
  setMessage("");
  resetRunReportPreview();
  runSection.hidden = false;
  runSummary.textContent = state.attachments.length
    ? "正在准备输入文件…"
    : "正在读取文档并启动运行…";
  try {
    const payload = state.attachments.length
      ? await startAttachmentRun()
      : await apiRequest("/api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instruction: instructionInput.value.trim(),
          documents: state.files.map(({ path, content }) => ({ path, content })),
        }),
      });
    state.selectedArtifactIds.clear();
    setDeliveryMessage("");
    state.run = normalizeRun(payload);
    if (!state.run.run_id) throw new Error("服务端未返回运行编号。");
    if (!state.run.documents.length && !isFileRun(state.run)) {
      throw new Error("服务端未返回文档状态。");
    }
    state.selectedDocumentId = state.run.documents[0]?.id || null;
    state.previewCache.clear();
    state.artifactPreviewCache.clear();
    renderRun();
    history.replaceState(null, "", `?run_id=${encodeURIComponent(state.run.run_id)}`);
    schedulePoll(350);
  } catch (error) {
    runSection.hidden = true;
    setMessage(`无法启动任务。${error.message}`);
  } finally {
    state.submitting = false;
    uploadProgress.hidden = true;
    updateSubmitButton();
  }
}

async function startAttachmentRun() {
  uploadProgress.hidden = false;
  const attachments = [];
  for (let index = 0; index < state.attachments.length; index += 1) {
    const selected = state.attachments[index];
    setUploadProgress(
      index / state.attachments.length * 20,
      `正在准备 ${selected.path}…`,
    );
    const contentBase64 = await readFileAsBase64(selected.file, (fraction) => {
      setUploadProgress(
        (index + fraction) / state.attachments.length * 20,
        `正在准备 ${selected.path}…`,
      );
    });
    attachments.push({
      path: selected.path,
      content_base64: contentBase64,
      media_type: selected.file.type || "application/octet-stream",
    });
  }
  setUploadProgress(20, "正在上传附件…");
  return postRunWithProgress({
    instruction: instructionInput.value.trim(),
    attachments,
    execution: attachmentExecution.value,
  });
}

function readFileAsBase64(file, onProgress) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("progress", (event) => {
      if (event.lengthComputable && event.total) onProgress(event.loaded / event.total);
    });
    reader.addEventListener("load", () => {
      const dataUrl = String(reader.result || "");
      const separator = dataUrl.indexOf(",");
      if (separator < 0) reject(new Error(`无法编码文件 ${file.name}。`));
      else resolve(dataUrl.slice(separator + 1));
    });
    reader.addEventListener("error", () => {
      reject(reader.error || new Error(`无法读取文件 ${file.name}。`));
    });
    reader.readAsDataURL(file);
  });
}

function postRunWithProgress(payload) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/runs");
    request.setRequestHeader("Accept", "application/json");
    request.setRequestHeader("Content-Type", "application/json");
    request.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable || !event.total) return;
      setUploadProgress(20 + event.loaded / event.total * 80, "正在上传附件…");
    });
    request.addEventListener("load", () => {
      let response = {};
      try {
        response = JSON.parse(request.responseText || "{}");
      } catch {
        reject(new Error(`服务端返回了无效响应（${request.status}）。`));
        return;
      }
      if (request.status < 200 || request.status >= 300) {
        reject(new Error(response.error || `请求失败（${request.status}）`));
        return;
      }
      setUploadProgress(100, "附件已上传，任务已启动。");
      resolve(response);
    });
    request.addEventListener("error", () => reject(new Error("附件上传连接失败。")));
    request.send(JSON.stringify(payload));
  });
}

function showRecipeMessage(message, kind = "error") {
  recipeMessage.textContent = message;
  recipeMessage.classList.toggle("success", kind === "success");
  recipeMessage.hidden = !message;
}

function showRecipeCreateMessage(message) {
  recipeCreateMessage.textContent = message;
  recipeCreateMessage.hidden = !message;
}

function showRecipeApprovalMessage(message) {
  recipeApprovalMessage.textContent = message;
  recipeApprovalMessage.hidden = !message;
}

function clearPendingRecipeApproval() {
  if (!state.pendingRecipeApproval) return;
  state.pendingRecipeApproval = null;
  recipeRun.textContent = "启动任务";
  showRecipeApprovalMessage("修改内容已更新，先前的审批请求已清除。请重新启动任务以审批新的输入。");
}

async function loadRecipes(selectedId = null) {
  try {
    const payload = await apiRequest("/api/task-recipes");
    state.recipes = Array.isArray(payload.recipes) ? payload.recipes : [];
    renderRecipeLibrary();
    if (selectedId) await selectRecipe(selectedId);
  } catch (error) {
    showRecipeMessage(`无法加载任务模板库。${error.message}`);
  }
}

function renderRecipeLibrary() {
  const items = document.createDocumentFragment();
  recipeEmpty.hidden = state.recipes.length > 0;
  for (const recipe of state.recipes) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "recipe-choice-button";
    button.setAttribute("aria-current", String(recipe.id === state.recipe?.id));
    const name = document.createElement("strong");
    name.textContent = recipe.name;
    const detail = document.createElement("span");
    const count = Number(recipe.run_count || 0);
    detail.textContent = `${count} 次运行`;
    button.append(name, detail);
    button.addEventListener("click", () => selectRecipe(recipe.id));
    items.append(button);
  }
  recipeLibrary.replaceChildren(items);
}

async function selectRecipe(recipeId) {
  state.pendingRecipeApproval = null;
  state.latestRecipeRun = null;
  recipeRun.textContent = "启动任务";
  recipeRun.disabled = true;
  showRecipeApprovalMessage("");
  renderRecipeResult(null);
  recipeEditor.hidden = true;
  try {
    const payload = await apiRequest(`/api/task-recipes/${encodeURIComponent(recipeId)}`);
    state.recipe = payload.recipe || payload;
    state.recipeHistory = Array.isArray(payload.history) ? payload.history : [];
    const formPath = `/workflow-forms/${encodeURIComponent(state.recipe.id)}`;
    recipeFormConfigure.href = `${formPath}/configure`;
    recipeFormOpen.href = formPath;
    recipeFormConfigure.hidden = false;
    recipeFormOpen.hidden = false;
    state.recipeValues = Object.fromEntries(state.recipe.fields.map((field) => [
      field.name,
      field.kind === "attachment" ? "" : field.default || "",
    ]));
    state.recipeFileNames = {};
    recipeName.value = state.recipe.name;
    recipeTemplate.value = state.recipe.instruction_template;
    recipeSource.textContent = state.recipe.description || "";
    recipeEditor.hidden = false;
    renderRecipeFields();
    renderRecipeHistory();
    await loadRecipeSchedules();
    renderRecipeLibrary();
    showRecipeMessage("");
    showRecipeScheduleMessage("");
    updateRecipePreview();
  } catch (error) {
    showRecipeMessage(`无法打开此模板。${error.message}`);
  }
}

function localDateTimeValue(date) {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

function formatRecipeScheduleDate(value, timezone) {
  if (!value) return "未安排";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    return new Intl.DateTimeFormat("zh-CN", {
      year: "numeric", month: "2-digit", day: "2-digit", weekday: "short",
      hour: "2-digit", minute: "2-digit", timeZone: timezone || "UTC",
    }).format(date);
  } catch {
    return value;
  }
}

function showRecipeScheduleMessage(message, kind = "error") {
  recipeScheduleMessage.replaceChildren();
  recipeScheduleMessage.classList.toggle("success", kind === "success");
  recipeScheduleMessage.textContent = message;
  recipeScheduleMessage.hidden = !message;
}

function renderRecipeSchedules() {
  const schedules = state.recipeSchedules.filter((schedule) => schedule.workflow_id === state.recipe?.id);
  const fragment = document.createDocumentFragment();
  recipeScheduleEmpty.hidden = schedules.length > 0;
  for (const schedule of schedules) {
    const card = document.createElement("article");
    card.className = "recipe-schedule-card";
    const heading = document.createElement("div");
    heading.className = "recipe-schedule-heading";
    const name = document.createElement("strong");
    const frequency = ({ once: "仅一次", daily: "每天", weekly: "每周" })[schedule.frequency] || schedule.frequency;
    name.textContent = `${frequency} · ${schedule.timezone || "UTC"}`;
    const status = document.createElement("span");
    status.className = "recipe-schedule-state";
    status.textContent = schedule.enabled ? "运行中" : "已暂停";
    heading.append(name, status);
    card.append(heading);

    const nextRun = document.createElement("p");
    nextRun.className = "recipe-schedule-detail";
    nextRun.textContent = `下次运行：${formatRecipeScheduleDate(schedule.next_run_at, schedule.timezone)}`;
    card.append(nextRun);
    if (schedule.last_run_at) {
      const lastRun = document.createElement("p");
      lastRun.className = "recipe-schedule-detail";
      lastRun.textContent = `上次运行：${formatRecipeScheduleDate(schedule.last_run_at, schedule.timezone)} · ${localizedStatus(schedule.last_run_status || "状态未知")}`;
      card.append(lastRun);
    }

    const actions = document.createElement("div");
    actions.className = "recipe-schedule-actions";
    if (schedule.enabled || schedule.next_run_at) {
      const toggle = document.createElement("button");
      toggle.className = "text-button";
      toggle.type = "button";
      toggle.textContent = schedule.enabled ? "暂停" : "恢复";
      toggle.addEventListener("click", () => void toggleRecipeSchedule(schedule));
      actions.append(toggle);
    }
    const runNow = document.createElement("button");
    runNow.className = "text-button";
    runNow.type = "button";
    runNow.textContent = "立即运行";
    runNow.addEventListener("click", () => void runRecipeScheduleNow(schedule));
    actions.append(runNow);
    card.append(actions);

    const history = Array.isArray(schedule.history) ? schedule.history : [];
    if (history.length) {
      const historyBlock = document.createElement("div");
      historyBlock.className = "recipe-schedule-history";
      for (const run of [...history].reverse()) {
        const row = document.createElement("p");
        row.className = "recipe-schedule-run";
        const time = run.started_at || run.executed_at || run.run_at || run.created_at || run.planned_at;
        const trigger = run.trigger === "manual" ? "立即运行" : run.trigger === "scheduled" ? "定时触发" : "运行记录";
        row.append(document.createTextNode(`${time ? formatRecipeScheduleDate(time, schedule.timezone) : "运行记录"} · ${trigger} · ${localizedStatus(run.status || "状态未知")}`));
        if (run.run_id) {
          const link = document.createElement("a");
          link.href = `/folder-tasks?run_id=${encodeURIComponent(run.run_id)}`;
          link.textContent = "查看结果";
          row.append(link);
        }
        historyBlock.append(row);
      }
      card.append(historyBlock);
    }
    fragment.append(card);
  }
  recipeScheduleList.replaceChildren(fragment);
}

async function loadRecipeSchedules() {
  if (!state.recipe) return;
  try {
    const payload = await apiRequest("/api/workflow-schedules");
    state.recipeSchedules = Array.isArray(payload.schedules) ? payload.schedules : [];
    renderRecipeSchedules();
  } catch (error) {
    showRecipeScheduleMessage(`无法加载定时计划。${error.message}`);
  }
}

async function createRecipeSchedule() {
  if (!state.recipe || state.recipeScheduleBusy) return;
  if (!recipeScheduleStart.value || !recipeScheduleTimezone.value.trim()) {
    showRecipeScheduleMessage("请填写首次运行时间和时区。");
    return;
  }
  state.recipeScheduleBusy = true;
  recipeScheduleCreate.disabled = true;
  showRecipeScheduleMessage("");
  try {
    const definition = currentRecipeDefinition();
    const saved = await apiRequest(`/api/task-recipes/${encodeURIComponent(state.recipe.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(definition),
    });
    state.recipe = saved.recipe || saved;
    await apiRequest("/api/workflow-schedules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        workflow_id: state.recipe.id,
        values: currentRecipeValues(),
        frequency: recipeScheduleFrequency.value,
        timezone: recipeScheduleTimezone.value.trim(),
        start_at: recipeScheduleStart.value,
        provider: null,
      }),
    });
    await loadRecipeSchedules();
    showRecipeScheduleMessage("定时计划已创建。", "success");
  } catch (error) {
    showRecipeScheduleMessage(`无法创建定时计划。${error.message}`);
  } finally {
    state.recipeScheduleBusy = false;
    recipeScheduleCreate.disabled = false;
  }
}

async function toggleRecipeSchedule(schedule) {
  if (state.recipeScheduleBusy) return;
  const action = schedule.enabled ? "pause" : "resume";
  state.recipeScheduleBusy = true;
  showRecipeScheduleMessage("");
  try {
    await apiRequest(`/api/workflow-schedules/${encodeURIComponent(schedule.id)}/${action}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    await loadRecipeSchedules();
    showRecipeScheduleMessage(schedule.enabled ? "定时计划已暂停。" : "定时计划已恢复。", "success");
  } catch (error) {
    showRecipeScheduleMessage(`无法${schedule.enabled ? "暂停" : "恢复"}定时计划。${error.message}`);
  } finally {
    state.recipeScheduleBusy = false;
  }
}

async function runRecipeScheduleNow(schedule) {
  if (state.recipeScheduleBusy) return;
  state.recipeScheduleBusy = true;
  showRecipeScheduleMessage("");
  try {
    const result = await apiRequest(`/api/workflow-schedules/${encodeURIComponent(schedule.id)}/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    await loadRecipeSchedules();
    showRecipeScheduleMessage(result.run_id ? `已立即运行，运行编号 ${result.run_id}。` : "已立即运行工作流。", "success");
    if (result.run_id) {
      const link = document.createElement("a");
      link.href = `/folder-tasks?run_id=${encodeURIComponent(result.run_id)}`;
      link.textContent = "查看运行结果";
      link.className = "recipe-schedule-message-link";
      recipeScheduleMessage.append(document.createTextNode(" "), link);
    }
  } catch (error) {
    showRecipeScheduleMessage(`无法立即运行工作流。${error.message}`);
  } finally {
    state.recipeScheduleBusy = false;
  }
}

function openRecipeCreate(item) {
  state.recipeSourceDocument = item;
  state.recipeSourceInstruction = "";
  state.recipeVariableFields = [];
  const requestId = ++state.recipeSourceRequest;
  recipeCreateForm.reset();
  recipeCreateName.value = "新建工作流";
  recipeCreateInstruction.value = "正在加载本次运行指令…";
  recipeCreateInstruction.disabled = true;
  recipeAddVariable.disabled = true;
  recipeCreateFields.replaceChildren();
  recipeUseAttachment.checked = true;
  recipeAttachmentLabel.value = "源文件";
  recipeSourceLabel.textContent = `${item.path} 的内容不会复制到工作流。`;
  recipeAttachmentLabelWrap.hidden = true;
  recipeAttachmentLabel.hidden = true;
  showRecipeCreateMessage("");
  recipeCreateSave.disabled = true;
  recipeCreateDialog.showModal();
  void loadRecipeCreateSource(item, requestId);
}

async function loadRecipeCreateSource(item, requestId) {
  try {
    const payload = await apiRequest(
      `/api/runs/${encodeURIComponent(state.run.run_id)}/documents/${encodeURIComponent(item.id)}/reusable-source`,
    );
    if (requestId !== state.recipeSourceRequest) return;
    state.recipeSourceInstruction = typeof payload.instruction === "string" ? payload.instruction : "";
    recipeCreateInstruction.value = state.recipeSourceInstruction;
    recipeCreateInstruction.disabled = false;
    recipeSourceLabel.textContent = `${payload.path || item.path} 的内容不会复制到工作流。`;
    updateRecipeCreateControls();
  } catch (error) {
    if (requestId !== state.recipeSourceRequest) return;
    recipeCreateInstruction.value = "";
    showRecipeCreateMessage(`无法读取本次运行指令。${error.message}`);
  }
}

function updateRecipeCreateControls() {
  const useAttachment = recipeUseAttachment.checked;
  recipeAttachmentLabelWrap.hidden = !useAttachment;
  recipeAttachmentLabel.hidden = !useAttachment;
  recipeAddVariable.disabled = recipeCreateInstruction.disabled
    || recipeCreateInstruction.selectionStart === recipeCreateInstruction.selectionEnd;
  recipeCreateSave.disabled = !state.recipeSourceInstruction || !recipeCreateName.value.trim();
}

function addRecipeVariable() {
  const start = recipeCreateInstruction.selectionStart;
  const end = recipeCreateInstruction.selectionEnd;
  const source = recipeCreateInstruction.value.slice(start, end);
  if (!source.trim()) {
    showRecipeCreateMessage("请先选中指令中要替换的内容。");
    return;
  }
  if (state.recipeVariableFields.some((field) => start < field.end && end > field.start)) {
    showRecipeCreateMessage("此选区与已有可变输入重叠。");
    return;
  }
  let index = 1;
  while (state.recipeVariableFields.some((field) => field.name === `variable_${index}`)) index += 1;
  state.recipeVariableFields.push({
    name: `variable_${index}`,
    label: `输入 ${index}`,
    source,
    start,
    end,
    default: source,
    required: true,
    kind: "text",
  });
  renderRecipeCreateFields();
  showRecipeCreateMessage("");
}

function renderRecipeCreateFields() {
  const fragment = document.createDocumentFragment();
  state.recipeVariableFields.forEach((field, index) => {
    const group = document.createElement("fieldset");
    group.className = "recipe-create-field";
    group.dataset.variableIndex = String(index);
    const legend = document.createElement("legend");
    legend.textContent = `可变输入 ${index + 1}`;
    const source = document.createElement("code");
    source.className = "recipe-create-field-source";
    source.textContent = field.source;
    const labelWrap = document.createElement("label");
    labelWrap.className = "field-label";
    labelWrap.htmlFor = `recipe-variable-label-${index}`;
    labelWrap.textContent = "字段名称";
    const label = document.createElement("input");
    label.id = `recipe-variable-label-${index}`;
    label.className = "recipe-text-input";
    label.maxLength = 120;
    label.value = field.label;
    label.addEventListener("input", () => { field.label = label.value; });
    const defaultWrap = document.createElement("label");
    defaultWrap.className = "field-label";
    defaultWrap.htmlFor = `recipe-variable-default-${index}`;
    defaultWrap.textContent = "默认值";
    const defaultValue = document.createElement("textarea");
    defaultValue.id = `recipe-variable-default-${index}`;
    defaultValue.rows = 2;
    defaultValue.value = field.default;
    defaultValue.addEventListener("input", () => { field.default = defaultValue.value; });
    const requiredWrap = document.createElement("label");
    requiredWrap.className = "recipe-required-toggle";
    const required = document.createElement("input");
    required.id = `recipe-variable-required-${index}`;
    required.type = "checkbox";
    required.checked = field.required;
    required.addEventListener("change", () => { field.required = required.checked; });
    requiredWrap.append(required, document.createTextNode("必填"));
    const remove = document.createElement("button");
    remove.className = "recipe-remove-field";
    remove.type = "button";
    remove.textContent = "移除此输入";
    remove.addEventListener("click", () => {
      state.recipeVariableFields.splice(index, 1);
      renderRecipeCreateFields();
    });
    group.append(legend, source, labelWrap, label, defaultWrap, defaultValue, requiredWrap, remove);
    fragment.append(group);
  });
  recipeCreateFields.replaceChildren(fragment);
}

async function saveRecipeFromRun() {
  if (!state.recipeSourceDocument || !state.recipeSourceInstruction || !recipeCreateName.value.trim()) return;
  recipeCreateSave.disabled = true;
  showRecipeCreateMessage("");
  try {
    const attachmentFields = recipeUseAttachment.checked
      ? [{
        name: recipeFieldName(recipeAttachmentLabel.value || "源文本文件"),
        label: recipeAttachmentLabel.value.trim() || "源文本文件",
        required: true,
        kind: "attachment",
      }]
      : [];
    const payload = await apiRequest("/api/task-recipes/from-run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: state.run.run_id,
        document_id: state.recipeSourceDocument.id,
        name: recipeCreateName.value.trim(),
        description: recipeCreateDescription.value.trim(),
        use_instructions: true,
        variable_fields: state.recipeVariableFields.map((field) => ({
          ...field,
          label: field.label.trim() || field.name,
        })),
        attachment_fields: attachmentFields,
      }),
    });
    const recipe = payload.recipe || payload;
    recipeCreateDialog.close();
    await loadRecipes(recipe.id);
    showRecipeMessage("工作流已保存并打开编辑器。修改输入后即可再次运行。", "success");
    recipeEditor.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showRecipeCreateMessage(`无法保存此工作流。${error.message}`);
    recipeCreateSave.disabled = false;
  }
}

function recipeFieldName(label) {
  const name = label.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  return /^[a-z]/.test(name) ? name.slice(0, 64) : `file_${(name || "input").slice(0, 59)}`;
}

function renderRecipeFields() {
  const fragment = document.createDocumentFragment();
  if (!state.recipe.fields.length) {
    const empty = document.createElement("p");
    empty.className = "recipe-empty-fields";
    empty.textContent = "此模板还没有填写字段。添加字段以自定义任务指令。";
    fragment.append(empty);
  }
  for (const field of state.recipe.fields) {
    const group = document.createElement("fieldset");
    group.className = "recipe-field";
    const legend = document.createElement("legend");
    legend.textContent = field.label;
    legend.title = field.name;
    const labelControl = recipeFieldControl(field.name, "label", "字段名称", field.label);
    const kindControl = document.createElement("label");
    kindControl.className = "recipe-field-label";
    kindControl.append(document.createTextNode("字段类型"));
    const kind = document.createElement("select");
    kind.dataset.fieldName = field.name;
    kind.dataset.fieldKind = "kind";
    for (const [value, text] of [["text", "文本"], ["attachment", "文本文件"]]) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      kind.append(option);
    }
    kind.value = field.kind || "text";
    kind.addEventListener("change", () => {
      clearPendingRecipeApproval();
      state.recipe.fields.find((candidate) => candidate.name === field.name).kind = kind.value;
      state.recipeValues[field.name] = kind.value === "attachment" ? "" : field.default || "";
      renderRecipeFields();
      updateRecipePreview();
    });
    kindControl.append(kind);
    const requiredControl = document.createElement("label");
    requiredControl.className = "recipe-required-toggle";
    const required = document.createElement("input");
    required.type = "checkbox";
    required.checked = field.required !== false;
    required.dataset.fieldName = field.name;
    required.dataset.fieldKind = "required";
    required.addEventListener("change", () => {
      clearPendingRecipeApproval();
      updateRecipePreview();
    });
    requiredControl.append(required, document.createTextNode("必填"));
    group.append(legend, labelControl, kindControl, requiredControl);

    if (kind.value === "text") {
      const defaultControl = recipeFieldControl(field.name, "default", "默认值", field.default || "");
      const valueControl = recipeFieldControl(field.name, "value", field.label, state.recipeValues[field.name] || "");
      valueControl.classList.add("recipe-field-value");
      group.append(defaultControl, valueControl);
    } else {
      const uploadLabel = document.createElement("label");
      uploadLabel.className = "recipe-field-label recipe-upload-label";
      uploadLabel.textContent = field.label;
      const upload = document.createElement("input");
      upload.type = "file";
      upload.accept = ".md,.markdown,.txt,.text,text/markdown,text/plain";
      upload.dataset.fieldName = field.name;
      upload.dataset.fieldKind = "value";
      upload.addEventListener("change", async () => {
        const file = upload.files?.[0];
        if (!file) return;
        try {
          clearPendingRecipeApproval();
          state.recipeValues[field.name] = await file.text();
          state.recipeFileNames[field.name] = file.name;
          uploadLabel.dataset.filename = file.name;
          updateRecipePreview();
        } catch (error) {
          showRecipeMessage(`无法读取所选文本文件。${error.message}`);
        }
      });
      const selected = document.createElement("small");
      selected.className = "recipe-selected-file";
      selected.textContent = state.recipeFileNames[field.name] || "选择新的本地文本文件。文件名不会发送。";
      uploadLabel.append(upload, selected);
      group.append(uploadLabel);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "recipe-remove-field";
    remove.textContent = "移除此字段";
    remove.addEventListener("click", () => removeRecipeField(field.name));
    group.append(remove);
    fragment.append(group);
  }
  recipeFields.replaceChildren(fragment);
}

function recipeFieldControl(name, kind, labelText, value) {
  const label = document.createElement("label");
  label.className = "recipe-field-label";
  label.append(document.createTextNode(labelText));
  const control = document.createElement("textarea");
  control.rows = kind === "value" ? 3 : 2;
  control.value = value || "";
  control.dataset.fieldName = name;
  control.dataset.fieldKind = kind;
  control.addEventListener("input", () => {
    clearPendingRecipeApproval();
    if (kind === "value") state.recipeValues[name] = control.value;
    if (kind === "default") {
      const field = state.recipe.fields.find((candidate) => candidate.name === name);
      const valueControl = recipeFieldControlByKind(name, "value");
      if (valueControl.value === (field.default || "")) {
        valueControl.value = control.value;
        state.recipeValues[name] = control.value;
      }
    }
    if (kind === "label") {
      const group = control.closest("fieldset");
      const updatedLabel = control.value || name;
      group.querySelector("legend").textContent = updatedLabel;
      const valueLabel = group.querySelector(".recipe-field-value") || group.querySelector(".recipe-upload-label");
      if (valueLabel?.firstChild?.nodeType === Node.TEXT_NODE) {
        valueLabel.firstChild.textContent = updatedLabel;
      }
    }
    updateRecipePreview();
  });
  label.append(control);
  return label;
}

function removeRecipeField(name) {
  clearPendingRecipeApproval();
  state.recipe.fields = state.recipe.fields.filter((field) => field.name !== name);
  delete state.recipeValues[name];
  delete state.recipeFileNames[name];
  const placeholder = new RegExp(`\\{\\{${name}\\}\\}`, "g");
  recipeTemplate.value = recipeTemplate.value.replace(placeholder, "");
  renderRecipeFields();
  updateRecipePreview();
}

function addRecipeField() {
  if (!state.recipe) return;
  clearPendingRecipeApproval();
  let index = state.recipe.fields.length + 1;
  let name = `field_${index}`;
  while (state.recipe.fields.some((field) => field.name === name)) {
    name = `field_${++index}`;
  }
  const label = `字段 ${index}`;
  state.recipe.fields.push({ name, label, default: "", required: true, kind: "text" });
  state.recipeValues[name] = "";
  recipeTemplate.value = `${recipeTemplate.value.trimEnd()}\n\n{{${name}}}`;
  renderRecipeFields();
  updateRecipePreview();
}

function recipeFieldControlByKind(name, kind) {
  return recipeFields.querySelector(`[data-field-name="${CSS.escape(name)}"][data-field-kind="${kind}"]`);
}

function currentRecipeDefinition() {
  const definition = JSON.parse(JSON.stringify(state.recipe));
  definition.name = recipeName.value.trim();
  definition.instruction_template = recipeTemplate.value;
  for (const field of definition.fields) {
    field.label = recipeFieldControlByKind(field.name, "label").value.trim() || field.name;
    field.kind = recipeFieldControlByKind(field.name, "kind").value;
    field.required = recipeFieldControlByKind(field.name, "required").checked;
    if (field.kind === "text") {
      field.default = recipeFieldControlByKind(field.name, "default").value;
    } else {
      field.default = "";
    }
  }
  return definition;
}

function currentRecipeValues() {
  const values = {};
  for (const field of state.recipe.fields) {
    const kind = recipeFieldControlByKind(field.name, "kind").value;
    if (kind === "text") {
      values[field.name] = recipeFieldControlByKind(field.name, "value").value;
    } else {
      values[field.name] = state.recipeValues[field.name] || "";
    }
  }
  return values;
}

function updateRecipePreview() {
  if (!state.recipe) return;
  clearTimeout(state.recipePreviewTimer);
  const definition = currentRecipeDefinition();
  const values = currentRecipeValues();
  const sequence = ++state.recipePreviewSequence;
  recipeRun.disabled = true;
  recipePreview.textContent = "正在更新预览…";
  state.recipePreviewTimer = setTimeout(async () => {
    try {
      const payload = await apiRequest("/api/task-recipes/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ definition, values }),
      });
      if (sequence !== state.recipePreviewSequence) return;
      recipePreview.textContent = payload.request;
      recipeRun.disabled = state.recipeBusy;
      recipeRun.textContent = state.pendingRecipeApproval ? "批准并启动" : "启动任务";
    } catch (error) {
      if (sequence !== state.recipePreviewSequence) return;
      recipePreview.textContent = error.message;
      recipeRun.disabled = true;
    }
  }, 160);
}

async function saveRecipe() {
  if (!state.recipe || state.recipeBusy) return;
  clearPendingRecipeApproval();
  state.recipeBusy = true;
  recipeSave.disabled = true;
  recipeRun.disabled = true;
  try {
    const payload = await apiRequest(`/api/task-recipes/${encodeURIComponent(state.recipe.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(currentRecipeDefinition()),
    });
    state.recipe = payload.recipe || payload;
    state.recipeHistory = Array.isArray(payload.history) ? payload.history : state.recipeHistory;
    showRecipeMessage("模板更改已保存。", "success");
    renderRecipeHistory();
    await loadRecipes();
    updateRecipePreview();
  } catch (error) {
    showRecipeMessage(`无法保存此模板。${error.message}`);
  } finally {
    state.recipeBusy = false;
    recipeSave.disabled = false;
  }
}

async function runRecipe() {
  if (!state.recipe || state.recipeBusy) return;
  const pendingApproval = state.pendingRecipeApproval;
  const approved = pendingApproval?.recipeId === state.recipe.id;
  const values = approved ? pendingApproval.values : currentRecipeValues();
  state.recipeBusy = true;
  recipeSave.disabled = true;
  recipeRun.disabled = true;
  recipeRun.textContent = approved ? "正在批准…" : "正在提交…";
  showRecipeMessage("");
  try {
    const definition = currentRecipeDefinition();
    const saved = await apiRequest(`/api/task-recipes/${encodeURIComponent(state.recipe.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(definition),
    });
    state.recipe = saved.recipe || saved;
    const result = await apiRequest(`/api/task-recipes/${encodeURIComponent(state.recipe.id)}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values, approved }),
    });
    if (result.status === "approval_required") {
      state.pendingRecipeApproval = {
        recipeId: state.recipe.id,
        values: { ...values },
        decision: result.decision,
      };
      const reason = result.decision?.reason || result.decision?.message;
      showRecipeApprovalMessage(
        reason
          ? `需要审批。${reason} 请检查上方指令，然后选择“批准并启动”以提交任务。`
          : "需要审批。请检查上方指令，然后选择“批准并启动”以提交任务。",
      );
      recipeRun.textContent = "批准并启动";
      state.recipeHistory = await refreshRecipeHistory(state.recipe.id);
      renderRecipeHistory();
      return;
    }
    if (result.status !== "completed" || !result.run_id) {
      throw new Error(result.decision?.reason || `任务未完成（${localizedStatus(result.status || "状态未知")}）。`);
    }
    state.pendingRecipeApproval = null;
    showRecipeApprovalMessage("");
    state.latestRecipeRun = result;
    renderRecipeResult(result);
    state.recipeHistory = await refreshRecipeHistory(state.recipe.id);
    renderRecipeHistory();
    showRecipeMessage(`任务 ${result.run_id} 已使用新输入完成。`, "success");
    recipeResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
    await loadRecipes();
  } catch (error) {
    showRecipeMessage(`无法启动此模板任务。${error.message}`);
  } finally {
    state.recipeBusy = false;
    recipeSave.disabled = false;
    recipeRun.textContent = state.pendingRecipeApproval ? "批准并启动" : "启动任务";
    updateRecipePreview();
  }
}

async function refreshRecipeHistory(recipeId) {
  const payload = await apiRequest(`/api/task-recipes/${encodeURIComponent(recipeId)}`);
  state.recipe = payload.recipe || payload;
  return Array.isArray(payload.history) ? payload.history : [];
}

function renderRecipeHistory() {
  const fragment = document.createDocumentFragment();
  const records = [...state.recipeHistory].reverse();
  recipeHistoryEmpty.hidden = records.length > 0;
  for (const record of records) {
    const row = document.createElement("div");
    row.className = "recipe-history-row";
    row.dataset.compareRun = record.run_id;
    const main = document.createElement("div");
    main.className = "recipe-history-row-main";
    const description = document.createElement("span");
    description.textContent = `${record.run_id} · ${localizedStatus(record.status || "completed")}`;
    main.append(description);
    const compareLabel = document.createElement("label");
    compareLabel.className = "recipe-history-compare-choice";
    const compareInput = document.createElement("input");
    compareInput.type = "checkbox";
    compareInput.dataset.compareRun = record.run_id;
    compareInput.setAttribute("aria-label", `选择运行 ${record.run_id} 参与比较`);
    compareLabel.append(compareInput, document.createTextNode("选择比较"));
    main.append(compareLabel);
    const detailLink = document.createElement("a");
    detailLink.href = `/folder-tasks?run_id=${encodeURIComponent(record.run_id)}`;
    detailLink.textContent = "运行详情";
    main.append(detailLink);
    if (record.artifact_url) {
      const link = document.createElement("a");
      link.href = record.artifact_url;
      link.textContent = "下载产物";
      link.setAttribute("download", "");
      main.append(link);
    }
    row.append(main);
    if (typeof record.source_run_id === "string" && record.source_run_id) {
      const source = document.createElement("div");
      source.className = "recipe-history-lineage";
      source.append(document.createTextNode("来源运行："));
      const sourceLink = document.createElement("a");
      sourceLink.href = `/folder-tasks?run_id=${encodeURIComponent(record.source_run_id)}`;
      sourceLink.textContent = `${record.source_run_id} · 查看详情`;
      source.append(sourceLink);
      row.append(source, renderInputDifferences(record.input_differences));
    }
    const replayIds = Array.isArray(record.replay_run_ids)
      ? record.replay_run_ids.filter((id) => typeof id === "string" && id)
      : [];
    if (replayIds.length) {
      const replays = document.createElement("div");
      replays.className = "recipe-history-lineage";
      replays.append(document.createTextNode("关联重运行："));
      for (const runId of replayIds) {
        const link = document.createElement("a");
        link.href = `/folder-tasks?run_id=${encodeURIComponent(runId)}`;
        link.textContent = `${runId} · 查看详情`;
        replays.append(link);
      }
      row.append(replays);
    }
    if (record.inputs && typeof record.inputs === "object" && !Array.isArray(record.inputs)) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "查看本次输入";
      const inputs = document.createElement("pre");
      inputs.className = "recipe-history-output";
      inputs.textContent = JSON.stringify(record.inputs, null, 2);
      details.append(summary, inputs);
      row.append(details);
    }
    if (state.latestRecipeRun?.run_id === record.run_id && state.latestRecipeRun.output != null) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "查看结果";
      const output = document.createElement("pre");
      output.className = "recipe-history-output";
      output.textContent = recipeOutputText(state.latestRecipeRun.output);
      details.append(summary, output);
      row.append(details);
    }
    fragment.append(row);
  }
  recipeHistory.replaceChildren(fragment);
  const selected = recipeHistory.querySelectorAll("[data-compare-run]:checked").length;
  const compareButton = document.querySelector("#recipe-compare-selected");
  if (compareButton) compareButton.disabled = selected !== 2;
}

function recipeOutputText(value) {
  if (typeof value === "string") return value;
  if (value == null) return "没有返回结果。";
  return JSON.stringify(value, null, 2);
}

function renderRecipeResult(result) {
  state.latestRecipeRun = result;
  recipeResult.hidden = !result;
  if (!result) return;
  recipeResultRun.textContent = `运行编号 ${result.run_id} · ${localizedStatus(result.status || "状态未知")}`;
  recipeResultOutput.textContent = recipeOutputText(result.output);
  recipeResultDetail.hidden = !result.run_id;
  if (result.run_id) {
    recipeResultDetail.href = `/folder-tasks?run_id=${encodeURIComponent(result.run_id)}`;
  }
  if (result.artifact_url) {
    recipeResultArtifact.href = result.artifact_url;
    recipeResultArtifact.hidden = false;
  } else {
    recipeResultArtifact.removeAttribute("href");
    recipeResultArtifact.hidden = true;
  }
}

recipeName.addEventListener("input", () => {
  clearPendingRecipeApproval();
  updateRecipePreview();
});
recipeTemplate.addEventListener("input", () => {
  clearPendingRecipeApproval();
  updateRecipePreview();
});
recipeFields.addEventListener("input", updateRecipePreview);
document.querySelector("#recipe-add-field").addEventListener("click", addRecipeField);
recipeSave.addEventListener("click", saveRecipe);
recipeRun.addEventListener("click", runRecipe);
recipeScheduleCreate.addEventListener("click", createRecipeSchedule);
recipeUseAttachment.addEventListener("change", updateRecipeCreateControls);
recipeCreateName.addEventListener("input", updateRecipeCreateControls);
recipeCreateInstruction.addEventListener("select", updateRecipeCreateControls);
recipeCreateInstruction.addEventListener("keyup", updateRecipeCreateControls);
recipeCreateInstruction.addEventListener("mouseup", updateRecipeCreateControls);
recipeAddVariable.addEventListener("click", addRecipeVariable);
recipeAttachmentLabel.addEventListener("input", updateRecipeCreateControls);
recipeCreateForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void saveRecipeFromRun();
});
document.querySelector("#recipe-create-cancel").addEventListener("click", () => {
  recipeCreateDialog.close();
});

recipeScheduleTimezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
recipeScheduleStart.value = localDateTimeValue(new Date(Date.now() + 5 * 60_000));

folderInput.addEventListener("change", async () => {
  const selected = Array.from(folderInput.files || []);
  const supported = selected.filter((file) => /\.(md|markdown|txt|text)$/i.test(file.name));
  try {
    state.attachments = [];
    attachmentInput.value = "";
    renderAttachments();
    state.files = await Promise.all(supported.map(async (file) => ({
      path: file.webkitRelativePath || file.name,
      content: await file.text(),
    })));
    state.files.sort((left, right) => left.path.localeCompare(right.path));
    renderSelectedFiles();
    setMessage(selected.length && !supported.length ? "此文件夹中没有找到 Markdown 或文本文件。" : "");
  } catch (error) {
    state.files = [];
    renderSelectedFiles();
    setMessage(`无法读取所选文件夹。${error.message}`);
  }
});

attachmentInput.addEventListener("change", async () => {
  const selected = Array.from(attachmentInput.files || []);
  if (!selected.length) return;
  state.files = [];
  folderInput.value = "";
  renderSelectedFiles();
  state.executionManuallyChosen = false;
  try {
    state.attachments = await Promise.all(selected.map(async (file) => {
      const textPreview = isTextAttachment(file)
        ? await file.slice(0, 16_000).text()
        : "";
      return {
        path: file.name,
        file,
        preview: file.size > 16_000 ? `${textPreview}\n\nPreview truncated.` : textPreview,
      };
    }));
    state.attachments.sort((left, right) => left.path.localeCompare(right.path));
    renderAttachments();
    setMessage("");
  } catch (error) {
    state.attachments = [];
    renderAttachments();
    setMessage(`无法读取所选文件。${error.message}`);
  } finally {
    attachmentInput.value = "";
  }
});

function isTextAttachment(file) {
  return file.type.startsWith("text/")
    || /\.(csv|tsv|txt|text|md|markdown|json|xml|ya?ml|html|log)$/i.test(file.name);
}

attachmentExecution.addEventListener("change", () => {
  state.executionManuallyChosen = true;
  executionHint.textContent = attachmentExecution.value === "local"
    ? "在本工作区本地运行，不调用模型。选择两个 CSV 文件即可合并表格并生成摘要。"
    : "通过现有审批策略将所选文件和指令发送给已配置的模型。";
});

artifactFilter.addEventListener("change", renderArtifacts);
pauseRunButton.addEventListener("click", () => void controlRun("pause"));
resumeRunButton.addEventListener("click", () => void controlRun("resume"));
cancelRunButton.addEventListener("click", () => void controlRun("cancel"));
runReportPreviewButton.addEventListener("click", toggleRunReportPreview);
openRunForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  await openRun(openRunId.value);
});

instructionInput.addEventListener("input", () => {
  characterCount.textContent = instructionInput.value.length.toLocaleString();
  updateSubmitButton();
});
runButton.addEventListener("click", startRun);
modelSelection.addEventListener("change", selectModel);
renderAttachments();

async function openRun(runId, documentId = null) {
  const selectedRunId = String(runId || "").trim();
  if (!selectedRunId) {
    setMessage("请输入运行编号。", "error");
    return;
  }
  try {
    const updated = normalizeRun(await apiRequest(`/api/runs/${encodeURIComponent(selectedRunId)}`));
    if (!updated.run_id) throw new Error("未找到此运行。");
    state.selectedArtifactIds.clear();
    setDeliveryMessage("");
    state.run = updated;
    runControlMessage.textContent = "";
    runControlMessage.hidden = true;
    openRunId.value = updated.run_id;
    state.selectedDocumentId = documentId || updated.documents[0]?.id || null;
    if (!updated.documents.some((document) => document.id === state.selectedDocumentId)) {
      state.selectedDocumentId = updated.documents[0]?.id || null;
    }
    state.previewCache.clear();
    state.artifactPreviewCache.clear();
    const query = new URLSearchParams({ run_id: updated.run_id });
    if (state.selectedDocumentId) query.set("document_id", state.selectedDocumentId);
    history.replaceState(null, "", `?${query.toString()}${window.location.hash}`);
    setMessage("");
    renderRun();
    schedulePoll(350);
  } catch (error) {
    setMessage(`无法打开此运行。${error.message}`);
  }
}

async function restoreRunFromQuery() {
  const query = new URLSearchParams(window.location.search);
  const runId = query.get("run_id");
  if (!runId) return;
  openRunId.value = runId;
  await openRun(runId, query.get("document_id"));
}

void restoreRunFromQuery();
void loadModelCatalog();
void loadRecipes();
