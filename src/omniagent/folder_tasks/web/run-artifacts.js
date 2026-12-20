const runTitle = document.querySelector("#artifact-run-title");
const runSubtitle = document.querySelector("#artifact-run-subtitle");
const messageNode = document.querySelector("#artifact-message");
const runBack = document.querySelector("#artifact-run-back");
const downloadAll = document.querySelector("#artifact-download-all");
const stepFilter = document.querySelector("#artifact-step-filter");
const typeFilter = document.querySelector("#artifact-type-filter");
const countNode = document.querySelector("#artifact-count");
const artifactList = document.querySelector("#artifacts-list");
const emptyNode = document.querySelector("#artifacts-empty");

const typeLabels = {
  markdown: "Markdown 文档",
  csv: "CSV 表格",
  image: "图片",
  text: "文本",
  other: "其他文件",
};

let artifacts = [];
let runId = "";

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function showMessage(text, kind = "info") {
  messageNode.textContent = text;
  messageNode.className = `message artifact-message ${kind}`;
  messageNode.hidden = !text;
}

async function getRun(id) {
  const response = await fetch(`/api/runs/${encodeURIComponent(id)}`);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "读取运行成果失败。");
  return data.run || data;
}

function formatBytes(value) {
  if (value == null) return "大小未知";
  const size = Number(value);
  if (!Number.isFinite(size) || size < 0) return "大小未知";
  if (size < 1024) return `${size} 字节`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  if (size < 1024 * 1024 * 1024) return `${(size / (1024 * 1024)).toFixed(1)} MB`;
  return `${(size / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function formatDate(value) {
  if (!value) return "未记录";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).format(date);
}

function artifactName(artifact) {
  return String(artifact.name || artifact.path || "未命名文件");
}

function artifactStep(artifact) {
  return String(artifact.source_step || "未记录");
}

function artifactStepLabel(artifact) {
  return String(artifact.source_step_name || artifact.source_step || "未记录");
}

function artifactKind(artifact) {
  const kind = String(artifact.kind || "").toLowerCase();
  if (typeLabels[kind]) return kind;
  const mediaType = String(artifact.media_type || "").toLowerCase();
  const suffix = String(artifact.path || artifact.name || "").toLowerCase().split(".").pop();
  if (mediaType.startsWith("image/") || ["avif", "bmp", "gif", "jpeg", "jpg", "png", "svg", "webp"].includes(suffix)) return "image";
  if (mediaType === "text/csv" || suffix === "csv") return "csv";
  if (mediaType === "text/markdown" || ["md", "markdown"].includes(suffix)) return "markdown";
  if (mediaType.startsWith("text/") || ["txt", "log"].includes(suffix)) return "text";
  return "other";
}

function appendOptions(select, values, labelFor) {
  for (const value of values) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = labelFor(value);
    select.append(option);
  }
  select.disabled = values.length === 0;
}

function previewNode(artifact, kind) {
  const preview = element("div", "artifact-preview");
  const url = artifact.preview_url;
  if (!url) {
    preview.append(element("p", "artifact-preview-note", "此文件暂不支持在线预览。"));
  } else if (kind === "image") {
    const image = document.createElement("img");
    image.className = "artifact-preview-image";
    image.src = url;
    image.alt = artifactName(artifact);
    image.loading = "lazy";
    preview.append(image);
  } else if (["markdown", "csv", "text"].includes(kind)) {
    const pre = element("pre", "artifact-preview-text", "打开预览时读取文件内容。");
    pre.dataset.previewUrl = url;
    preview.append(pre);
  } else {
    const open = element("a", "text-button", "在新窗口打开文件");
    open.href = url;
    open.target = "_blank";
    open.rel = "noopener";
    preview.append(open);
  }
  return preview;
}

function createArtifactCard(artifact) {
  const card = element("article", "artifact-card");
  const kind = artifactKind(artifact);
  const missing = artifact.status === "missing";
  const missingReason = missing ? String(artifact.missing_reason || "") : "";
  const name = String(artifact.display_name || artifactName(artifact));
  const sourceStep = artifactStep(artifact);
  if (missing) card.classList.add("artifact-missing");
  card.dataset.step = sourceStep;
  card.dataset.kind = kind;

  const heading = element("div", "artifact-card-heading");
  const filename = element("h2", "artifact-filename", name);
  filename.title = name;
  const kindBadge = element("span", "artifact-kind", typeLabels[kind]);
  heading.append(filename, kindBadge);
  if (missing) heading.append(element("span", "artifact-status artifact-status-missing", missingReason || "未生成"));

  const metadata = element("dl", "artifact-metadata");
  const sourceLabel = element("dt", "", "来源步骤");
  const sourceValue = element("dd", "");
  const sourceLink = element("a", "artifact-source-link", artifactStepLabel(artifact));
  sourceLink.href = `/folder-tasks?run_id=${encodeURIComponent(runId)}#step=${encodeURIComponent(sourceStep)}`;
  sourceValue.append(sourceLink);
  metadata.append(sourceLabel, sourceValue);
  metadata.append(
    element("dt", "", missingReason ? "原文件大小" : "文件大小"),
    element("dd", "", missing && !missingReason ? "未生成" : formatBytes(artifact.size)),
  );
  metadata.append(element("dt", "", "生成时间"), element("dd", "", formatDate(artifact.generated_at)));

  card.append(heading, metadata);
  if (!missing) {
    const actions = element("div", "artifact-actions");
    const previewToggle = element("button", "text-button artifact-preview-toggle", "预览文件");
    previewToggle.type = "button";
    previewToggle.setAttribute("aria-expanded", "false");
    const download = element("a", "primary-button artifact-download-link", "下载文件");
    download.href = artifact.download_url;
    download.download = name.split("/").pop();
    actions.append(previewToggle, download);

    const preview = previewNode(artifact, kind);
    preview.hidden = true;
    previewToggle.addEventListener("click", () => {
      preview.hidden = !preview.hidden;
      previewToggle.setAttribute("aria-expanded", String(!preview.hidden));
      previewToggle.textContent = preview.hidden ? "预览文件" : "收起预览";
      const pre = preview.querySelector(".artifact-preview-text[data-preview-url]");
      if (!preview.hidden && pre && !pre.dataset.loaded) {
        pre.dataset.loaded = "true";
        pre.textContent = "正在读取预览…";
        fetch(pre.dataset.previewUrl).then(async (response) => {
          if (!response.ok) throw new Error("无法读取文件预览。");
          pre.textContent = await response.text();
        }).catch((error) => {
          pre.textContent = error.message;
        });
      }
    });
    card.append(actions, preview);
  }
  return card;
}

