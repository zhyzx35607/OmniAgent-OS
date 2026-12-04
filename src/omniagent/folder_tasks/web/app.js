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
const runSection = document.querySelector("#run-section");
const runState = document.querySelector("#run-state");
const runSummary = document.querySelector("#run-summary");
const runProgress = document.querySelector("#run-progress");
const progressLabel = document.querySelector("#progress-label");
const bundleLink = document.querySelector("#bundle-link");
const sourceList = document.querySelector("#source-list");
const sourceCount = document.querySelector("#source-count");
const documentDetail = document.querySelector("#document-detail");
const resultsLayout = document.querySelector(".results-layout");
const fileRunPanel = document.querySelector("#file-run-panel");
const fileTaskStatus = document.querySelector("#file-task-status");
const fileTaskStatusLabel = document.querySelector("#file-task-status-label");
const fileTaskStatusMessage = document.querySelector("#file-task-status-message");
const fileTaskStatusActions = document.querySelector("#file-task-status-actions");
const fileTaskClarifications = document.querySelector("#file-task-clarifications");
const inputFileCount = document.querySelector("#input-file-count");
const inputFileList = document.querySelector("#input-file-list");
const artifactCount = document.querySelector("#artifact-count");
const artifactList = document.querySelector("#generated-artifact-list");
const artifactEmpty = document.querySelector("#artifact-empty");
const downloadSelectedButton = document.querySelector("#download-selected");
const executionBadge = document.querySelector("#execution-badge");
const taskAppLibrary = document.querySelector("#task-app-library");
const taskAppEmpty = document.querySelector("#task-app-empty");
const taskAppEditor = document.querySelector("#task-app-editor");
const taskAppName = document.querySelector("#task-app-name");
const taskAppTemplate = document.querySelector("#task-app-template");
const taskAppFields = document.querySelector("#task-app-fields");
const taskAppPreview = document.querySelector("#task-app-preview");
const taskAppExport = document.querySelector("#task-app-export");
const taskAppSave = document.querySelector("#task-app-save");
const taskAppRun = document.querySelector("#task-app-run");
const taskAppMessage = document.querySelector("#task-app-message");
const taskAppHistory = document.querySelector("#task-app-history");
const taskAppHistoryEmpty = document.querySelector("#task-app-history-empty");

const state = {
  files: [],
  attachments: [],
  executionManuallyChosen: false,
  run: null,
  selectedDocumentId: null,
  submitting: false,
  retrying: new Set(),
  previewCache: new Map(),
  previewLoading: new Set(),
  artifactPreviewCache: new Map(),
  artifactPreviewLoading: new Set(),
  selectedArtifactIds: new Set(),
  outputSelectionRun: null,
  downloadingArtifacts: false,
  pollTimer: null,
  taskApps: [],
  taskApp: null,
  taskAppHistory: [],
  taskAppPreviewTimer: null,
  taskAppPreviewSequence: 0,
  taskAppBusy: false,
};

const successStatuses = new Set(["success", "succeeded", "complete", "completed"]);
const failedStatuses = new Set(["failed", "error", "unsuccessful", "cancelled", "canceled", "blocked"]);
const activeStatuses = new Set(["pending", "queued", "running", "processing", "retrying"]);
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
    inputs: Array.isArray(run.inputs) ? run.inputs : [],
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

function bundleUrl() {
  return `/api/runs/${encodeURIComponent(state.run.run_id)}/results.zip`;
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
    throw new Error(detail.trim() || `Request failed (${response.status})`);
  }
  if (response.status === 204) return {};
  const contentType = response.headers.get("content-type") || "";
  return contentType.includes("application/json") ? response.json() : {};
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
    ? state.attachments.length ? "Uploading…" : "Starting…"
    : mode === "attachments" ? "Run attached task" : "Run on folder";
}

