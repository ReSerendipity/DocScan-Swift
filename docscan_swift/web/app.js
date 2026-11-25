(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const state = {
    file: null,
    inspect: null,
    inspectToken: 0,
    models: [],
    defaultModel: "complex",
    task: null,
    pageIndex: 0,
    outputTab: "markdown",
    pollTimer: null,
  };
  const activeStatuses = new Set(["QUEUED", "RUNNING", "CANCEL_REQUESTED"]);
  const statusLabels = {
    QUEUED: "排队中",
    RUNNING: "处理中",
    CANCEL_REQUESTED: "正在取消",
    SUCCEEDED: "已完成",
    FAILED: "失败",
    CANCELLED: "已取消",
    NOT_READY: "模型未就绪",
    PENDING: "等待处理",
    EMPTY: "空结果",
  };
  const phaseLabels = {
    queued: "等待开始",
    rendering: "本地渲染页面",
    checking_model: "检查模型状态",
    ocr: "模型识别",
    writing_results: "写入结果",
    completed: "识别完成",
    failed: "任务失败",
    cancelling: "等待当前推理结束",
    cancelled: "任务已取消",
    not_ready: "模型未就绪",
  };
  let toastTimer = null;

  function toast(message) {
    const element = byId("toast");
    element.textContent = message;
    element.classList.add("visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => element.classList.remove("visible"), 2600);
  }

  function showError(message) {
    const element = byId("importError");
    element.textContent = message;
    element.hidden = !message;
  }

  async function api(url, options = {}) {
    const response = await fetch(url, options);
    let payload = null;
    try {
      payload = await response.json();
    } catch (_) {
      payload = null;
    }
    if (!response.ok) {
      const error = payload && payload.error;
      throw new Error(error ? error.message : `请求失败（HTTP ${response.status}）`);
    }
    return payload;
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  }

  function selectedModelReady() {
    const select = byId("modelSelect");
    const model = state.models.find((item) => item.id === select.value);
    return Boolean(model && model.readiness_status === "READY");
  }

  function hasActiveTask() {
    return Boolean(state.task && activeStatuses.has(state.task.status));
  }

  function updateStartButton() {
    const overPageLimit = Boolean(state.inspect && !state.inspect.within_page_limit);
    byId("startButton").disabled =
      !(state.file && selectedModelReady()) || hasActiveTask() || overPageLimit;
  }

  async function setFile(file) {
    if (!file) return;
    state.file = file;
    state.inspect = null;
    state.inspectToken += 1;
    const token = state.inspectToken;
    byId("fileInfo").textContent = `${file.name} · ${formatBytes(file.size)}`;
    updateStartButton();
    showError("");
    const form = new FormData();
    form.append("file", file);
    try {
      const info = await api("/api/inspect", { method: "POST", body: form });
      if (token !== state.inspectToken) return;
      state.inspect = info;
      byId("fileInfo").textContent = `${file.name} · ${formatBytes(file.size)} · ${info.page_count} 页`;
      if (!info.within_page_limit) {
        showError(`文档共 ${info.page_count} 页，超过 ${info.max_pages} 页上限。`);
      }
    } catch (error) {
      if (token !== state.inspectToken) return;
      showError(error.message);
    } finally {
      if (token === state.inspectToken) updateStartButton();
    }
  }

  function renderModels(payload) {
    state.models = payload.models;
    state.defaultModel = payload.default_model;
    const select = byId("modelSelect");
    const previous = select.value || state.defaultModel;
    select.replaceChildren();
    for (const model of payload.models) {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = model.label;
      select.appendChild(option);
    }
    select.value = payload.models.some((model) => model.id === previous) ? previous : state.defaultModel;
    select.disabled = false;
    updateStartButton();
    const statuses = byId("modelStatuses");
    statuses.replaceChildren();
    for (const model of payload.models) {
      const item = document.createElement("div");
      item.className = `model-status ${model.readiness_status === "READY" ? "ready" : ""}`;
      const dot = document.createElement("i");
      dot.className = "mini-dot";
      const body = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = `${model.readiness_status} · ${model.provider}`;
      const detail = document.createElement("span");
      detail.textContent = model.readiness_detail;
      body.append(title, detail);
      item.append(dot, body);
      statuses.appendChild(item);
    }
  }

  async function loadModels() {
    try {
      renderModels(await api("/api/models"));
    } catch (error) {
      showError(error.message);
    }
  }

  function stopPolling() {
    if (state.pollTimer !== null) {
      window.clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function schedulePoll() {
    stopPolling();
    state.pollTimer = window.setTimeout(pollTask, 700);
  }

  async function pollTask() {
    if (!state.task || !activeStatuses.has(state.task.status)) return;
    try {
      state.task = await api(`/api/tasks/${state.task.id}`);
      renderTask();
      if (activeStatuses.has(state.task.status)) schedulePoll();
      else loadModels();
    } catch (error) {
      showError(error.message);
      stopPolling();
    }
  }

  function statusClass(status) {
    if (status === "SUCCEEDED" || status === "EMPTY") return "success";
    if (status === "NOT_READY") return "warning";
    if (status === "FAILED") return "danger";
    return "";
  }

  function currentPage() {
    if (!state.task || !state.task.pages.length) return null;
    return state.task.pages[state.pageIndex] || null;
  }

  function outputForPage(page) {
    if (!page) return { text: "尚未生成识别文本。", copyable: false };
    if (state.outputTab === "json") {
      return { text: JSON.stringify(page, null, 2), copyable: ["SUCCEEDED", "EMPTY"].includes(page.status) };
    }
    if (page.markdown) return { text: page.markdown, copyable: true };
    if (page.status === "EMPTY") return { text: "本页未识别到文本。", copyable: false };
    if (page.status === "NOT_READY") return { text: "未生成识别文本：所选模型未就绪。", copyable: false };
    if (page.status === "FAILED" || page.status === "CANCELLED") return { text: "本页未完成识别。", copyable: false };
    return { text: "等待模型识别…", copyable: false };
  }

  function renderPageList() {
    const list = byId("pageList");
    list.replaceChildren();
    byId("pageCount").textContent = String(state.task.pages.length);
    state.task.pages.forEach((page, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = `page-item ${index === state.pageIndex ? "active" : ""}`;
      button.dataset.pageIndex = String(index);
      const title = document.createElement("strong");
      title.textContent = `第 ${page.page_number} 页`;
      const status = document.createElement("small");
      status.textContent = statusLabels[page.status] || page.status;
      button.append(title, status);
      button.addEventListener("click", () => {
        state.pageIndex = index;
        renderTask();
      });
      list.appendChild(button);
    });
  }

  function renderPage() {
    const page = currentPage();
    const image = byId("pageImage");
    const placeholder = byId("imagePlaceholder");
    if (page && page.image_url) {
      image.src = page.image_url;
      image.hidden = false;
      placeholder.hidden = true;
    } else {
      image.removeAttribute("src");
      image.hidden = true;
      placeholder.hidden = false;
      placeholder.textContent = state.task && state.task.pages.length ? "页面预览不可用。" : "正在准备页面预览…";
    }
    const output = outputForPage(page);
    byId("outputText").textContent = output.text;
    byId("copyButton").disabled = !output.copyable;
    byId("pageState").textContent = page ? (statusLabels[page.status] || page.status) : "—";
    const warnings = byId("pageWarnings");
    warnings.replaceChildren();
    for (const warning of page ? page.warnings : []) {
      const item = document.createElement("div");
      item.className = "page-warning";
      item.textContent = warning;
      warnings.appendChild(item);
    }
    byId("markdownTab").classList.toggle("active", state.outputTab === "markdown");
    byId("jsonTab").classList.toggle("active", state.outputTab === "json");
    byId("markdownTab").setAttribute("aria-selected", String(state.outputTab === "markdown"));
    byId("jsonTab").setAttribute("aria-selected", String(state.outputTab === "json"));
  }

  function renderTask() {
    const task = state.task;
    if (!task) return;
    byId("emptyState").hidden = true;
    byId("taskView").hidden = false;
    byId("taskName").textContent = task.source_name;
    byId("taskMeta").textContent = `${task.model_label} · ${task.media_type} · 第 ${task.attempt} 次尝试`;
    const badge = byId("statusBadge");
    badge.textContent = task.status;
    badge.className = `status-badge ${statusClass(task.status)}`;
    byId("progressBar").style.width = `${task.progress.percent}%`;
    byId("progressText").textContent = `${phaseLabels[task.progress.phase] || task.progress.phase} · ${task.progress.completed_segments}/${task.progress.total_segments} 段 · ${task.progress.percent}%`;
    const error = byId("taskError");
    error.hidden = !task.error;
    error.textContent = task.error ? `${task.error.code}: ${task.error.message}` : "";
    byId("cancelButton").hidden = !activeStatuses.has(task.status);
    byId("retryButton").hidden = !["FAILED", "CANCELLED", "NOT_READY"].includes(task.status);
    byId("retryButton").disabled = false;
    byId("downloadMarkdown").hidden = !task.result_urls;
    byId("downloadJson").hidden = !task.result_urls;
    if (task.result_urls) {
      byId("downloadMarkdown").href = task.result_urls.markdown;
      byId("downloadJson").href = task.result_urls.json;
    }
    if (task.pages.length) {
      state.pageIndex = Math.max(0, Math.min(state.pageIndex, task.pages.length - 1));
    } else {
      state.pageIndex = 0;
    }
    renderPageList();
    renderPage();
    updateStartButton();
  }

  async function startTask() {
    if (hasActiveTask() || !state.file || !selectedModelReady()) return;
    if (state.inspect && !state.inspect.within_page_limit) return;
    const form = new FormData();
    form.append("file", state.file);
    form.append("model", byId("modelSelect").value);
    form.append("language", byId("languageInput").value);
    form.append("dpi", byId("dpiSelect").value);
    form.append("segment", byId("segmentInput").checked ? "true" : "false");
    byId("startButton").disabled = true;
    showError("");
    try {
      state.task = await api("/api/tasks", { method: "POST", body: form });
      state.pageIndex = 0;
      renderTask();
      if (activeStatuses.has(state.task.status)) schedulePoll();
    } catch (error) {
      showError(error.message);
    } finally {
      updateStartButton();
    }
  }

  async function cancelTask() {
    if (!state.task || !activeStatuses.has(state.task.status)) return;
    try {
      state.task = await api(`/api/tasks/${state.task.id}/cancel`, { method: "POST" });
      renderTask();
      if (activeStatuses.has(state.task.status)) schedulePoll();
    } catch (error) {
      toast(error.message);
    }
  }

  async function retryTask() {
    if (!state.task || activeStatuses.has(state.task.status)) return;
    if (!["FAILED", "CANCELLED", "NOT_READY"].includes(state.task.status)) return;
    const button = byId("retryButton");
    if (button.disabled) return;
    button.disabled = true;
    try {
      state.task = await api(`/api/tasks/${state.task.id}/retry`, { method: "POST" });
      state.pageIndex = 0;
      renderTask();
      schedulePoll();
    } catch (error) {
      button.disabled = false;
      toast(error.message);
    }
  }

  async function copyOutput() {
    const output = outputForPage(currentPage());
    if (!output.copyable) return;
    try {
      await navigator.clipboard.writeText(output.text);
      toast("当前页已复制");
    } catch (_) {
      toast("复制失败，请手动选择文本");
    }
  }

  function bindEvents() {
    const input = byId("fileInput");
    const dropzone = byId("dropzone");
    dropzone.addEventListener("click", () => input.click());
    dropzone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        input.click();
      }
    });
    input.addEventListener("change", () => setFile(input.files[0]));
    for (const eventName of ["dragenter", "dragover"]) {
      dropzone.addEventListener(eventName, (event) => {
        event.preventDefault();
        dropzone.classList.add("dragging");
      });
    }
    for (const eventName of ["dragleave", "drop"]) {
      dropzone.addEventListener(eventName, (event) => {
        event.preventDefault();
        dropzone.classList.remove("dragging");
      });
    }
    dropzone.addEventListener("drop", (event) => {
      if (event.dataTransfer.files.length > 1) {
        showError("一次只能导入一个文件。");
        return;
      }
      setFile(event.dataTransfer.files[0]);
    });
    byId("startButton").addEventListener("click", startTask);
    byId("modelSelect").addEventListener("change", updateStartButton);
    byId("refreshModels").addEventListener("click", loadModels);
    byId("cancelButton").addEventListener("click", cancelTask);
    byId("retryButton").addEventListener("click", retryTask);
    byId("copyButton").addEventListener("click", copyOutput);
    byId("markdownTab").addEventListener("click", () => {
      state.outputTab = "markdown";
      renderPage();
    });
    byId("jsonTab").addEventListener("click", () => {
      state.outputTab = "json";
      renderPage();
    });
  }

  bindEvents();
  loadModels();
})();