function applyFilters() {
  const selectedStep = stepFilter.value;
  const selectedType = typeFilter.value;
  let visibleCount = 0;
  for (const card of artifactList.children) {
    const visible = (!selectedStep || card.dataset.step === selectedStep)
      && (!selectedType || card.dataset.kind === selectedType);
    card.hidden = !visible;
    if (visible) visibleCount += 1;
  }
  countNode.textContent = `${visibleCount} / ${artifacts.length} 个成果项`;
  emptyNode.hidden = visibleCount > 0;
  if (artifacts.length && visibleCount === 0) emptyNode.textContent = "当前筛选条件下没有已声明或生成的成果。";
  else emptyNode.textContent = "本次运行没有已声明或生成的成果。";
}

function renderArtifacts(run) {
  artifacts = Array.isArray(run.artifacts) ? run.artifacts : [];
  const generatedArtifacts = artifacts.filter((artifact) => artifact.status !== "missing");
  artifactList.replaceChildren();
  const steps = [...new Set(artifacts.map(artifactStep))].sort((left, right) => left.localeCompare(right, "zh-CN"));
  const kinds = [...new Set(artifacts.map(artifactKind))].sort();
  appendOptions(stepFilter, steps, (step) => step);
  appendOptions(typeFilter, kinds, (kind) => typeLabels[kind]);
  for (const artifact of artifacts) artifactList.append(createArtifactCard(artifact));
  downloadAll.href = `/api/runs/${encodeURIComponent(runId)}/artifacts.zip`;
  downloadAll.hidden = generatedArtifacts.length === 0;
  applyFilters();
}

async function loadRun() {
  const params = new URLSearchParams(window.location.search);
  runId = params.get("run_id") || "";
  if (!runId) {
    showMessage("缺少运行编号，无法读取运行成果。", "error");
    return;
  }
  runBack.href = `/folder-tasks?run_id=${encodeURIComponent(runId)}`;
  showMessage("正在读取运行成果…");
  try {
    const run = await getRun(runId);
    runTitle.textContent = run.name || run.workflow?.name || "运行成果";
    runSubtitle.textContent = `运行编号：${run.run_id || runId}`;
    renderArtifacts(run);
    showMessage("");
  } catch (error) {
    showMessage(error.message, "error");
  }
}

stepFilter.addEventListener("change", applyFilters);
typeFilter.addEventListener("change", applyFilters);
loadRun();