function renderSelectedFiles() {
  const count = state.files.length;
  fileSummary.textContent = count
    ? `${count} supported ${count === 1 ? "document" : "documents"} selected.`
    : "Select a folder to see its supported documents.";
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
    more.textContent = `+${count - 6} more`;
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
    ? `${count} ${count === 1 ? "file" : "files"} attached. The task receives these files together.`
    : "Attach one or more files to give a task its own inputs.";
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
    preview.textContent = attachment.preview || "Text preview is unavailable for this file type.";
    details.append(summary, preview);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-file-button";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", `Remove ${attachment.path}`);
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
    ? "Runs in this workspace without a model call. Select exactly two CSV files to merge their rows and produce a summary."
    : "Sends the selected files and instruction to the configured model through the existing approval policy.";

  if (count) {
    instructionHint.textContent = "The agent receives all attached files together with this instruction.";
    runNoteCopy.textContent = "Attached files stay separate from the generated outputs.";
  } else {
    instructionHint.textContent = "The same instruction is applied to every selected document.";
    runNoteCopy.textContent = "Each source gets its own result file.";
  }
  updateSubmitButton();
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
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
  const active = finished < total;
  const working = documents.filter((document) => activeStatuses.has(document.status)).length;

  runSection.hidden = false;
  sourceCount.textContent = String(total);
  runProgress.max = Math.max(1, total);
  runProgress.value = finished;
  progressLabel.textContent = `${finished} of ${total}`;
  runState.dataset.busy = String(active);
  runState.classList.toggle("complete", !active && failures === 0);
  runState.classList.toggle("failed", !active && failures > 0 && successes === 0);
  runState.querySelector("span:last-child").textContent = active
    ? answers ? "Needs your answer" : approvals && !working ? "Awaiting approval" : "In progress"
    : failures
      ? "Review needed"
      : "Complete";

  if (active) {
    runSummary.textContent = `${successes} complete · ${working} processing · ${answers} need${answers === 1 ? "s" : ""} your answer · ${approvals} awaiting approval · ${failures} need attention`;
  } else if (failures) {
    runSummary.textContent = `${successes} results ready · ${failures} unsuccessful ${failures === 1 ? "document" : "documents"} can be retried individually.`;
  } else if (fileRun) {
    runSummary.textContent = `${state.run.inputs.length} input ${state.run.inputs.length === 1 ? "file was" : "files were"} processed. ${state.run.artifacts.length} ${state.run.artifacts.length === 1 ? "output is" : "outputs are"} ready to preview or download.`;
  } else {
    runSummary.textContent = `All ${total} ${total === 1 ? "document is" : "documents are"} complete. Open a source to review and download its result.`;
  }

  bundleLink.href = bundleUrl();
  bundleLink.hidden = fileRun || successes === 0;
  executionBadge.hidden = !fileRun;
  executionBadge.textContent = state.run.execution === "local"
    ? "Local execution · no model call"
    : "Model-backed agent · approval policy applies";
  fileRunPanel.hidden = !fileRun;
  resultsLayout.hidden = fileRun;
  if (fileRun) {
    renderFileRun();
  } else {
    renderSourceList();
    renderDocumentDetail();
  }
  updateSubmitButton();
}

