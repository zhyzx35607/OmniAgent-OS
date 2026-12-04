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
const recipeMessage = document.querySelector("#recipe-message");
const recipeApprovalMessage = document.querySelector("#recipe-approval-message");
const recipeResult = document.querySelector("#recipe-result");
const recipeResultRun = document.querySelector("#recipe-result-run");
const recipeResultOutput = document.querySelector("#recipe-result-output");
const recipeResultArtifact = document.querySelector("#recipe-result-artifact");
const recipeHistory = document.querySelector("#recipe-history");
const recipeHistoryEmpty = document.querySelector("#recipe-history-empty");
const recipeCreateDialog = document.querySelector("#recipe-create-dialog");
const recipeCreateForm = document.querySelector("#recipe-create-form");
const recipeCreateName = document.querySelector("#recipe-create-name");
const recipeUseInstructions = document.querySelector("#recipe-use-instructions");
const recipeUseAttachment = document.querySelector("#recipe-use-attachment");
const recipeSourceLabel = document.querySelector("#recipe-source-label");
const recipeAttachmentLabelWrap = document.querySelector("#recipe-attachment-label-wrap");
const recipeAttachmentLabel = document.querySelector("#recipe-attachment-label");
const recipeCreateMessage = document.querySelector("#recipe-create-message");
const recipeCreateSave = document.querySelector("#recipe-create-save");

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
  recipes: [],
  recipe: null,
  recipeHistory: [],
  recipeValues: {},
  recipeFileNames: {},
  recipeSourceDocument: null,
  recipePreviewTimer: null,
  recipePreviewSequence: 0,
  recipeBusy: false,
  pendingRecipeApproval: null,
  latestRecipeRun: null,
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
  const compareCurrent = document.querySelector("#compare-current");
  if (compareCurrent) {
    compareCurrent.hidden = active || failures > 0;
    compareCurrent.dataset.runId = state.run.run_id;
  }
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
    reusable.textContent = "Save as recipe";
    reusable.addEventListener("click", () => openRecipeCreate(item));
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
  recipeRun.textContent = "Launch task";
  showRecipeApprovalMessage("Your edits cleared the pending approval. Launch again to request approval for the updated inputs.");
}

async function loadRecipes(selectedId = null) {
  try {
    const payload = await apiRequest("/api/task-recipes");
    state.recipes = Array.isArray(payload.recipes) ? payload.recipes : [];
    renderRecipeLibrary();
    if (selectedId) await selectRecipe(selectedId);
  } catch (error) {
    showRecipeMessage(`Could not load the recipe gallery. ${error.message}`);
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
    detail.textContent = `${count} ${count === 1 ? "run" : "runs"}`;
    button.append(name, detail);
    button.addEventListener("click", () => selectRecipe(recipe.id));
    items.append(button);
  }
  recipeLibrary.replaceChildren(items);
}

async function selectRecipe(recipeId) {
  state.pendingRecipeApproval = null;
  state.latestRecipeRun = null;
  recipeRun.textContent = "Launch task";
  recipeRun.disabled = true;
  showRecipeApprovalMessage("");
  renderRecipeResult(null);
  recipeEditor.hidden = true;
  try {
    const payload = await apiRequest(`/api/task-recipes/${encodeURIComponent(recipeId)}`);
    state.recipe = payload.recipe || payload;
    state.recipeHistory = Array.isArray(payload.history) ? payload.history : [];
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
    renderRecipeLibrary();
    showRecipeMessage("");
    updateRecipePreview();
  } catch (error) {
    showRecipeMessage(`Could not open this recipe. ${error.message}`);
  }
}

function openRecipeCreate(item) {
  state.recipeSourceDocument = item;
  recipeCreateForm.reset();
  recipeCreateName.value = "New task recipe";
  recipeUseInstructions.checked = false;
  recipeUseAttachment.checked = false;
  recipeAttachmentLabel.value = "Source text file";
  recipeSourceLabel.textContent = `${item.path} will be used only to name a new upload field. Its path and content will not be saved.`;
  recipeAttachmentLabelWrap.hidden = true;
  recipeAttachmentLabel.hidden = true;
  showRecipeCreateMessage("");
  recipeCreateSave.disabled = true;
  recipeCreateDialog.showModal();
}

function updateRecipeCreateControls() {
  const useAttachment = recipeUseAttachment.checked;
  recipeAttachmentLabelWrap.hidden = !useAttachment;
  recipeAttachmentLabel.hidden = !useAttachment;
  recipeCreateSave.disabled = !recipeUseInstructions.checked || !recipeCreateName.value.trim();
}

