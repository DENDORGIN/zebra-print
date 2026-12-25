 (async () => {
  const loadCatalog = async (language) => {
    try {
      const response = await fetch("/i18n/" + language + ".json", {cache: "no-store"});
      if (!response.ok) return {};
      const value = await response.json();
      return value && typeof value === "object" && !Array.isArray(value) ? value : {};
    } catch (_) {
      return {};
    }
  };
  const english = await loadCatalog("en");
  let messages = {...english, ...await loadCatalog(document.documentElement.lang)};
  const formatMessage = (message, params = {}) => message.replace(/\{([A-Za-z0-9_]+)\}/g,
    (placeholder, name) => Object.hasOwn(params, name) ? String(params[name]) : placeholder);
  const t = (key, params = {}) => formatMessage(messages[key] || english[key] || key, params);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  let profileRevision = document.querySelector('meta[name="printer-revision"]').content;
  const fileInput = document.querySelector("#label-file");
  const dropZone = document.querySelector("#drop-zone");
  const fileCard = document.querySelector("#file-card");
  const removeButton = document.querySelector("#remove-file");
  const printButton = document.querySelector("#print-button");
  const copyCountInput = document.querySelector("#copy-count");
  const queueList = document.querySelector("#queue-items");
  const queueSummary = document.querySelector("#queue-summary");
  const skipUnknownButton = document.querySelector("#skip-unknown");
  const status = document.querySelector("#status");
  const confirmationDialog = document.querySelector("#confirmation-dialog");
  const confirmationTitle = document.querySelector("#confirmation-title");
  const confirmationDescription = document.querySelector("#confirmation-description");
  const confirmationFile = document.querySelector("#confirmation-file");
  const confirmationCancel = document.querySelector("#confirmation-cancel");
  const confirmationAccept = document.querySelector("#confirmation-accept");
  const previewSection = document.querySelector("#preview-section");
  const previewPages = document.querySelector("#preview-pages");
  const pageCount = document.querySelector("#page-count");
  const jobPrinter = document.querySelector("#job-printer");
  const settings = document.querySelector("#printer-settings");
  const settingsToggle = document.querySelector("#settings-toggle");
  const saveButton = settings.querySelector('button[type="submit"]');
  const languageSelect = document.querySelector("#language-select");
  let selectedFile = null;
  let activeJob = null;
  let previewJob = null;
  let queueItems = [];
  let nextQueueItemId = 1;
  let batchId = null;
  let batchState = null;
  let selectionVersion = 0;
  let confirming = false;
  let preparing = false;
  let sending = false;
  let saving = false;
  let uncertain = false;
  let batchPollTimer = null;
  let confirmationResolve = null;
  let confirmationState = null;
  let statusState = {key: "", kind: "", params: {}};
  let buttonState = {key: "file.prepare", params: {}};

  const formatNumber = (value, options = {}) => new Intl.NumberFormat(document.documentElement.lang, options).format(value);
  const sizeText = (size) => size < 1024 * 1024
    ? formatNumber(Math.max(1, Math.round(size / 1024))) + " " + t("size.kib")
    : formatNumber(size / (1024 * 1024), {minimumFractionDigits: 1, maximumFractionDigits: 1}) + " " + t("size.mib");
  const showStatus = (key, kind = "", params = {}) => {
    statusState = {key, kind, params};
    status.textContent = key ? t(key, params) : "";
    status.className = "status " + kind;
  };
  const renderConfirmation = () => {
    if (!confirmationState) return;
    confirmationTitle.textContent = t(confirmationState.titleKey);
    confirmationDescription.textContent = t(confirmationState.descriptionKey);
    confirmationFile.textContent = confirmationState.fileName || "";
    confirmationFile.hidden = !confirmationState.fileName;
    confirmationCancel.textContent = t(confirmationState.cancelKey);
    confirmationAccept.textContent = t(confirmationState.acceptKey);
  };
  const confirmAction = ({titleKey, descriptionKey, fileName, cancelKey, acceptKey}) => {
    if (confirmationResolve) return Promise.resolve(false);
    confirmationState = {titleKey, descriptionKey, fileName, cancelKey, acceptKey};
    renderConfirmation();
    confirmationDialog.returnValue = "";
    const result = new Promise((resolve) => {
      confirmationResolve = resolve;
    });
    confirmationDialog.showModal();
    confirmationCancel.focus();
    return result;
  };
  const buttonText = (key, params = {}) => {
    buttonState = {key, params};
    printButton.firstElementChild.textContent = t(key, params);
  };
  const validCopies = (copies) => Number.isInteger(Number(copies)) && Number(copies) >= 1 && Number(copies) <= 10;
  const isBatchQueue = () => Boolean(batchId) || queueItems.length > 1 || queueItems.some((item) => Number(item.copies) !== 1);
  const isPausedBatch = () => batchId && ["expired", "preparation_failed", "profile_changed"].includes(batchState?.state);
  const validQueue = () => queueItems.length > 0 && queueItems.length <= 10 && queueItems.every((item) => validCopies(item.copies));
  const queueCounts = () => {
    const copies = queueItems.every((item) => validCopies(item.copies))
      ? queueItems.reduce((sum, item) => sum + Number(item.copies), 0)
      : "—";
    const pdfItems = queueItems.filter((item) => item.type === "pdf" || item.file?.name.toLowerCase().endsWith(".pdf"));
    const pdfKnown = pdfItems.every((item) => Number.isInteger(item.job?.pages || item.pages));
    const pdfLabels = !pdfItems.length ? 0 : pdfKnown ? pdfItems.reduce((sum, item) => {
      const pages = item.job?.pages || item.pages;
      return sum + pages * (validCopies(item.copies) ? Number(item.copies) : 0);
    }, 0) : "—";
    const zplFiles = queueItems.filter((item) => item.type === "zpl"
      || item.file?.name.toLowerCase().endsWith(".zpl")).length;
    return {
      files: formatNumber(queueItems.length),
      copies: typeof copies === "number" ? formatNumber(copies) : copies,
      pdfLabels: typeof pdfLabels === "number" ? formatNumber(pdfLabels) : pdfLabels,
      zplFiles: formatNumber(zplFiles),
    };
  };
  const updateQueueSummary = () => {
    queueSummary.hidden = queueItems.length === 0;
    queueSummary.textContent = queueItems.length ? t("queue.summary", queueCounts()) : "";
  };
  const queueStateKey = (item) => ({
    selected: "queue.state_selected", prepared: "queue.state_prepared", queued: "queue.state_queued",
    sending: "status.sending", sent: "queue.state_sent", skipped: "queue.state_skipped", unknown: "queue.state_unknown",
  }[item.serverState || item.state] || "queue.state_selected");
  const updateSingleCard = () => {
    const item = queueItems.length === 1 ? queueItems[0] : null;
    fileCard.hidden = !item;
    if (!item) return;
    const file = item.file;
    document.querySelector("#file-name").textContent = file?.name || t("queue.item_after_reload", {number: 1});
    document.querySelector("#file-size").textContent = file ? sizeText(file.size) : "";
    document.querySelector("#file-type").textContent = (item.type || file?.name.split(".").pop() || "").toUpperCase();
    copyCountInput.value = String(item.copies);
    copyCountInput.disabled = Boolean(batchId) || sending || preparing;
    removeButton.disabled = sending || Boolean(batchId);
  };
  const renderQueue = () => {
    updateSingleCard();
    queueList.hidden = queueItems.length < 2;
    queueList.replaceChildren();
    if (queueItems.length > 1) {
      queueItems.forEach((item, index) => {
        const row = document.createElement("li");
        row.className = "queue-row";
        const details = document.createElement("div");
        details.className = "queue-item-details";
        const title = document.createElement("strong");
        title.textContent = item.file?.name || t("queue.item_after_reload", {number: index + 1});
        const meta = document.createElement("span");
        const type = (item.type || item.file?.name.split(".").pop() || "").toUpperCase();
        const pages = item.pages ? t("queue.pages", {pages: formatNumber(item.pages)}) : "";
        meta.textContent = [type, item.file ? sizeText(item.file.size) : "", pages].filter(Boolean).join(" · ");
        const state = document.createElement("span");
        state.className = "queue-state";
        state.textContent = t(queueStateKey(item));
        details.appendChild(title);
        details.appendChild(meta);
        if (item.job?.printer && item.type === "pdf" && batchState?.state !== "sent") {
          const previewButton = document.createElement("button");
          previewButton.type = "button";
          previewButton.className = "queue-preview-button secondary-button";
          previewButton.textContent = t("queue.preview", {number: index + 1});
          previewButton.addEventListener("click", () => {
            renderPreview(item.job);
            previewSection.scrollIntoView?.({block: "start"});
          });
          details.appendChild(previewButton);
        }
        row.appendChild(details);
        const controls = document.createElement("div");
        controls.className = "queue-controls";
        const copyLabel = document.createElement("label");
        copyLabel.className = "copy-control";
        copyLabel.textContent = t("queue.copies");
        const copies = document.createElement("input");
        copies.className = "queue-copies";
        copies.type = "number";
        copies.min = "1";
        copies.max = "10";
        copies.step = "1";
        copies.value = String(item.copies);
        copies.disabled = Boolean(batchId) || sending || preparing;
        copies.setAttribute("aria-label", t("queue.copies") + " " + (index + 1));
        copies.addEventListener("input", () => {
          item.copies = copies.value;
          updateQueueSummary();
          refreshControls();
        });
        copyLabel.appendChild(copies);
        controls.appendChild(copyLabel);
        const controlButton = (action, text, label, disabled, callback) => {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "icon-button";
          button.textContent = text;
          button.setAttribute("aria-label", label);
          button.disabled = disabled;
          button.addEventListener("click", callback);
          button.setAttribute("data-queue-action", action + "-" + item.id);
          controls.appendChild(button);
        };
        const locked = Boolean(batchId) || sending || preparing;
        controlButton("up", "↑", t("queue.move_up", {number: index + 1}), locked || index === 0, () => moveQueueItem(index, -1));
        controlButton("down", "↓", t("queue.move_down", {number: index + 1}), locked || index === queueItems.length - 1, () => moveQueueItem(index, 1));
        controlButton("remove", "×", t("queue.remove", {number: index + 1}), locked, () => removeQueueItem(index));
        row.appendChild(controls);
        row.appendChild(state);
        queueList.appendChild(row);
      });
    }
    updateQueueSummary();
  };
  const syncBatch = (payload) => {
    batchState = payload;
    if (payload && Array.isArray(payload.items)) {
      queueItems = payload.items.map((item, index) => ({
        id: queueItems[index]?.id || nextQueueItemId++,
        file: queueItems[index]?.file || null,
        job: queueItems[index]?.job?.id === item.job_id
          ? queueItems[index].job
          : {id: item.job_id, type: item.type, pages: item.pages},
        replacementOldJob: queueItems[index]?.replacementOldJob || null,
        type: item.type, pages: item.pages, copies: item.copies, serverState: item.state,
      }));
      selectedFile = queueItems[0]?.file || null;
    }
    if (payload?.state === "sent") {
      previewJob = null;
      previewPages.replaceChildren();
      previewSection.hidden = true;
    }
    renderQueue();
    refreshControls();
  };
  const applyTranslations = () => {
    for (const element of document.querySelectorAll("[data-i18n]")) {
      element.textContent = t(element.getAttribute("data-i18n"));
    }
    for (const element of document.querySelectorAll("[data-i18n-aria-label]")) {
      element.setAttribute("aria-label", t(element.getAttribute("data-i18n-aria-label")));
    }
    for (const element of document.querySelectorAll("[data-i18n-placeholder]")) {
      element.setAttribute("placeholder", t(element.getAttribute("data-i18n-placeholder")));
    }
    const configured = document.querySelector("#connection-dot").getAttribute("data-configured") === "true";
    document.querySelector("#connection-dot").setAttribute(
      "aria-label", t(configured ? "printer.configured" : "printer.unconfigured"),
    );
  };
  const showError = (error) => showStatus(
    error.errorCode || "error.request_not_completed", "error", error.errorParams || {},
  );
  const refreshControls = () => {
    const batchSending = batchState?.state === "sending";
    const pending = batchState?.items?.some((item) => item.sent + item.skipped < item.copies && !item.unknown) || false;
    const canReplace = !isPausedBatch() || queueItems.every((item, index) => {
      const progress = batchState?.items?.[index];
      return !progress || progress.sent + progress.skipped >= progress.copies || progress.unknown || Boolean(item.file);
    });
    if (batchId && batchState?.state === "recovering") {
      buttonText("button.check_queue");
      printButton.disabled = confirming || preparing || sending || saving || uncertain;
    } else if (batchId) {
      if (batchState?.state === "sent") buttonText("button.done");
      else if (batchSending) buttonText("button.check_queue");
      else if (isPausedBatch()) buttonText("button.reprepare_queue");
      else if (batchState?.state === "connection_failed" || batchState?.state === "printer_busy") buttonText("button.retry_queue");
      else buttonText("button.print_queue");
      printButton.disabled = confirming || preparing || sending || saving || uncertain
        || !validQueue() || !canReplace || (batchState?.state === "sent")
        || (batchState?.state === "unknown") || (!isPausedBatch() && !pending && batchState?.state !== "ready");
    } else if (isBatchQueue()) {
      const ready = queueItems.every((item) => item.job?.id);
      buttonText(ready ? "button.print_queue" : "button.prepare_queue");
      printButton.disabled = !validQueue() || confirming || preparing || sending || saving || uncertain;
    } else {
      buttonText(activeJob ? "button.print" : "file.prepare");
      printButton.disabled = !selectedFile || confirming || preparing || sending || saving || uncertain || !validQueue();
    }
    fileInput.disabled = sending || preparing || confirming || saving || batchSending || batchState?.state === "recovering";
    removeButton.disabled = sending || Boolean(batchId);
    skipUnknownButton.hidden = !(batchId && batchState?.state === "unknown");
    skipUnknownButton.disabled = sending || confirming || saving;
    saveButton.disabled = saving || sending || preparing;
  };
  const jobPath = (job) => "/jobs/" + encodeURIComponent(job.id);
  const postJson = async (path, body) => {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    return readResponse(response);
  };
  const getBatch = async (id) => {
    const response = await fetch("/batches/" + encodeURIComponent(id), {cache: "no-store"});
    return readResponse(response);
  };
  const readResponse = async (response) => {
    let payload;
    try {
      payload = await response.json();
    } catch (_) {
      payload = {};
    }
    if (!response.ok) {
      const error = new Error(payload.error || t("error.request_not_completed"));
      error.state = payload.state;
      error.printer = payload.printer;
      error.batch = payload.batch;
      error.errorCode = payload.error_code;
      error.errorParams = payload.error_params || {};
      throw error;
    }
    return payload;
  };
  const discard = (job) => {
    if (job) postJson(jobPath(job) + "/discard", {}).catch(() => {
      // The server also removes abandoned jobs when their lifetime expires.
    });
  };
  const discardBatch = (id = batchId) => {
    if (id && batchState?.state !== "sent" && batchState?.state !== "sending") {
      postJson("/batches/" + encodeURIComponent(id) + "/discard", {}).catch(() => {});
    }
  };
  const clearJob = () => {
    selectionVersion += 1;
    discard(activeJob);
    activeJob = null;
    previewJob = null;
    previewPages.replaceChildren();
    previewSection.hidden = true;
    buttonText("file.prepare");
  };
  const clearQueue = () => {
    if (confirming && confirmationResolve) confirmationDialog.close("cancel");
    selectionVersion += 1;
    if (batchId) discardBatch();
    else queueItems.forEach((item) => discard(item.job));
    queueItems = [];
    selectedFile = null;
    activeJob = null;
    previewJob = null;
    batchId = null;
    batchState = null;
    try { globalThis.sessionStorage?.removeItem("zebra-print.batch"); } catch (_) {}
    previewPages.replaceChildren();
    previewSection.hidden = true;
    renderQueue();
  };
  const setFile = (file) => {
    clearQueue();
    uncertain = false;
    if (file) appendFiles([file]);
    else showStatus("");
  };
  const appendFiles = (files) => {
    if (batchState?.state === "sent") clearQueue();
    if (batchId && !isPausedBatch()) {
      showStatus("queue.unavailable", "error");
      fileInput.value = "";
      return;
    }
    let errorKey = "";
    const pendingReplacement = isPausedBatch()
      ? queueItems.map((item, index) => ({item, index, progress: batchState.items[index]}))
        .filter(({item, progress}) => progress && progress.sent + progress.skipped < progress.copies
          && !progress.unknown && !item.file)
      : [];
    for (const file of files) {
      const extension = file.name.split(".").pop().toLowerCase();
      if (!/\.(pdf|zpl)$/i.test(file.name)) {
        errorKey = "status.invalid_file";
        continue;
      }
      if (file.size > 20 * 1024 * 1024) {
        errorKey = "status.file_too_large";
        continue;
      }
      if (pendingReplacement.length) {
        const replacement = pendingReplacement.shift();
        replacement.item.file = file;
        replacement.item.type = extension;
        replacement.item.job = null;
        replacement.item.serverState = "selected";
      } else if (isPausedBatch()) {
        errorKey = "queue.unavailable";
      } else if (queueItems.length >= 10) {
        errorKey = "error.batch_invalid";
      } else {
        queueItems.push({id: nextQueueItemId++, file, copies: 1, job: null, type: extension, state: "selected"});
      }
    }
    selectedFile = queueItems.length === 1 ? queueItems[0].file : queueItems[0]?.file || null;
    if (queueItems.length === 1 && queueItems[0].type === "zpl") showStatus("status.zpl_ready");
    else if (errorKey) showStatus(errorKey, "error");
    else showStatus("");
    fileInput.value = "";
    renderQueue();
    refreshControls();
  };
  const moveQueueItem = (index, direction) => {
    const target = index + direction;
    if (target < 0 || target >= queueItems.length || batchId || preparing) return;
    [queueItems[index], queueItems[target]] = [queueItems[target], queueItems[index]];
    renderQueue();
    queueList.querySelector?.(`[data-queue-action="${direction < 0 ? "down" : "up"}-${queueItems[target].id}"]`)?.focus();
  };
  const removeQueueItem = (index) => {
    if (batchId || preparing || index < 0 || index >= queueItems.length) return;
    const removed = queueItems[index];
    discard(removed.job);
    if (previewJob?.id === removed.job?.id) {
      previewJob = null;
      previewPages.replaceChildren();
      previewSection.hidden = true;
    }
    queueItems.splice(index, 1);
    selectedFile = queueItems[0]?.file || null;
    activeJob = queueItems.length === 1 ? queueItems[0].job : null;
    if (!previewJob && !activeJob) {
      previewPages.replaceChildren();
      previewSection.hidden = true;
    }
    renderQueue();
    refreshControls();
    showStatus("");
  };
  const applyPrinter = (printer) => {
    profileRevision = printer.revision;
    document.querySelector("#printer-label").textContent = printer.name;
    document.querySelector("#printer-address").textContent = printer.host;
    const connectionDot = document.querySelector("#connection-dot");
    connectionDot.classList.remove("offline");
    connectionDot.setAttribute("data-configured", "true");
    connectionDot.setAttribute("aria-label", t("printer.configured"));
    for (const field of ["name", "host", "port", "dpi"]) {
      settings.elements.namedItem(field).value = String(printer[field]);
    }
  };
  const showProfileChange = (error) => {
    selectionVersion += 1;
    discard(activeJob);
    activeJob = null;
    if (queueItems[0]) {
      queueItems[0].job = null;
      queueItems[0].state = "selected";
    }
    previewJob = null;
    previewPages.replaceChildren();
    previewSection.hidden = true;
    renderQueue();
    if (error.printer) applyPrinter(error.printer);
    showError(error);
  };

  confirmationCancel.addEventListener("click", () => confirmationDialog.close("cancel"));
  confirmationAccept.addEventListener("click", () => confirmationDialog.close("accept"));
  confirmationDialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    if (event.shiftKey && document.activeElement === confirmationCancel) {
      event.preventDefault();
      confirmationAccept.focus();
    } else if (!event.shiftKey && document.activeElement === confirmationAccept) {
      event.preventDefault();
      confirmationCancel.focus();
    }
  });
  confirmationDialog.addEventListener("close", () => {
    if (confirmationResolve) {
      const resolve = confirmationResolve;
      confirmationResolve = null;
      resolve(confirmationDialog.returnValue === "accept");
    }
    queueMicrotask(() => (printButton.disabled ? fileInput : printButton).focus());
  });

  fileInput.addEventListener("change", () => {
    if (sending) return;
    const files = Array.from(fileInput.files || []);
    if (!files.length) return;
    if (confirming) {
      if (queueItems.length === 1 && files.length === 1 && !batchId) setFile(files[0]);
      else {
        if (confirmationResolve) confirmationDialog.close("cancel");
        selectionVersion += 1;
        appendFiles(files);
      }
    } else if (preparing) {
      if (queueItems.length === 1 && files.length === 1 && !batchId) setFile(files[0]);
      else {
        selectionVersion += 1;
        appendFiles(files);
      }
    } else appendFiles(files);
  });
  copyCountInput.addEventListener("input", () => {
    if (queueItems.length !== 1 || batchId) return;
    queueItems[0].copies = copyCountInput.value;
    updateQueueSummary();
    refreshControls();
  });
  removeButton.addEventListener("click", () => {
    if (sending || batchId) return;
    fileInput.value = "";
    clearQueue();
    showStatus("");
    refreshControls();
  });
  for (const eventName of ["dragenter", "dragover"]) {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      if (!sending && !preparing && !confirming) dropZone.classList.add("dragging");
    });
  }
  for (const eventName of ["dragleave", "drop"]) {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.remove("dragging");
    });
  }
  dropZone.addEventListener("drop", (event) => {
    if (sending || preparing || confirming) return;
    fileInput.value = "";
    appendFiles(Array.from(event.dataTransfer.files || []));
  });
  settingsToggle.addEventListener("click", () => {
    const expanded = settingsToggle.getAttribute("aria-expanded") === "true";
    settingsToggle.setAttribute("aria-expanded", String(!expanded));
    settings.hidden = expanded;
  });
  settings.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (saving || sending) return;
    saving = true;
    refreshControls();
    const values = new FormData(settings);
    try {
      const saved = await postJson("/settings/printer", {
        name: values.get("name"),
        host: values.get("host"),
        port: Number(values.get("port")),
        dpi: Number(values.get("dpi")),
      });
      const changed = saved.printer.revision !== profileRevision;
      if (changed && !batchId) {
        selectionVersion += 1;
        queueItems.forEach((item) => discard(item.job));
        queueItems.forEach((item) => {
          item.job = null;
          item.state = "selected";
        });
        activeJob = null;
        previewJob = null;
        previewPages.replaceChildren();
        previewSection.hidden = true;
        renderQueue();
      }
      applyPrinter(saved.printer);
      showStatus(changed && selectedFile
        ? "status.profile_saved_prepare"
        : "status.profile_saved", "success", {dpi: formatNumber(saved.printer.dpi)});
    } catch (error) {
      showError(error);
    } finally {
      saving = false;
      refreshControls();
    }
  });

  const renderPreview = (job) => {
    previewJob = job;
    const {printer} = job;
    jobPrinter.textContent = t("preview.printer", {
      name: printer.name, host: printer.host, port: printer.port,
    });
    if (job.type === "pdf") {
      previewPages.replaceChildren(...Array.from({ length: job.pages }, (_, index) => {
        const image = document.createElement("img");
        image.src = jobPath(job) + "/preview/" + (index + 1);
        image.alt = t("preview.image_alt", {number: formatNumber(index + 1)});
        return image;
      }));
      pageCount.textContent = t("preview.dimensions", {
        pages: formatNumber(job.pages),
        width: formatNumber(job.width_dots),
        height: formatNumber(job.height_dots),
        dpi: formatNumber(job.dpi),
      });
    } else {
      pageCount.textContent = t("preview.ready_zpl");
    }
    previewSection.hidden = false;
  };
  const showPrepared = (job, updateStatus = true) => {
    activeJob = job;
    const item = queueItems.find((candidate) => candidate.file === selectedFile);
    if (item) {
      item.job = job;
      item.type = job.type;
      item.pages = job.pages;
      item.state = "prepared";
    }
    renderPreview(job);
    renderQueue();
    buttonText(job.pages > 1 ? "button.print_pages" : "button.print", {count: formatNumber(job.pages)});
    if (updateStatus) showStatus(job.type === "zpl" ? "status.confirm_zpl" : "status.confirm_pdf");
  };
  const prepare = async () => {
    const file = selectedFile;
    const version = selectionVersion;
    const revision = profileRevision;
    if (!file) return;
    if (file.name.toLowerCase().endsWith(".zpl")) {
      confirming = true;
      refreshControls();
      let accepted;
      try {
        accepted = await confirmAction({
          titleKey: "modal.zpl_title",
          descriptionKey: "modal.zpl_description",
          fileName: file.name,
          cancelKey: "modal.cancel",
          acceptKey: "modal.prepare",
        });
      } finally {
        confirming = false;
        refreshControls();
      }
      if (!accepted || file !== selectedFile || version !== selectionVersion || revision !== profileRevision) return;
    }
    preparing = true;
    refreshControls();
    buttonText("button.preparing");
    showStatus("status.preparing");
    try {
      const response = await fetch("/jobs", {
        method: "POST",
        headers: {
          "X-CSRF-Token": csrf,
          "X-Filename": encodeURIComponent(file.name),
          "X-Printer-Revision": revision,
          "Content-Type": "application/octet-stream",
        },
        body: file,
        cache: "no-store",
      });
      const job = await readResponse(response);
      if (version === selectionVersion && job.printer.revision === profileRevision) {
        showPrepared(job);
      } else {
        discard(job);
      }
    } catch (error) {
      if (version !== selectionVersion) return;
      if (error.state === "profile_changed") {
        showProfileChange(error);
      } else {
        buttonText("file.prepare");
        showError(error);
      }
    } finally {
      preparing = false;
      refreshControls();
    }
  };
  const prepareQueue = async () => {
    const targets = isPausedBatch()
      ? queueItems.map((item, index) => ({item, index, progress: batchState.items[index]}))
        .filter(({progress}) => progress && progress.sent + progress.skipped < progress.copies && !progress.unknown)
      : queueItems.map((item, index) => ({item, index})).filter(({item}) => !item.job?.id);
    if (!targets.length || targets.some(({item}) => !item.file)) {
      showStatus("queue.unavailable", "error");
      return;
    }
    preparing = true;
    const version = selectionVersion;
    refreshControls();
    showStatus("status.preparing");
    const revision = profileRevision;
    const replacements = [];
    try {
      for (const {item, index} of targets) {
        if (version !== selectionVersion) return;
        if (
          isPausedBatch()
          && item.replacementOldJob
          && item.job?.printer?.revision === profileRevision
        ) {
          replacements.push({index, job_id: item.job.id});
          continue;
        }
        if (item.file.name.toLowerCase().endsWith(".zpl")) {
          confirming = true;
          refreshControls();
          let accepted;
          try {
            accepted = await confirmAction({
              titleKey: "modal.zpl_title", descriptionKey: "modal.zpl_description", fileName: item.file.name,
              cancelKey: "modal.cancel", acceptKey: "modal.prepare",
            });
          } finally {
            confirming = false;
            refreshControls();
          }
          if (!accepted) return;
        }
        const oldJob = isPausedBatch() ? item.replacementOldJob || item.job : null;
        if (isPausedBatch() && item.replacementOldJob && item.job?.id !== item.replacementOldJob.id) {
          discard(item.job);
        }
        const response = await fetch("/jobs", {
          method: "POST",
          headers: {
            "X-CSRF-Token": csrf,
            "X-Filename": encodeURIComponent(item.file.name),
            "X-Printer-Revision": revision,
            "Content-Type": "application/octet-stream",
          },
          body: item.file,
          cache: "no-store",
        });
        const job = await readResponse(response);
        if (version !== selectionVersion) {
          discard(job);
          return;
        }
        if (revision !== profileRevision || job.printer.revision !== profileRevision) {
          discard(job);
          const error = new Error(t("error.profile_changed"));
          error.errorCode = "error.profile_changed";
          showStatus(error.errorCode, "error");
          return;
        }
        if (oldJob) item.replacementOldJob = oldJob;
        item.job = job;
        item.type = job.type;
        item.pages = job.pages;
        item.state = "prepared";
        item.serverState = "prepared";
        if (isPausedBatch()) replacements.push({index, job_id: job.id});
        if (queueItems.length === 1 && job.type === "pdf") renderPreview(job);
        renderQueue();
      }
      if (isPausedBatch()) {
        const result = await postJson("/batches/" + encodeURIComponent(batchId) + "/replace", {items: replacements});
        result.items.forEach((_, index) => {
          if (queueItems[index]) queueItems[index].replacementOldJob = null;
        });
        syncBatch(result);
        showStatus("status.queue_reprepared", "success");
      } else {
        showStatus("status.queue_prepared", "success");
      }
    } catch (error) {
      if (error.state === "profile_changed") {
        if (error.printer) applyPrinter(error.printer);
        if (batchId) {
          try { syncBatch(await getBatch(batchId)); } catch (_) {}
        }
      }
      showError(error);
    } finally {
      preparing = false;
      refreshControls();
    }
  };
  const pollBatch = async () => {
    if (!batchId) return;
    try {
      syncBatch(await getBatch(batchId));
      if (batchState.state === "sent") showStatus("status.queue_sent", "success", batchCounts());
      else if (batchState.state === "unknown") showStatus("status.unknown", "error");
      else if (batchState.state === "profile_changed") showStatus("error.profile_changed", "error");
      else if (batchState.state === "sending") showStatus("status.sending");
      else if (batchState.state === "connection_failed" || batchState.state === "printer_busy") {
        showStatus(batchState.state === "connection_failed" ? "error.connection_failed" : "error.printer_busy", "error");
      }
    } catch (error) {
      if (error.state === "expired" || error.errorCode === "error.batch_not_found") resetUnavailableBatch();
      else {
        batchState = {...batchState, id: batchId, state: "recovering"};
        showStatus("queue.unavailable", "error");
        refreshControls();
      }
    }
  };
  const batchCounts = (payload = batchState) => ({
    sent: formatNumber(payload?.sent_copies || 0),
    total: formatNumber(payload?.total_copies || 0),
  });
  const scheduleBatchProgress = () => {
    if (!sending || !batchId) return;
    batchPollTimer = setTimeout(async () => {
      if (!sending) return;
      try {
        const progress = await getBatch(batchId);
        if (!sending) return;
        syncBatch(progress);
        if (progress.state === "sending") {
          showStatus("status.queue_progress", "", batchCounts(progress));
          scheduleBatchProgress();
        }
      } catch (_) {}
    }, 500);
  };
  const storeBatchId = (id) => {
    try { globalThis.sessionStorage?.setItem("zebra-print.batch", id); } catch (_) {}
  };
  const createBatchId = () => {
    const id = globalThis.crypto?.randomUUID?.();
    if (!id) {
      const error = new Error(t("error.request_not_completed"));
      error.errorCode = "error.request_not_completed";
      throw error;
    }
    return id;
  };
  const resetUnavailableBatch = (showStatusMessage = true) => {
    batchId = null;
    batchState = null;
    try { globalThis.sessionStorage?.removeItem("zebra-print.batch"); } catch (_) {}
    if (queueItems.length && queueItems.every((item) => item.file)) {
      queueItems.forEach((item) => {
        discard(item.job);
        item.job = null;
        item.replacementOldJob = null;
        item.serverState = null;
        item.state = "selected";
      });
    } else {
      queueItems = [];
    }
    selectedFile = queueItems[0]?.file || null;
    activeJob = null;
    previewJob = null;
    previewPages.replaceChildren();
    previewSection.hidden = true;
    renderQueue();
    refreshControls();
    if (showStatusMessage) showStatus("queue.unavailable", "error");
  };
  const startBatch = async (skipUnknown = false) => {
    if (!batchId || sending) return;
    if (batchState?.state === "sending") {
      await pollBatch();
      return;
    }
    const attempt = (batchState?.attempt || 0) + 1;
    sending = true;
    refreshControls();
    buttonText("button.transferring");
    showStatus("status.connecting");
    scheduleBatchProgress();
    try {
      const result = await postJson("/batches/" + encodeURIComponent(batchId) + "/start", {
        attempt, ...(skipUnknown ? {skip_unknown: true} : {}),
      });
      syncBatch(result);
      if (result.state === "sent") showStatus("status.queue_sent", "success", batchCounts());
      else if (result.state === "sending") showStatus("status.sending");
    } catch (error) {
      if (error.batch) syncBatch(error.batch);
      if (error.state === "expired" && error.batch) {
        showStatus("error.job_expired", "error");
      } else if (error.state === "expired" || error.errorCode === "error.batch_not_found") {
        resetUnavailableBatch();
      } else if (error.state === "profile_changed") {
        if (error.printer) applyPrinter(error.printer);
        try {
          syncBatch(await getBatch(batchId));
        } catch (lookupError) {
          if (lookupError.errorCode === "error.batch_not_found") resetUnavailableBatch();
          else {
            batchState = {...batchState, id: batchId, state: "recovering"};
            showStatus("queue.unavailable", "error");
            refreshControls();
          }
        }
      } else if (!error.state && batchId) {
        try {
          syncBatch(await getBatch(batchId));
          showStatus(batchState.state === "sending" ? "status.sending" : "status.queue_recovered", "error");
        } catch (lookupError) {
          if (lookupError.errorCode === "error.batch_not_found") resetUnavailableBatch();
          else {
            batchState = {...batchState, id: batchId, state: "recovering"};
            showStatus("queue.unavailable", "error");
            refreshControls();
          }
        }
      } else showError(error);
    } finally {
      if (batchPollTimer !== null) clearTimeout(batchPollTimer);
      batchPollTimer = null;
      sending = false;
      refreshControls();
    }
  };
  const confirmQueue = async () => {
    if (!validQueue() || !queueItems.every((item) => item.job?.id)) {
      showStatus("queue.not_ready", "error");
      return;
    }
    const hasZpl = queueItems.some((item) => item.type === "zpl");
    const preparedPrinter = queueItems.find((item) => item.job?.printer)?.job.printer;
    const profileDetails = t("queue.confirm_profile", {
      name: preparedPrinter?.name || document.querySelector("#printer-label").textContent,
      host: preparedPrinter?.host || document.querySelector("#printer-address").textContent,
      port: preparedPrinter?.port || settings.elements.namedItem("port").value,
      dpi: preparedPrinter?.dpi || settings.elements.namedItem("dpi").value,
    });
    confirming = true;
    refreshControls();
    let accepted = false;
    try {
      accepted = await confirmAction({
        titleKey: "queue.confirm_title",
        descriptionKey: hasZpl ? "queue.confirm_zpl" : "queue.confirm_description",
        fileName: t("queue.summary", queueCounts()) + " · " + profileDetails,
        cancelKey: "modal.cancel",
        acceptKey: "modal.print",
      });
    } finally {
      confirming = false;
      refreshControls();
    }
    if (!accepted) return;
    try {
      if (!batchId) {
        batchId = createBatchId();
        storeBatchId(batchId);
        const batch = await postJson("/batches", {
          id: batchId,
          items: queueItems.map((item) => ({job_id: item.job.id, copies: Number(item.copies)})),
        });
        syncBatch(batch);
      }
      await startBatch();
    } catch (error) {
      if (batchId) {
        try {
          syncBatch(await getBatch(batchId));
          showStatus("status.queue_recovered");
          return;
        } catch (lookupError) {
          if (lookupError.errorCode === "error.batch_not_found") {
            if (error.state === "profile_changed" || error.errorCode === "error.job_not_found") {
              resetUnavailableBatch(false);
            } else {
              batchId = null;
              batchState = null;
              try { globalThis.sessionStorage?.removeItem("zebra-print.batch"); } catch (_) {}
            }
          } else {
            batchState = {...batchState, id: batchId, state: "recovering"};
            showStatus("queue.unavailable", "error");
            refreshControls();
            return;
          }
        }
      }
      if (error.state === "profile_changed" && error.printer) applyPrinter(error.printer);
      if (error.errorCode === "error.job_not_found") showStatus("queue.unavailable", "error");
      else showError(error);
    }
  };
  const skipUnknown = async () => {
    if (!batchId || batchState?.state !== "unknown" || confirming || sending) return;
    confirming = true;
    refreshControls();
    let accepted = false;
    try {
      accepted = await confirmAction({
        titleKey: "queue.skip_title", descriptionKey: "queue.skip_confirmation",
        fileName: t("queue.summary", queueCounts()), cancelKey: "modal.cancel", acceptKey: "queue.skip_unknown",
      });
    } finally {
      confirming = false;
      refreshControls();
    }
    if (accepted) await startBatch(true);
  };
  const handleQueueAction = async () => {
    if (confirming || preparing || sending || saving || uncertain) return;
    if (batchId && batchState?.state === "recovering") {
      await pollBatch();
      return;
    }
    if (!validQueue()) return;
    if (batchId) {
      if (batchState?.state === "sending") await pollBatch();
      else if (batchState?.state === "unknown") return;
      else if (isPausedBatch()) await prepareQueue();
      else if (batchState?.state === "connection_failed" || batchState?.state === "printer_busy") await startBatch();
      else if (batchState?.state === "ready") await confirmQueue();
      return;
    }
    if (!queueItems.every((item) => item.job?.id)) await prepareQueue();
    else await confirmQueue();
  };
  const restoreBatch = async () => {
    let savedId = null;
    try { savedId = globalThis.sessionStorage?.getItem("zebra-print.batch"); } catch (_) {}
    if (!savedId) return;
    batchId = savedId;
    try {
      syncBatch(await getBatch(batchId));
      if (batchState.state === "sent") showStatus("status.queue_sent", "success", batchCounts());
      else if (batchState.state === "unknown") showStatus("status.unknown", "error");
      else showStatus("status.queue_recovered");
    } catch (error) {
      if (error.errorCode === "error.batch_not_found" || error.state === "expired") {
        resetUnavailableBatch();
      } else {
        batchState = {id: batchId, state: "recovering", attempt: 0, items: []};
        queueItems = [];
        selectedFile = null;
        renderQueue();
        refreshControls();
        showStatus("queue.unavailable", "error");
      }
    }
  };
  const print = async () => {
    sending = true;
    refreshControls();
    buttonText("button.transferring");
    showStatus("status.connecting");
    try {
      const result = await postJson(jobPath(activeJob) + "/print", {});
      if (result.state === "sent") {
        activeJob = null;
        fileInput.value = "";
        setFile(null);
        buttonText("button.done");
        showStatus("status.sent", "success");
      } else {
        uncertain = true;
        buttonText("button.sending");
        showStatus("status.sending");
      }
    } catch (error) {
      if (error.state === "profile_changed") {
        showProfileChange(error);
      } else if (error.state === "connection_failed" || error.state === "printer_busy") {
        showError(error);
        buttonText("button.retry");
      } else if (error.state === "preparation_failed" || error.state === "expired") {
        clearJob();
        showStatus("status.job_unavailable", "error");
      } else {
        uncertain = true;
        showStatus("status.unknown", "error");
        buttonText("button.check_printer");
      }
    } finally {
      sending = false;
      refreshControls();
    }
  };

  printButton.addEventListener("click", async () => {
    if (isBatchQueue()) {
      await handleQueueAction();
      return;
    }
    if (!selectedFile || confirming || preparing || sending || saving || uncertain) return;
    if (activeJob) await print();
    else await prepare();
  });
  skipUnknownButton.addEventListener("click", skipUnknown);

  languageSelect.addEventListener("change", async () => {
    const previous = languageSelect.value;
    languageSelect.disabled = true;
    try {
      const selected = previous === "browser" ? null : previous;
      const preference = await postJson("/settings/language", {language: selected});
      messages = {...english, ...await loadCatalog(preference.language)};
      document.documentElement.lang = preference.language;
      languageSelect.value = preference.manual ? preference.language : "browser";
      applyTranslations();
      if (selectedFile) document.querySelector("#file-size").textContent = sizeText(selectedFile.size);
      if (previewJob) renderPreview(previewJob);
      renderQueue();
      renderConfirmation();
      buttonText(buttonState.key, buttonState.params);
      showStatus(statusState.key, statusState.kind, statusState.params);
    } catch (error) {
      languageSelect.value = previous;
      showError(error);
    } finally {
      languageSelect.disabled = false;
    }
  });

  applyTranslations();
  buttonText(buttonState.key, buttonState.params);
  renderQueue();
  refreshControls();
  restoreBatch();
})();