function renderFileRun() {
  renderFileTaskStatus();
  const inputs = state.run.inputs;
  const artifacts = state.run.artifacts;
  inputFileCount.textContent = String(inputs.length);
  artifactCount.textContent = String(artifacts.length);
  inputFileList.replaceChildren();
  artifactList.replaceChildren();
  artifactEmpty.hidden = artifacts.length > 0;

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
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "Preview input";
    const preview = document.createElement("pre");
    preview.className = "preview-content";
    preview.textContent = textForPreview(input.preview) || "Text preview is unavailable for this file type.";
    details.append(summary, preview);
    card.append(heading, details);
    inputFileList.append(card);
  }

  if (artifacts.length && state.outputSelectionRun !== state.run.run_id) {
    state.selectedArtifactIds = new Set(artifacts.map((artifact) => String(artifact.id)));
    state.outputSelectionRun = state.run.run_id;
  }

  for (const artifact of artifacts) {
    const artifactId = String(artifact.id);
    const card = document.createElement("article");
    card.className = "file-run-item artifact-item";
    const heading = document.createElement("div");
    heading.className = "artifact-item-heading";
    const label = document.createElement("label");
    label.className = "artifact-select";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.selectedArtifactIds.has(artifactId);
    checkbox.setAttribute("aria-label", `Include ${artifact.path} in ZIP`);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selectedArtifactIds.add(artifactId);
      else state.selectedArtifactIds.delete(artifactId);
      updateArtifactDownloadButton();
    });
    const name = document.createElement("strong");
    name.textContent = artifact.path;
    name.title = artifact.path;
    label.append(checkbox, name);
    const size = document.createElement("span");
    size.textContent = formatBytes(Number(artifact.size || 0));
    heading.append(label, size);

    const actions = document.createElement("div");
    actions.className = "artifact-actions";
    const download = document.createElement("a");
    download.className = "download-link";
    download.href = artifact.download_url || artifact.preview_url || "#";
    download.setAttribute("download", "");
    download.textContent = "Download file";
    actions.append(download);

    const preview = document.createElement("pre");
    preview.className = "preview-content artifact-preview";
    const cached = state.artifactPreviewCache.get(artifactId);
    const embedded = textForPreview(artifact.preview);
    preview.textContent = cached ?? embedded ?? "";
    if (cached === undefined && !embedded && artifact.preview_url && !state.artifactPreviewLoading.has(artifactId)) {
      preview.textContent = "Loading preview…";
      preview.classList.add("preview-placeholder");
      void loadArtifactPreview(artifact);
    }
    card.append(heading, actions, preview);
    artifactList.append(card);
  }
  updateArtifactDownloadButton();
}