async function saveRecipeFromRun() {
  if (!state.recipeSourceDocument || !recipeUseInstructions.checked) return;
  recipeCreateSave.disabled = true;
  showRecipeCreateMessage("");
  try {
    const attachmentFields = recipeUseAttachment.checked
      ? [{
        name: recipeFieldName(recipeAttachmentLabel.value || "Source text file"),
        label: recipeAttachmentLabel.value.trim() || "Source text file",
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
        use_instructions: true,
        attachment_fields: attachmentFields,
      }),
    });
    const recipe = payload.recipe || payload;
    recipeCreateDialog.close();
    await loadRecipes(recipe.id);
    showRecipeMessage("Recipe saved. Add new inputs and review the full instruction before launch.", "success");
    recipeEditor.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    showRecipeCreateMessage(`Could not save this recipe. ${error.message}`);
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
    empty.textContent = "This recipe has no fill-in fields yet. Add one to customize the instructions.";
    fragment.append(empty);
  }
  for (const field of state.recipe.fields) {
    const group = document.createElement("fieldset");
    group.className = "recipe-field";
    const legend = document.createElement("legend");
    legend.textContent = field.label;
    legend.title = field.name;
    const labelControl = recipeFieldControl(field.name, "label", "Field label", field.label);
    const kindControl = document.createElement("label");
    kindControl.className = "recipe-field-label";
    kindControl.append(document.createTextNode("Field type"));
    const kind = document.createElement("select");
    kind.dataset.fieldName = field.name;
    kind.dataset.fieldKind = "kind";
    for (const [value, text] of [["text", "Text"], ["attachment", "Text file"]]) {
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
    requiredControl.append(required, document.createTextNode("Required"));
    group.append(legend, labelControl, kindControl, requiredControl);

    if (kind.value === "text") {
      const defaultControl = recipeFieldControl(field.name, "default", "Default value", field.default || "");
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
          showRecipeMessage(`Could not read the selected text file. ${error.message}`);
        }
      });
      const selected = document.createElement("small");
      selected.className = "recipe-selected-file";
      selected.textContent = state.recipeFileNames[field.name] || "Choose a new local text file. Its filename is not sent.";
      uploadLabel.append(upload, selected);
      group.append(uploadLabel);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "recipe-remove-field";
    remove.textContent = "Remove field";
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
  const label = `Field ${index}`;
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
  recipePreview.textContent = "Updating preview…";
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
      recipeRun.textContent = state.pendingRecipeApproval ? "Approve and run" : "Launch task";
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
    showRecipeMessage("Recipe changes saved.", "success");
    renderRecipeHistory();
    await loadRecipes();
    updateRecipePreview();
  } catch (error) {
    showRecipeMessage(`Could not save this recipe. ${error.message}`);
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
  recipeRun.textContent = approved ? "Approving…" : "Submitting…";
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
          ? `Approval is required. ${reason} Review the instruction above, then select “Approve and run” to submit this task.`
          : "Approval is required. Review the instruction above, then select “Approve and run” to submit this task.",
      );
      recipeRun.textContent = "Approve and run";
      state.recipeHistory = await refreshRecipeHistory(state.recipe.id);
      renderRecipeHistory();
      return;
    }
    if (result.status !== "completed" || !result.run_id) {
      throw new Error(result.decision?.reason || `The task did not complete (${result.status || "unknown status"}).`);
    }
    state.pendingRecipeApproval = null;
    showRecipeApprovalMessage("");
    state.latestRecipeRun = result;
    renderRecipeResult(result);
    state.recipeHistory = await refreshRecipeHistory(state.recipe.id);
    renderRecipeHistory();
    showRecipeMessage(`Task ${result.run_id} completed with the new inputs.`, "success");
    recipeResult.scrollIntoView({ behavior: "smooth", block: "nearest" });
    await loadRecipes();
  } catch (error) {
    showRecipeMessage(`Could not launch this recipe. ${error.message}`);
  } finally {
    state.recipeBusy = false;
    recipeSave.disabled = false;
    recipeRun.textContent = state.pendingRecipeApproval ? "Approve and run" : "Launch task";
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
    const main = document.createElement("div");
    main.className = "recipe-history-row-main";
    const description = document.createElement("span");
    description.textContent = `${record.run_id} · ${record.status || "completed"}`;
    main.append(description);
    if (record.artifact_url) {
      const link = document.createElement("a");
      link.href = record.artifact_url;
      link.textContent = "Open output";
      link.setAttribute("download", "");
      main.append(link);
    }
    row.append(main);
    if (state.latestRecipeRun?.run_id === record.run_id && state.latestRecipeRun.output != null) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "View output";
      const output = document.createElement("pre");
      output.className = "recipe-history-output";
      output.textContent = recipeOutputText(state.latestRecipeRun.output);
      details.append(summary, output);
      row.append(details);
    }
    fragment.append(row);
  }
  recipeHistory.replaceChildren(fragment);
}

function recipeOutputText(value) {
  if (typeof value === "string") return value;
  if (value == null) return "No output was returned.";
  return JSON.stringify(value, null, 2);
}

function renderRecipeResult(result) {
  state.latestRecipeRun = result;
  recipeResult.hidden = !result;
  if (!result) return;
  recipeResultRun.textContent = `Run ${result.run_id} · ${result.status}`;
  recipeResultOutput.textContent = recipeOutputText(result.output);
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
recipeUseInstructions.addEventListener("change", updateRecipeCreateControls);
recipeUseAttachment.addEventListener("change", updateRecipeCreateControls);
recipeCreateName.addEventListener("input", updateRecipeCreateControls);
recipeAttachmentLabel.addEventListener("input", updateRecipeCreateControls);
recipeCreateForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void saveRecipeFromRun();
});
document.querySelector("#recipe-create-cancel").addEventListener("click", () => {
  recipeCreateDialog.close();
});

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
void loadRecipes();