function renderFileTaskStatus() {
  const task = state.run.documents[0];
  fileTaskStatus.hidden = !task;
  if (!task) return;

  const status = task.status;
  fileTaskStatusLabel.textContent = status === "succeeded" ? "Task complete"
    : status === "awaiting_approval" ? "Approval required"
      : answerStatuses.has(status) ? "Your answer is needed"
        : status === "failed" ? "Task needs attention"
          : status === "running" ? "Task in progress" : "Task queued";
  fileTaskStatusMessage.textContent = status === "awaiting_approval"
    ? task.approval_reason || "Review before the configured provider receives these files."
    : answerStatuses.has(status)
      ? "The task is paused until you answer the question below."
      : status === "failed"
        ? task.error?.message || textForPreview(task.error) || "The task failed."
        : status === "succeeded"
          ? "The finished files are available in Generated artifacts."
          : "The attached files are being processed together.";

  fileTaskStatusActions.replaceChildren();
  if (status === "awaiting_approval") {
    const approve = document.createElement("button");
    approve.type = "button";
    approve.className = "text-button primary";
    approve.textContent = state.retrying.has(task.id) ? "Approving…" : "Approve and process";
    approve.disabled = state.retrying.has(task.id);
    approve.addEventListener("click", () => decideApproval(task, "approve"));
    const reject = document.createElement("button");
    reject.type = "button";
    reject.className = "text-button";
    reject.textContent = "Reject";
    reject.disabled = state.retrying.has(task.id);
    reject.addEventListener("click", () => decideApproval(task, "reject"));
    fileTaskStatusActions.append(approve, reject);
  } else if (status === "failed" && task.retryable !== false) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "text-button primary";
    retry.textContent = state.retrying.has(task.id) ? "Retrying…" : "Retry task";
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

function updateArtifactDownloadButton() {
  const available = new Set(state.run?.artifacts.map((artifact) => String(artifact.id)) || []);
  const selected = [...state.selectedArtifactIds].filter((id) => available.has(id));
  downloadSelectedButton.disabled = selected.length === 0 || Boolean(state.downloadingArtifacts);
  downloadSelectedButton.textContent = state.downloadingArtifacts
    ? "Preparing ZIP…"
    : `Download selected ZIP${selected.length ? ` · ${selected.length}` : ""}`;
}

async function loadArtifactPreview(artifact) {
  const artifactId = String(artifact.id);
  state.artifactPreviewLoading.add(artifactId);
  try {
    const response = await fetch(artifact.preview_url, { headers: { Accept: "text/plain, application/json" } });
    if (!response.ok) throw new Error(`Could not load preview (${response.status})`);
    const contentType = response.headers.get("content-type") || "";
    const content = contentType.includes("application/json")
      ? textForPreview(await response.json())
      : await response.text();
    state.artifactPreviewCache.set(artifactId, content);
  } catch (error) {
    state.artifactPreviewCache.set(artifactId, `Preview unavailable. Download the file to open it.\n\n${error.message}`);
  } finally {
    state.artifactPreviewLoading.delete(artifactId);
    renderFileRun();
  }
}

async function downloadSelectedArtifacts() {
  const available = new Set(state.run?.artifacts.map((artifact) => String(artifact.id)) || []);
  const artifactIds = [...state.selectedArtifactIds].filter((id) => available.has(id));
  if (!artifactIds.length || state.downloadingArtifacts) return;
  state.downloadingArtifacts = true;
  updateArtifactDownloadButton();
  try {
    const response = await fetch(`/api/runs/${encodeURIComponent(state.run.run_id)}/artifacts.zip`, {
      method: "POST",
      headers: { Accept: "application/zip", "Content-Type": "application/json" },
      body: JSON.stringify({ artifact_ids: artifactIds }),
    });
    if (!response.ok) throw new Error((await response.text()).trim() || `Request failed (${response.status})`);
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = "task-artifacts.zip";
    link.click();
    URL.revokeObjectURL(objectUrl);
  } catch (error) {
    setMessage(`Could not download the selected outputs. ${error.message}`);
  } finally {
    state.downloadingArtifacts = false;
    updateArtifactDownloadButton();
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
    button.setAttribute("aria-label", `${item.path}, ${status}`);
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
      ? "Result ready"
      : status === "awaiting_approval" ? "Needs approval"
        : answerStatuses.has(status) ? "Needs your answer" : status;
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
    documentDetail.innerHTML = '<div class="empty-detail"><span class="empty-icon" aria-hidden="true">▤</span><h2>Select a document</h2><p>Choose a source from the list to review its individual result.</p></div>';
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
  const badge = document.createElement("span");
  badge.className = `detail-state ${status}`;
  badge.textContent = status === "succeeded" ? "Result ready"
    : answerStatuses.has(status) ? "Needs your answer" : status;
  header.append(heading, badge);

  const actions = document.createElement("div");
  actions.className = "detail-actions";
  if (status === "succeeded") {
    const download = document.createElement("a");
    download.className = "download-link";
    download.href = resultUrl(item);
    download.setAttribute("download", "");
    download.innerHTML = '<span aria-hidden="true">↓</span> Download result';
    const reusable = document.createElement("button");
    reusable.type = "button";
    reusable.className = "text-button primary";
    reusable.textContent = "Make reusable";
    reusable.addEventListener("click", () => makeReusable(item));
    actions.append(download, reusable);
  }
  if (status === "awaiting_approval") {
    const approve = document.createElement("button");
    approve.type = "button";
    approve.className = "text-button primary";
    approve.textContent = state.retrying.has(item.id) ? "Approving…" : "Approve and process";
    approve.disabled = state.retrying.has(item.id);
    approve.addEventListener("click", () => decideApproval(item, "approve"));
    const reject = document.createElement("button");
    reject.type = "button";
    reject.className = "text-button";
    reject.textContent = "Reject";
    reject.disabled = state.retrying.has(item.id);
    reject.addEventListener("click", () => decideApproval(item, "reject"));
    actions.append(approve, reject);
  }
  if (status === "failed" && item.retryable !== false) {
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "text-button primary";
    retry.textContent = state.retrying.has(item.id) ? "Retrying…" : "Retry this document";
    retry.disabled = state.retrying.has(item.id);
    retry.title = "Only this source will be retried. Completed documents are kept.";
    retry.addEventListener("click", () => retryDocument(item));
    actions.append(retry);
  }

  const content = document.createElement("div");
  content.className = "result-preview";
  if (status === "succeeded") {
    const embedded = textForPreview(item.result ?? item.output ?? item.content);
    const cached = state.previewCache.get(item.id);
    content.append(makePreview("Result", cached ?? embedded ?? ""));
    if (cached === undefined && !embedded && !state.previewLoading.has(item.id)) {
      const placeholder = content.querySelector(".preview-content");
      placeholder.classList.add("preview-placeholder");
      placeholder.textContent = "Loading result preview…";
      void loadPreview(item);
    } else if (cached === undefined && !embedded && state.previewLoading.has(item.id)) {
      const placeholder = content.querySelector(".preview-content");
      placeholder.classList.add("preview-placeholder");
      placeholder.textContent = "Loading result preview…";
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
      explanation.textContent = "Retrying will run the instruction for this document only. Other finished results are preserved.";
      content.append(explanation);
    }
  } else if (status === "awaiting_approval") {
    const message = document.createElement("p");
    message.className = "preview-placeholder";
    message.textContent = item.approval_reason || "Policy requires approval before the source is sent to the configured provider.";
    content.append(message);
  } else if (answerStatuses.has(status)) {
    const message = document.createElement("p");
    message.className = "preview-placeholder";
    message.textContent = "This task is paused until you answer the question below. Your existing work is saved.";
    content.append(message);
  } else {
    const message = document.createElement("p");
    message.className = "preview-placeholder";
    message.textContent = status === "running" ? "This document is being processed." : "Waiting for this document to start.";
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
    summary.textContent = "View source document";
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
    if (!response.ok) throw new Error(`Could not load preview (${response.status})`);
    const contentType = response.headers.get("content-type") || "";
    const content = contentType.includes("application/json")
      ? textForPreview(await response.json())
      : await response.text();
    state.previewCache.set(item.id, content);
  } catch (error) {
    state.previewCache.set(item.id, `Preview unavailable. Use Download result to open this deliverable.\n\n${error.message}`);
  } finally {
    state.previewLoading.delete(item.id);
    if (state.selectedDocumentId === item.id) renderDocumentDetail();
  }
}

function isRunActive() {
  if (!state.run) return false;
  return state.run.documents.some((document) =>
    activeStatuses.has(document.status) || approvalStatuses.has(document.status) || answerStatuses.has(document.status))
    || ["queued", "running", "awaiting_approval", "awaiting_answer"].includes(state.run.status);
}

function schedulePoll(delay = 1200) {
  clearTimeout(state.pollTimer);
  if (!state.run?.run_id || !isRunActive()) return;
  state.pollTimer = setTimeout(refreshRun, delay);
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
    runSummary.textContent = `Can't refresh run status. Retrying shortly. ${error.message}`;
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
    setMessage(`Retry failed for ${item.path}: ${error.message}`);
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
    setMessage(`Could not record the approval for ${item.path}: ${error.message}`);
  }
}

async function startRun() {
  if (runButton.disabled) return;
  state.submitting = true;
  updateSubmitButton();
  setMessage("");
  runSection.hidden = false;
  runSummary.textContent = state.attachments.length
    ? "Preparing attached files…"
    : "Reading documents and starting the run…";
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
    state.run = normalizeRun(payload);
    if (!state.run.run_id) throw new Error("The server did not return a run identifier.");
    if (!state.run.documents.length && !isFileRun(state.run)) {
      throw new Error("The server did not return document statuses.");
    }
    state.selectedDocumentId = state.run.documents[0]?.id || null;
    state.previewCache.clear();
    state.artifactPreviewCache.clear();
    state.selectedArtifactIds.clear();
    state.outputSelectionRun = null;
    renderRun();
    schedulePoll(350);
  } catch (error) {
    runSection.hidden = true;
    setMessage(`Could not start the task. ${error.message}`);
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
    setUploadProgress(index / state.attachments.length * 20, `Preparing ${selected.path}…`);
    const contentBase64 = await readFileAsBase64(selected.file, (fraction) => {
      setUploadProgress((index + fraction) / state.attachments.length * 20, `Preparing ${selected.path}…`);
    });
    attachments.push({
      path: selected.path,
      content_base64: contentBase64,
      media_type: selected.file.type || "application/octet-stream",
    });
  }
  setUploadProgress(20, "Uploading files…");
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
      if (separator < 0) reject(new Error(`Could not encode ${file.name}.`));
      else resolve(dataUrl.slice(separator + 1));
    });
    reader.addEventListener("error", () => reject(reader.error || new Error(`Could not read ${file.name}.`)));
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
      setUploadProgress(20 + event.loaded / event.total * 80, "Uploading files…");
    });
    request.addEventListener("load", () => {
      let response = {};
      try {
        response = JSON.parse(request.responseText || "{}");
      } catch {
        reject(new Error(`The server returned an invalid response (${request.status}).`));
        return;
      }
      if (request.status < 200 || request.status >= 300) {
        reject(new Error(response.error || `Request failed (${request.status}).`));
        return;
      }
      setUploadProgress(100, "Files uploaded. Task started.");
      resolve(response);
    });
    request.addEventListener("error", () => reject(new Error("The upload connection failed.")));
    request.send(JSON.stringify(payload));
  });
}

function showTaskAppMessage(message, kind = "error") {
  taskAppMessage.textContent = message;
  taskAppMessage.classList.toggle("success", kind === "success");
  taskAppMessage.hidden = !message;
}

async function loadTaskApps(selectedId = null) {
  try {
    const payload = await apiRequest("/api/task-apps");
    state.taskApps = Array.isArray(payload.apps) ? payload.apps : [];
    renderTaskAppLibrary();
    if (selectedId) await selectTaskApp(selectedId);
  } catch (error) {
    showTaskAppMessage(`Could not load the task app library. ${error.message}`);
  }
}

function renderTaskAppLibrary() {
  const items = document.createDocumentFragment();
  taskAppEmpty.hidden = state.taskApps.length > 0;
  for (const app of state.taskApps) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "task-app-choice";
    button.setAttribute("aria-current", String(app.id === state.taskApp?.id));
    const name = document.createElement("strong");
    name.textContent = app.name;
    const detail = document.createElement("span");
    const count = Number(app.run_count || 0);
    detail.textContent = `${count} ${count === 1 ? "run" : "runs"}`;
    button.append(name, detail);
    button.addEventListener("click", () => selectTaskApp(app.id));
    items.append(button);
  }
  taskAppLibrary.replaceChildren(items);
}

async function selectTaskApp(appId) {
  try {
    const payload = await apiRequest(`/api/task-apps/${encodeURIComponent(appId)}`);
    state.taskApp = payload.app;
    state.taskAppHistory = Array.isArray(payload.history) ? payload.history : [];
    taskAppName.value = state.taskApp.name;
    taskAppTemplate.value = state.taskApp.request_template;
    taskAppEditor.hidden = false;
    taskAppExport.href = `/api/task-apps/${encodeURIComponent(appId)}/export`;
    renderTaskAppFields();
    renderTaskAppHistory();
    renderTaskAppLibrary();
    showTaskAppMessage("");
    updateTaskAppPreview();
  } catch (error) {
    showTaskAppMessage(`Could not open this task app. ${error.message}`);
  }
}

async function makeReusable(item) {
  const button = Array.from(documentDetail.querySelectorAll("button")).find((candidate) =>
    candidate.textContent === "Make reusable");
  if (button) {
    button.disabled = true;
    button.textContent = "Creating…";
  }
  try {
    const basename = item.path.split("/").pop().replace(/\.[^.]+$/, "");
    const payload = await apiRequest("/api/task-apps/from-run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        run_id: state.run.run_id,
        document_id: item.id,
        name: `${basename || "Document"} task`,
      }),
    });
    state.taskApp = payload.app;
    state.taskAppHistory = [];
    taskAppEditor.hidden = false;
    taskAppName.value = payload.app.name;
    taskAppTemplate.value = payload.app.request_template;
    taskAppExport.href = `/api/task-apps/${encodeURIComponent(payload.app.id)}/export`;
    renderTaskAppFields();
    renderTaskAppHistory();
    showTaskAppMessage("Task app created from this successful run. Edit its labels, defaults, or request before running it.", "success");
    await loadTaskApps(payload.app.id);
    taskAppEditor.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showTaskAppMessage(`Could not make this run reusable. ${error.message}`);
    if (button) {
      button.disabled = false;
      button.textContent = "Make reusable";
    }
  }
}

function renderTaskAppFields() {
  const fragment = document.createDocumentFragment();
  for (const field of state.taskApp.fields) {
    const group = document.createElement("fieldset");
    group.className = "task-app-field";
    const legend = document.createElement("legend");
    legend.textContent = field.label;
    legend.title = field.name;
    const labelControl = taskAppFieldControl(field.name, "label", "Field label", field.label);
    const defaultControl = taskAppFieldControl(field.name, "default", "Default value", field.default);
    defaultControl.querySelector("textarea").dataset.previousDefault = field.default;
    const valueControl = taskAppFieldControl(field.name, "value", field.label, field.default);
    valueControl.classList.add("task-app-value");
    group.append(legend, labelControl, defaultControl, valueControl);
    fragment.append(group);
  }
  taskAppFields.replaceChildren(fragment);
}

function taskAppFieldControl(name, kind, labelText, value) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const control = document.createElement("textarea");
  control.rows = kind === "value" ? 4 : 2;
  control.value = value || "";
  control.dataset.fieldName = name;
  control.dataset.fieldKind = kind;
  control.addEventListener("input", () => {
    if (kind === "default") {
      const runValue = taskAppFieldInput(name, "value");
      if (runValue.value === control.dataset.previousDefault) runValue.value = control.value;
      control.dataset.previousDefault = control.value;
    }
    if (kind === "label") {
      const group = control.closest("fieldset");
      group.querySelector("legend").textContent = control.value || name;
      taskAppFieldInput(name, "value").closest("label").firstChild.textContent = control.value || name;
    }
    updateTaskAppPreview();
  });
  label.append(control);
  return label;
}

function currentTaskAppDefinition() {
  const definition = JSON.parse(JSON.stringify(state.taskApp));
  definition.name = taskAppName.value;
  definition.request_template = taskAppTemplate.value;
  for (const field of definition.fields) {
    field.label = taskAppFieldInput(field.name, "label").value;
    field.default = taskAppFieldInput(field.name, "default").value;
  }
  return definition;
}

function currentTaskAppValues() {
  return Object.fromEntries(state.taskApp.fields.map((field) => [
    field.name,
    taskAppFieldInput(field.name, "value").value,
  ]));
}

function taskAppFieldInput(name, kind) {
  return taskAppFields.querySelector(
    `[data-field-name="${CSS.escape(name)}"][data-field-kind="${kind}"]`,
  );
}

function updateTaskAppPreview() {
  if (!state.taskApp) return;
  clearTimeout(state.taskAppPreviewTimer);
  const definition = currentTaskAppDefinition();
  const values = currentTaskAppValues();
  const sequence = ++state.taskAppPreviewSequence;
  state.taskAppPreviewTimer = setTimeout(async () => {
    try {
      const payload = await apiRequest("/api/task-apps/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ definition, values }),
      });
      if (sequence === state.taskAppPreviewSequence) taskAppPreview.textContent = payload.request;
    } catch (error) {
      if (sequence === state.taskAppPreviewSequence) taskAppPreview.textContent = error.message;
    }
  }, 180);
}

async function saveTaskApp() {
  if (!state.taskApp || state.taskAppBusy) return;
  state.taskAppBusy = true;
  taskAppSave.disabled = true;
  try {
    const definition = currentTaskAppDefinition();
    const payload = await apiRequest(`/api/task-apps/${encodeURIComponent(state.taskApp.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(definition),
    });
    state.taskApp = payload.app;
    state.taskAppHistory = payload.history || state.taskAppHistory;
    showTaskAppMessage("Changes saved.", "success");
    renderTaskAppHistory();
    await loadTaskApps();
    updateTaskAppPreview();
  } catch (error) {
    showTaskAppMessage(`Could not save this task app. ${error.message}`);
  } finally {
    state.taskAppBusy = false;
    taskAppSave.disabled = false;
  }
}

async function runTaskApp() {
  if (!state.taskApp || state.taskAppBusy) return;
  state.taskAppBusy = true;
  taskAppRun.disabled = true;
  taskAppRun.textContent = "Submitting…";
  showTaskAppMessage("");
  try {
    const definition = currentTaskAppDefinition();
    const saved = await apiRequest(`/api/task-apps/${encodeURIComponent(state.taskApp.id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(definition),
    });
    state.taskApp = saved.app;
    const result = await apiRequest(`/api/task-apps/${encodeURIComponent(state.taskApp.id)}/runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values: currentTaskAppValues(), approved: true }),
    });
    if (result.status !== "completed" || !result.artifact_url) {
      throw new Error(result.status === "approval_required" ? "The policy requires approval before this run can be submitted." : "The task did not complete.");
    }
    state.taskAppHistory = await refreshTaskAppHistory(state.taskApp.id);
    renderTaskAppHistory();
    showTaskAppMessage(`Run ${result.run_id} completed. Open its output from run history.`, "success");
    await loadTaskApps();
  } catch (error) {
    showTaskAppMessage(`Task app run failed. ${error.message}`);
  } finally {
    state.taskAppBusy = false;
    taskAppRun.disabled = false;
    taskAppRun.textContent = "Approve and run";
  }
}

async function refreshTaskAppHistory(appId) {
  const payload = await apiRequest(`/api/task-apps/${encodeURIComponent(appId)}`);
  state.taskApp = payload.app;
  return Array.isArray(payload.history) ? payload.history : [];
}

function renderTaskAppHistory() {
  const fragment = document.createDocumentFragment();
  const records = [...state.taskAppHistory].reverse();
  taskAppHistoryEmpty.hidden = records.length > 0;
  for (const record of records) {
    const row = document.createElement("div");
    row.className = "task-app-history-row";
    const description = document.createElement("span");
    description.textContent = `${record.run_id} · ${record.status}`;
    row.append(description);
    if (record.artifact_url) {
      const link = document.createElement("a");
      link.href = record.artifact_url;
      link.textContent = "Open output";
      link.setAttribute("download", "");
      row.append(link);
    }
    fragment.append(row);
  }
  taskAppHistory.replaceChildren(fragment);
}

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
    setMessage(selected.length && !supported.length ? "No Markdown or text documents were found in this folder." : "");
  } catch (error) {
    state.files = [];
    renderSelectedFiles();
    setMessage(`Could not read the selected folder. ${error.message}`);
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
    setMessage(`Could not read the selected files. ${error.message}`);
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
    ? "Runs in this workspace without a model call. Select exactly two CSV files to merge their rows and produce a summary."
    : "Sends the selected files and instruction to the configured model through the existing approval policy.";
});

downloadSelectedButton.addEventListener("click", downloadSelectedArtifacts);

instructionInput.addEventListener("input", () => {
  characterCount.textContent = instructionInput.value.length.toLocaleString();
  updateSubmitButton();
});
runButton.addEventListener("click", startRun);
renderAttachments();

async function restoreRunFromQuery() {
  const query = new URLSearchParams(window.location.search);
  const runId = query.get("run_id");
  if (!runId) return;
  try {
    const updated = normalizeRun(await apiRequest(`/api/runs/${encodeURIComponent(runId)}`));
    if (!updated.run_id || !updated.documents.length) return;
    state.run = updated;
    state.selectedDocumentId = query.get("document_id") || updated.documents[0].id;
    if (!updated.documents.some((document) => document.id === state.selectedDocumentId)) {
      state.selectedDocumentId = updated.documents[0].id;
    }
    renderRun();
    schedulePoll(350);
  } catch (error) {
    setMessage(`Could not open this task. ${error.message}`);
  }
}

void restoreRunFromQuery();
