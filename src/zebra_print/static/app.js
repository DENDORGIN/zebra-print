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
  const discardBatchButton = document.querySelector("#discard-batch");
  const status = document.querySelector("#status");
  const confirmationDialog = document.querySelector("#confirmation-dialog");
  const confirmationTitle = document.querySelector("#confirmation-title");
  const confirmationDescription = document.querySelector("#confirmation-description");
  const confirmationDetails = document.querySelector("#confirmation-details");
  const confirmationFile = document.querySelector("#confirmation-file");
  const confirmationCancel = document.querySelector("#confirmation-cancel");
  const confirmationAccept = document.querySelector("#confirmation-accept");
  const previewSection = document.querySelector("#preview-section");
  const previewPages = document.querySelector("#preview-pages");
  const pageCount = document.querySelector("#page-count");
  const jobPrinter = document.querySelector("#job-printer");
  const readyTab = document.querySelector("#ready-tab");
  const templatesTab = document.querySelector("#templates-tab");
  const readyPanel = document.querySelector("#ready-panel");
  const templatesPanel = document.querySelector("#templates-panel");
  const readyTemplateSelect = document.querySelector("#ready-template-select");
  const readyTemplateAdd = document.querySelector("#ready-template-add");
  const readyTemplateStatus = document.querySelector("#ready-template-status");
  const librarySelect = document.querySelector("#library-select");
  const templateNameInput = document.querySelector("#template-name");
  const editorMediaSelect = document.querySelector("#editor-media");
  const mediaManagerSelect = document.querySelector("#media-manager-select");
  const mediaNameInput = document.querySelector("#media-name");
  const mediaWidthInput = document.querySelector("#media-width");
  const mediaHeightInput = document.querySelector("#media-height");
  const mediaSaveButton = document.querySelector("#media-save");
  const mediaNewButton = document.querySelector("#media-new");
  const mediaDeleteButton = document.querySelector("#media-delete");
  const mediaManagerStatus = document.querySelector("#media-manager-status");
  const editorCenterButton = document.querySelector("#editor-center");
  const templateStatus = document.querySelector("#template-status");
  const editorSaveHint = document.querySelector("#editor-save-hint");
  const templateNewButton = document.querySelector("#template-new");
  const templateOpenButton = document.querySelector("#template-open");
  const templateSaveButton = document.querySelector("#template-save");
  const templateSaveAsButton = document.querySelector("#template-save-as");
  const templateDeleteButton = document.querySelector("#template-delete");
  const editorPdfButton = document.querySelector("#editor-pdf-download");
  const editorPdfStatus = document.querySelector("#editor-pdf-status");
  const editorAddImageButton = document.querySelector("#editor-add-image");
  const settings = document.querySelector("#printer-settings");
  const settingsToggle = document.querySelector("#settings-toggle");
  const saveButton = settings.querySelector('button[type="submit"]');
  const editorElementsNode = document.querySelector("#editor-elements");
  const editorEmpty = document.querySelector("#editor-empty");
  const editorPreviewBoard = document.querySelector("#editor-preview-board");
  const editorPreviewImage = document.querySelector("#editor-preview-image");
  const editorPreviewElements = document.querySelector("#editor-preview-elements");
  const editorPreviewStatus = document.querySelector("#editor-preview-status");
  const languageSelect = document.querySelector("#language-select");
  const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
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
  let confirmationOpener = null;
  let confirmationOpenerPanel = null;
  let editorElements = [];
  let nextEditorElementId = 1;
  let editorRevision = 0;
  let editorDirty = false;
  let editorPreviewTimer = null;
  let editorPreviewRevision = 0;
  let editorPreviewObjectUrl = null;
  let pdfDownloading = false;
  let editorFetchGate = Promise.resolve();
  let editorFetchPending = 0;
  let openTemplateId = null;
  let libraryTemplates = [];
  let mediaProfiles = [];
  let editingMediaId = null;
  let mediaSaving = false;
  let mediaStatusState = {key: "", kind: "", params: {}};
  const templateStatusStates = new Map();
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
    confirmationDescription.textContent = t(confirmationState.descriptionKey, confirmationState.descriptionParams);
    confirmationDetails.replaceChildren();
    confirmationDetails.hidden = !confirmationState.details?.length;
    if (confirmationState.details?.length) {
      const table = document.createElement("table");
      table.className = "confirmation-details-table";
      const body = document.createElement("tbody");
      confirmationState.details.forEach(({labelKey, value}) => {
        const row = document.createElement("tr");
        const label = document.createElement("th");
        label.scope = "row";
        label.textContent = t(labelKey);
        const cell = document.createElement("td");
        cell.textContent = value;
        row.appendChild(label);
        row.appendChild(cell);
        body.appendChild(row);
      });
      table.appendChild(body);
      confirmationDetails.appendChild(table);
    }
    confirmationFile.textContent = confirmationState.fileName || "";
    confirmationFile.hidden = !confirmationState.fileName;
    confirmationCancel.textContent = t(confirmationState.cancelKey);
    confirmationAccept.textContent = t(confirmationState.acceptKey);
  };
  const confirmAction = ({titleKey, descriptionKey, descriptionParams = {}, details = [], fileName, cancelKey, acceptKey}) => {
    if (confirmationResolve) return Promise.resolve(false);
    confirmationOpener = document.activeElement === document.body ? null : document.activeElement;
    confirmationOpenerPanel = readyPanel.hidden ? templatesPanel : readyPanel;
    confirmationState = {titleKey, descriptionKey, descriptionParams, details, fileName, cancelKey, acceptKey};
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
  const isBatchQueue = () => Boolean(batchId) || queueItems.length > 1
    || queueItems.some((item) => Number(item.copies) !== 1 || Boolean(item.templateId));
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
      items: formatNumber(queueItems.length),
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
    document.querySelector("#file-name").textContent = item.template?.name
      || file?.name || t("queue.item_after_reload", {number: 1});
    document.querySelector("#file-size").textContent = file ? sizeText(file.size) : "";
    document.querySelector("#file-type").textContent = item.templateId
      ? t("templates.label") : (item.type || file?.name.split(".").pop() || "").toUpperCase();
    copyCountInput.value = String(item.copies);
    copyCountInput.disabled = Boolean(batchId) || sending || preparing;
    removeButton.disabled = sending || Boolean(batchId);
    removeButton.setAttribute("aria-label", item.templateId ? t("queue.remove", {number: 1}) : t("file.remove"));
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
        title.textContent = item.template?.name || item.file?.name || t("queue.item_after_reload", {number: index + 1});
        const meta = document.createElement("span");
        const type = item.templateId ? t("templates.label") : (item.type || item.file?.name.split(".").pop() || "").toUpperCase();
        const pages = item.pages ? t("queue.pages", {pages: formatNumber(item.pages)}) : "";
        const media = item.template?.media_id || "";
        meta.textContent = [type, media, item.file ? sizeText(item.file.size) : "", pages].filter(Boolean).join(" · ");
        const state = document.createElement("span");
        state.className = "queue-state";
        state.textContent = t(queueStateKey(item));
        details.appendChild(title);
        details.appendChild(meta);
        if (item.job?.printer && ["pdf", "label"].includes(item.type) && batchState?.state !== "sent") {
          const previewButton = document.createElement("button");
          previewButton.type = "button";
          previewButton.className = "queue-preview-button secondary-button";
          previewButton.textContent = t(item.type === "label" ? "queue.preview_label" : "queue.preview", {number: index + 1});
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
        templateId: item.template_id === undefined ? queueItems[index]?.templateId || null : item.template_id,
        templateRevision: item.template_revision === undefined
          ? queueItems[index]?.templateRevision || null : item.template_revision,
        template: queueItems[index]?.template || libraryTemplates.find((template) => template.id === item.template_id) || null,
        job: queueItems[index]?.job?.id === item.job_id
          ? queueItems[index].job
          : {id: item.job_id, type: item.type, pages: item.pages, printer: item.printer || null},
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
  const editorLayoutState = () => {
    const option = editorMediaSelect.selectedOptions?.[0];
    const mediaWidth = Number(option?.dataset?.widthMm);
    const mediaHeight = Number(option?.dataset?.heightMm);
    const validMedia = Number.isFinite(mediaWidth) && Number.isFinite(mediaHeight)
      && mediaWidth > 0 && mediaHeight > 0;
    const elements = editorElements.map((item, index) => {
      const raw = [item.x.value, item.y.value, item.width.value, item.height.value];
      const values = raw.map(Number);
      const validNumbers = raw.every((value) => String(value).trim() !== "")
        && values.every(Number.isFinite);
      const [x, y, width, height] = values;
      const validGeometry = validNumbers && width > 0 && height > 0
        && Number.isFinite(x + width) && Number.isFinite(y + height);
      return {
        item, index, values, validGeometry,
        invalid: !validMedia || !validGeometry || !item.value.value || (item.type === "image" && !item.assetId),
        outside: validMedia && validGeometry
          && (x < 0 || y < 0 || x + width > mediaWidth || y + height > mediaHeight),
      };
    });
    const overlaps = new Set();
    for (let firstIndex = 0; firstIndex < elements.length; firstIndex += 1) {
      const first = elements[firstIndex];
      if (!first.validGeometry) continue;
      const [firstX, firstY, firstWidth, firstHeight] = first.values;
      for (let secondIndex = firstIndex + 1; secondIndex < elements.length; secondIndex += 1) {
        const second = elements[secondIndex];
        if (!second.validGeometry) continue;
        const [secondX, secondY, secondWidth, secondHeight] = second.values;
        if (firstX < secondX + secondWidth && secondX < firstX + firstWidth
          && firstY < secondY + secondHeight && secondY < firstY + firstHeight) {
          overlaps.add(first.item);
          overlaps.add(second.item);
        }
      }
    }
    return {mediaWidth, mediaHeight, validMedia, elements, overlaps};
  };
  const refreshControls = () => {
    const batchSending = batchState?.state === "sending";
    const pending = batchState?.items?.some((item) => item.sent + item.skipped < item.copies && !item.unknown) || false;
    const canReplace = !isPausedBatch() || queueItems.every((item, index) => {
      const progress = batchState?.items?.[index];
      return !progress || progress.sent + progress.skipped >= progress.copies || progress.unknown
        || Boolean(item.file || item.templateId);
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
      const standaloneLabelReady = activeJob?.type === "label" && queueItems.length === 0;
      const fileQueueReady = Boolean(selectedFile) && validQueue();
      printButton.disabled = (!standaloneLabelReady && !fileQueueReady)
        || confirming || preparing || sending || saving || uncertain;
    }
    fileInput.disabled = sending || preparing || confirming || saving || batchSending || batchState?.state === "recovering";
    removeButton.disabled = sending || Boolean(batchId);
    skipUnknownButton.hidden = !(batchId && batchState?.state === "unknown");
    skipUnknownButton.disabled = sending || confirming || saving;
    discardBatchButton.hidden = !batchId || !batchState || sending || batchSending
      || ["unknown", "recovering", "sent"].includes(batchState.state);
    discardBatchButton.disabled = confirming || preparing || sending || saving;
    saveButton.disabled = saving || sending || preparing || mediaSaving;
    const completedBatch = batchId && batchState?.state === "sent";
    readyTemplateAdd.disabled = saving || preparing || sending || confirming
      || Boolean(batchId && !completedBatch) || !readyTemplateSelect.value || (!completedBatch && queueItems.length >= 10);
    templateNewButton.disabled = saving || preparing || sending || confirming;
    templateOpenButton.disabled = saving || preparing || sending || confirming || !librarySelect.value;
    const layoutState = editorLayoutState();
    const overlaps = layoutState.overlaps.size > 0;
    const incompleteImage = layoutState.elements.some((entry) => entry.item.type === "image" && entry.invalid);
    const saveHints = [];
    if (!templateNameInput.value.trim()) saveHints.push(t("templates.save_hint_name"));
    if (overlaps) saveHints.push(t("editor.save_hint_overlap"));
    if (incompleteImage) saveHints.push(t("editor.save_hint_image"));
    editorSaveHint.textContent = saveHints.join(" ");
    templateSaveButton.disabled = saving || preparing || sending || confirming || overlaps || incompleteImage || !templateNameInput.value.trim();
    templateSaveAsButton.disabled = saving || preparing || sending || confirming || overlaps || incompleteImage || !templateNameInput.value.trim();
    templateDeleteButton.disabled = saving || preparing || sending || confirming || !librarySelect.value;
    editorPdfButton.disabled = saving || preparing || sending || confirming || pdfDownloading;
    mediaManagerSelect.disabled = mediaSaving;
    mediaNameInput.disabled = mediaSaving;
    mediaWidthInput.disabled = mediaSaving || Boolean(mediaProfiles.find((media) => media.id === editingMediaId)?.in_use);
    mediaHeightInput.disabled = mediaSaving || Boolean(mediaProfiles.find((media) => media.id === editingMediaId)?.in_use);
    mediaSaveButton.disabled = mediaSaving;
    mediaNewButton.disabled = mediaSaving;
    mediaDeleteButton.disabled = mediaSaving || !editingMediaId
      || Boolean(mediaProfiles.find((media) => media.id === editingMediaId)?.in_use);
    templateNameInput.disabled = saving || preparing || sending || confirming;
    editorMediaSelect.disabled = saving || preparing || sending || confirming;
    for (const item of editorElements) item.node.disabled = saving || preparing || sending || confirming;
    for (const id of ["#editor-add-text", "#editor-add-qr", "#editor-add-code128", "#editor-add-image", "#editor-center"]) {
      document.querySelector(id).disabled = saving || preparing || sending || confirming;
    }
  };
  const jobPath = (job) => "/jobs/" + encodeURIComponent(job.id);
  const postJson = async (path, body, extraHeaders = {}) => {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf, ...extraHeaders },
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
  const setTemplateStatus = (element, key, kind = "", params = {}) => {
    templateStatusStates.set(element, {key, kind, params});
    element.textContent = key ? t(key, params) : "";
    element.className = "status " + kind;
  };
  const rerenderTemplateStatuses = () => {
    for (const [element, state] of templateStatusStates) {
      element.textContent = state.key ? t(state.key, state.params) : "";
      element.className = "status " + state.kind;
    }
  };
  const setMediaStatus = (key, kind = "", params = {}) => {
    mediaStatusState = {key, kind, params};
    mediaManagerStatus.textContent = key ? t(key, params) : "";
    mediaManagerStatus.className = "status media-manager-status " + kind;
  };
  const rerenderMediaStatus = () => {
    mediaManagerStatus.textContent = mediaStatusState.key ? t(mediaStatusState.key, mediaStatusState.params) : "";
    mediaManagerStatus.className = "status media-manager-status " + mediaStatusState.kind;
  };
  const updateMediaSelects = () => {
    for (const select of [settings.elements.namedItem("media_id"), editorMediaSelect]) {
      const selected = select.value;
      const options = mediaProfiles.map((media) => {
        const option = document.createElement("option");
        option.value = media.id;
        option.textContent = media.builtin
          ? media.name : `${media.name} · ${media.width_mm} × ${media.height_mm} mm`;
        option.dataset.widthMm = String(media.width_mm);
        option.dataset.heightMm = String(media.height_mm);
        return option;
      });
      select.replaceChildren(...options);
      select.value = mediaProfiles.some((media) => media.id === selected) ? selected : (mediaProfiles[0]?.id || "");
    }
    const selected = mediaManagerSelect.value;
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = t("media.select_placeholder");
    const customMedia = mediaProfiles.filter((media) => !media.builtin);
    mediaManagerSelect.replaceChildren(placeholder, ...customMedia.map((media) => {
      const option = document.createElement("option");
      option.value = media.id;
      option.textContent = `${media.name} · ${media.width_mm} × ${media.height_mm} mm`;
      return option;
    }));
    const nextSelection = customMedia.some((media) => media.id === (editingMediaId || selected))
      ? (editingMediaId || selected) : "";
    mediaManagerSelect.value = nextSelection;
    editingMediaId = nextSelection || null;
    refreshControls();
  };
  const loadMediaCatalog = async (refreshPreview = true) => {
    try {
      const response = await fetch("/media", {cache: "no-store"});
      const result = await readResponse(response);
      mediaProfiles = Array.isArray(result.media) ? result.media : [];
      updateMediaSelects();
      if (refreshPreview) updateEditorPreview();
      if (!mediaProfiles.some((media) => !media.builtin)) setMediaStatus("media.empty");
      else if (mediaStatusState.key === "media.empty") setMediaStatus("");
    } catch (error) {
      setMediaStatus(error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    }
  };
  const updateTemplateSelects = () => {
    const fill = (select, placeholderKey, availableTemplates = libraryTemplates) => {
      const selected = select.value;
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = t(placeholderKey);
      select.replaceChildren(placeholder, ...availableTemplates.map((template) => {
        const option = document.createElement("option");
        option.value = template.id;
        option.textContent = `${template.name} · ${template.media_id}`;
        return option;
      }));
      select.value = availableTemplates.some((template) => template.id === selected) ? selected : "";
    };
    fill(readyTemplateSelect, "templates.choose_to_print", libraryTemplates.filter((template) => template.printable !== false));
    fill(librarySelect, "templates.choose_to_open");
    refreshControls();
  };
  const loadTemplateLibrary = async () => {
    try {
      const response = await fetch("/templates", {cache: "no-store"});
      const result = await readResponse(response);
      libraryTemplates = Array.isArray(result.templates) ? result.templates : [];
      updateTemplateSelects();
      const errors = Array.isArray(result.errors) ? result.errors : [];
      if (errors.length) {
        setTemplateStatus(templateStatus, "templates.corrupt_count", "error", {count: formatNumber(errors.length)});
        setTemplateStatus(readyTemplateStatus, "templates.corrupt_count", "error", {count: formatNumber(errors.length)});
      } else if (!libraryTemplates.length) {
        setTemplateStatus(templateStatus, "templates.empty");
        setTemplateStatus(readyTemplateStatus, "");
      } else {
        setTemplateStatus(templateStatus, "");
        setTemplateStatus(readyTemplateStatus, "");
      }
    } catch (error) {
      setTemplateStatus(templateStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
      setTemplateStatus(readyTemplateStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    }
  };
  const templateRequest = async (method, path, body) => {
    const response = await fetch(path, {
      method,
      headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
      ...(body === undefined ? {} : {body: JSON.stringify(body)}),
      cache: "no-store",
    });
    return readResponse(response);
  };
  const chooseManagedMedia = () => {
    editingMediaId = mediaManagerSelect.value || null;
    const media = mediaProfiles.find((item) => item.id === editingMediaId);
    mediaNameInput.value = media?.name || "";
    mediaWidthInput.value = media ? String(media.width_mm) : "";
    mediaHeightInput.value = media ? String(media.height_mm) : "";
    setMediaStatus(media?.in_use ? "media.in_use" : "");
    refreshControls();
  };
  const startNewMedia = () => {
    editingMediaId = null;
    mediaManagerSelect.value = "";
    mediaNameInput.value = "";
    mediaWidthInput.value = "";
    mediaHeightInput.value = "";
    setMediaStatus("");
    refreshControls();
    mediaNameInput.focus();
  };
  const saveManagedMedia = async () => {
    const name = mediaNameInput.value.trim();
    const width = Number(mediaWidthInput.value);
    const height = Number(mediaHeightInput.value);
    if (!name || !Number.isInteger(width) || !Number.isInteger(height)) {
      setMediaStatus("error.media_invalid", "error");
      return;
    }
    const creating = !editingMediaId;
    const identifier = editingMediaId;
    mediaSaving = true;
    refreshControls();
    try {
      const saved = await templateRequest(
        creating ? "POST" : "PUT",
        creating ? "/media" : "/media/" + encodeURIComponent(identifier),
        {name, width_mm: width, height_mm: height},
      );
      editingMediaId = creating ? saved.id : identifier;
      await loadMediaCatalog();
      setMediaStatus(creating ? "media.created" : "media.saved", "success");
    } catch (error) {
      setMediaStatus(error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    } finally {
      mediaSaving = false;
      refreshControls();
    }
  };
  const deleteManagedMedia = async () => {
    const media = mediaProfiles.find((item) => item.id === editingMediaId);
    if (!media || media.in_use || mediaSaving) return;
    const accepted = await confirmAction({
      titleKey: "media.delete_title",
      descriptionKey: "media.delete_confirm",
      fileName: media.name,
      cancelKey: "modal.cancel",
      acceptKey: "media.delete",
    });
    if (!accepted) return;
    mediaSaving = true;
    refreshControls();
    try {
      await templateRequest("DELETE", "/media/" + encodeURIComponent(media.id));
      editingMediaId = null;
      mediaNameInput.value = "";
      mediaWidthInput.value = "";
      mediaHeightInput.value = "";
      await loadMediaCatalog();
      setMediaStatus("media.deleted", "success");
    } catch (error) {
      setMediaStatus(error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    } finally {
      mediaSaving = false;
      refreshControls();
    }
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
  const editorTypeKey = (type) => ({
    text: "editor.type_text", qr: "editor.type_qr", code128: "editor.type_code128", image: "editor.type_image",
  }[type]);
  const updateEditorLabels = () => {
    editorElements.forEach((item, index) => {
      item.legend.textContent = t("editor.element", {
        number: formatNumber(index + 1),
        type: t(editorTypeKey(item.type)),
      });
      item.removeButton.setAttribute("aria-label", t("editor.remove", {number: formatNumber(index + 1)}));
    });
    editorEmpty.hidden = editorElements.length > 0;
  };
  const setEditorPreviewStatus = (messages, kind = "") => {
    editorPreviewStatus.textContent = messages.join(" ");
    editorPreviewStatus.className = "status editor-preview-status " + kind;
  };
  const clearEditorPreviewImage = () => {
    editorPreviewImage.hidden = true;
    editorPreviewImage.removeAttribute("src");
    if (editorPreviewObjectUrl) {
      URL.revokeObjectURL(editorPreviewObjectUrl);
      editorPreviewObjectUrl = null;
    }
  };
  const abortError = () => Object.assign(new Error("The operation was aborted."), {name: "AbortError"});
  const abortReason = (signal) => (signal?.reason?.name === "AbortError" ? signal.reason : abortError());
  const queuedEditorFetch = (url, init, shouldIssue = null) => {
    const signal = init?.signal;
    const issue = () => {
      if (signal?.aborted) throw abortReason(signal);
      if (shouldIssue && !shouldIssue()) return Promise.resolve(null);
      return fetch(url, init);
    };
    let task;
    if (editorFetchPending === 0) {
      try {
        task = issue();
      } catch (error) {
        task = Promise.reject(error);
      }
    } else {
      task = editorFetchGate.then(issue);
    }
    editorFetchPending += 1;
    editorFetchGate = task.finally(() => { editorFetchPending -= 1; }).catch(() => undefined);
    if (!signal) return task;
    const aborted = new Promise((resolve, reject) => {
      if (signal.aborted) { reject(abortReason(signal)); return; }
      signal.addEventListener("abort", () => reject(abortReason(signal)), {once: true});
    });
    return Promise.race([task, aborted]);
  };
  const updateEditorPreview = () => {
    const revision = ++editorPreviewRevision;
    if (editorPreviewTimer !== null) clearTimeout(editorPreviewTimer);
    editorPreviewTimer = null;
    clearEditorPreviewImage();
    const state = editorLayoutState();
    if (state.validMedia) {
      editorPreviewBoard.style.setProperty("--editor-preview-aspect", String(state.mediaWidth / state.mediaHeight));
    }
    const elementCount = state.elements.length;
    editorPreviewBoard.setAttribute("aria-label", elementCount
      ? t("editor.preview_description", {
        width: formatNumber(state.mediaWidth, {maximumFractionDigits: 1}),
        height: formatNumber(state.mediaHeight, {maximumFractionDigits: 1}),
        count: formatNumber(elementCount),
      })
      : t("editor.preview_empty"));

    const clip = (value, edge) => Math.max(0, Math.min(edge, value));
    editorPreviewElements.replaceChildren(...state.elements.map((entry) => {
      const box = document.createElement("div");
      const [x, y, width, height] = entry.validGeometry ? entry.values : [0, 0, 10, 5];
      const safeWidth = Number.isFinite(width) && width > 0 ? width : 1;
      const safeHeight = Number.isFinite(height) && height > 0 ? height : 1;
      const clippedLeft = state.validMedia ? clip(x, state.mediaWidth) : 0;
      const clippedTop = state.validMedia ? clip(y, state.mediaHeight) : 0;
      const clippedRight = state.validMedia ? clip(x + safeWidth, state.mediaWidth) : 0;
      const clippedBottom = state.validMedia ? clip(y + safeHeight, state.mediaHeight) : 0;
      const left = state.validMedia ? clippedLeft / state.mediaWidth * 100 : 0;
      const top = state.validMedia ? clippedTop / state.mediaHeight * 100 : 0;
      const boxWidth = state.validMedia
        ? Math.max(1, (clippedRight - clippedLeft) / state.mediaWidth * 100) : 5;
      const boxHeight = state.validMedia
        ? Math.max(1, (clippedBottom - clippedTop) / state.mediaHeight * 100) : 5;
      box.className = "editor-preview-element";
      if (state.overlaps.has(entry.item)) box.className += " is-overlap";
      if (entry.outside) box.className += " is-outside";
      if (entry.invalid) box.className += " is-invalid";
      box.setAttribute("data-number", formatNumber(entry.index + 1));
      box.style.left = left + "%";
      box.style.top = top + "%";
      box.style.width = boxWidth + "%";
      box.style.height = boxHeight + "%";
      return box;
    }));

    const numbers = (entries) => entries.map((entry) => formatNumber(entry.index + 1)).join(", ");
    const warnings = [];
    const invalid = state.elements.filter((entry) => entry.invalid);
    const outside = state.elements.filter((entry) => entry.outside);
    if (invalid.length) warnings.push(t("editor.preview_invalid", {elements: numbers(invalid)}));
    if (outside.length) warnings.push(t("editor.preview_outside", {elements: numbers(outside)}));
    const overlapEntries = state.elements.filter((entry) => state.overlaps.has(entry.item));
    if (overlapEntries.length) warnings.push(t("editor.preview_overlap", {elements: numbers(overlapEntries)}));
    if (!elementCount) {
      setEditorPreviewStatus([t("editor.preview_empty")]);
      refreshControls();
      return;
    }
    if (invalid.length || outside.length) {
      setEditorPreviewStatus(warnings, "error");
      refreshControls();
      return;
    }
    setEditorPreviewStatus([...warnings, t("editor.preview_pending")], warnings.length ? "error" : "");
    const elements = state.elements.map(({item}) => {
      const element = {
        type: item.type,
        value: item.value.value,
        x_mm: Number(item.x.value),
        y_mm: Number(item.y.value),
        width_mm: Number(item.width.value),
        height_mm: Number(item.height.value),
      };
      if (item.type === "image" && item.assetId) {
        element.asset_id = item.assetId;
        element.asset_sha256 = item.assetSha256;
        element.asset_format = item.assetFormat;
      }
      return element;
    });
    const mediaId = editorMediaSelect.value;
    editorPreviewTimer = setTimeout(async () => {
      try {
        const response = await queuedEditorFetch("/labels/preview", {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
          body: JSON.stringify({media_id: mediaId, elements}),
          cache: "no-store",
        }, () => revision === editorPreviewRevision);
        if (!response) return;
        if (!response.ok) {
          let payload = {};
          try { payload = await response.json(); } catch (_) {}
          const error = new Error(payload.error || t("error.request_not_completed"));
          error.errorCode = payload.error_code;
          error.errorParams = payload.error_params || {};
          throw error;
        }
        const image = await response.blob();
        if (revision !== editorPreviewRevision) return;
        editorPreviewObjectUrl = URL.createObjectURL(image);
        editorPreviewImage.src = editorPreviewObjectUrl;
        editorPreviewImage.hidden = false;
        setEditorPreviewStatus([...warnings, ...(warnings.length ? [] : [t("editor.preview_ready")])], warnings.length ? "error" : "success");
      } catch (error) {
        if (revision !== editorPreviewRevision) return;
        setEditorPreviewStatus([...warnings, t(error.errorCode || "error.request_not_completed", error.errorParams || {})], "error");
      } finally {
        if (revision === editorPreviewRevision) editorPreviewTimer = null;
      }
    }, 140);
    refreshControls();
  };
  const invalidateDesignedJob = () => {
    editorRevision += 1;
    if (activeJob?.type === "label") clearJob();
    refreshControls();
  };
  const markEditorChanged = () => {
    editorDirty = true;
    invalidateDesignedJob();
    updateEditorPreview();
  };
  const centerEditorElements = () => {
    if (!editorElements.length) {
      setTemplateStatus(templateStatus, "editor.center_empty", "error");
      return;
    }
    const media = editorMediaSelect.selectedOptions?.[0];
    const mediaWidth = Number(media?.dataset?.widthMm);
    const mediaHeight = Number(media?.dataset?.heightMm);
    if (!Number.isFinite(mediaWidth) || !Number.isFinite(mediaHeight) || mediaWidth <= 0 || mediaHeight <= 0) {
      setTemplateStatus(templateStatus, "editor.center_invalid", "error");
      return;
    }
    const centered = editorElements.map((item) => {
      const rawGeometry = [item.x.value, item.y.value, item.width.value, item.height.value];
      if (rawGeometry.some((value) => String(value).trim() === "")) return null;
      const [x, y, width, height] = rawGeometry.map(Number);
      if (!rawGeometry.every((value) => Number.isFinite(Number(value)))
        || width <= 0 || height <= 0 || width > mediaWidth || height > mediaHeight) return null;
      return {item, x: (mediaWidth - width) / 2, y: (mediaHeight - height) / 2};
    });
    if (centered.some((position) => position === null)) {
      setTemplateStatus(templateStatus, "editor.center_invalid", "error");
      return;
    }
    let changed = false;
    for (const {item, x, y} of centered) {
      if (Number(item.x.value) !== x) {
        item.x.value = String(x);
        changed = true;
      }
      if (Number(item.y.value) !== y) {
        item.y.value = String(y);
        changed = true;
      }
    }
    if (changed) markEditorChanged();
    setTemplateStatus(templateStatus, "editor.centered", "success");
  };
  const uploadEditorImage = async (item, file) => {
    const extension = file.name.split(".").pop().toLowerCase();
    if (!new Set(["png", "svg"]).has(extension)) {
      setTemplateStatus(templateStatus, "error.image_invalid", "error");
      return;
    }
    if (file.size > MAX_IMAGE_BYTES) {
      setTemplateStatus(templateStatus, "error.image_too_large", "error");
      return;
    }
    saving = true;
    refreshControls();
    setTemplateStatus(templateStatus, "editor.image_uploading");
    try {
      const response = await fetch("/templates/assets", {
        method: "POST",
        headers: {"Content-Type": "application/octet-stream", "X-CSRF-Token": csrf},
        body: file,
        cache: "no-store",
      });
      const asset = await readResponse(response);
      item.assetId = asset.asset_id;
      item.assetSha256 = asset.asset_sha256;
      item.assetFormat = asset.asset_format;
      item.value.value = file.name;
      item.fileInput.value = "";
      markEditorChanged();
      setTemplateStatus(templateStatus, "editor.image_uploaded", "success", {name: file.name});
    } catch (error) {
      setTemplateStatus(templateStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    } finally {
      saving = false;
      refreshControls();
    }
  };
  const addEditorElement = (type, {markDirty = true, focus = true} = {}) => {
    if (editorElements.length >= 20) {
      showStatus("error.layout_invalid", "error", {max: 20});
      return;
    }
    const item = {
      type,
      id: nextEditorElementId++,
      node: document.createElement("fieldset"),
      legend: document.createElement("legend"),
      removeButton: document.createElement("button"),
    };
    item.node.className = "editor-element";
    item.node.appendChild(item.legend);
    const valueLabel = document.createElement("label");
    valueLabel.className = "editor-value";
    const valueTitle = document.createElement("span");
    const valueKey = type === "image" ? "editor.image_name" : "editor.value";
    valueTitle.setAttribute("data-i18n", valueKey);
    valueTitle.textContent = t(valueKey);
    item.value = document.createElement("input");
    item.value.type = "text";
    item.value.maxLength = type === "code128" ? 80 : type === "image" ? 255 : 512;
    item.value.autocomplete = "off";
    item.value.readOnly = type === "image";
    item.value.addEventListener("input", markEditorChanged);
    valueLabel.appendChild(valueTitle);
    valueLabel.appendChild(item.value);
    item.node.appendChild(valueLabel);
    if (type === "image") {
      const imageLabel = document.createElement("label");
      imageLabel.className = "editor-image-upload";
      const imageTitle = document.createElement("span");
      imageTitle.setAttribute("data-i18n", "editor.image_file");
      imageTitle.textContent = t("editor.image_file");
      item.fileInput = document.createElement("input");
      item.fileInput.type = "file";
      item.fileInput.accept = ".png,.svg,image/png,image/svg+xml";
      item.fileInput.addEventListener("change", () => {
        const file = item.fileInput.files?.[0];
        if (file) void uploadEditorImage(item, file);
      });
      imageLabel.appendChild(imageTitle);
      imageLabel.appendChild(item.fileInput);
      item.node.appendChild(imageLabel);
    }
    const geometry = document.createElement("div");
    geometry.className = "editor-geometry";
    const fields = [
      ["x", "editor.x", "2"],
      ["y", "editor.y", "2"],
      ["width", "editor.width", "20"],
      ["height", "editor.height", type === "qr" ? "20" : type === "code128" ? "10" : type === "image" ? "15" : "8"],
    ];
    for (const [field, key, initial] of fields) {
      const label = document.createElement("label");
      const title = document.createElement("span");
      title.setAttribute("data-i18n", key);
      title.textContent = t(key);
      const input = document.createElement("input");
      input.type = "number";
      input.min = field === "width" || field === "height" ? "0.1" : "0";
      input.max = "150";
      input.step = "0.1";
      input.value = initial;
      input.addEventListener("input", markEditorChanged);
      label.appendChild(title);
      label.appendChild(input);
      geometry.appendChild(label);
      item[field] = input;
    }
    item.node.appendChild(geometry);
    item.removeButton.type = "button";
    item.removeButton.className = "secondary-button editor-remove";
    item.removeButton.textContent = "×";
    item.removeButton.addEventListener("click", () => {
      editorElements = editorElements.filter((candidate) => candidate !== item);
      editorElementsNode.replaceChildren(...editorElements.map((candidate) => candidate.node));
      updateEditorLabels();
      markEditorChanged();
    });
    item.node.appendChild(item.removeButton);
    editorElements.push(item);
    editorElementsNode.appendChild(item.node);
    updateEditorLabels();
    if (markDirty) markEditorChanged();
    else refreshControls();
    if (focus) item.value.focus();
    return item;
  };
  const editorModel = () => ({
    name: templateNameInput.value.trim(),
    media_id: editorMediaSelect.value,
    elements: editorElements.map((item) => {
      const element = {
        type: item.type,
        value: item.value.value,
        x_mm: Number(item.x.value),
        y_mm: Number(item.y.value),
        width_mm: Number(item.width.value),
        height_mm: Number(item.height.value),
      };
      if (item.type === "image" && item.assetId) {
        element.asset_id = item.assetId;
        element.asset_sha256 = item.assetSha256;
        element.asset_format = item.assetFormat;
      }
      return element;
    }),
  });
  const applyEditorModel = (template) => {
    editorElements = [];
    editorElementsNode.replaceChildren();
    for (const element of template.elements) {
      const item = addEditorElement(element.type, {markDirty: false, focus: false});
      if (!item) continue;
      item.value.value = element.value;
      item.x.value = String(element.x_mm);
      item.y.value = String(element.y_mm);
      item.width.value = String(element.width_mm);
      item.height.value = String(element.height_mm);
      if (element.type === "image") {
        item.assetId = element.asset_id;
        item.assetSha256 = element.asset_sha256;
        item.assetFormat = element.asset_format;
      }
    }
    templateNameInput.value = template.name;
    editorMediaSelect.value = template.media_id;
    openTemplateId = template.id;
    editorDirty = false;
    invalidateDesignedJob();
    updateEditorPreview();
  };
  const confirmDiscardEditor = async () => {
    if (!editorDirty) return true;
    confirming = true;
    refreshControls();
    try {
      return await confirmAction({
        titleKey: "templates.discard_title",
        descriptionKey: "templates.discard_description",
        fileName: templateNameInput.value.trim() || t("templates.untitled"),
        cancelKey: "modal.cancel",
        acceptKey: "templates.discard",
      });
    } finally {
      confirming = false;
      refreshControls();
    }
  };
  const loadSelectedTemplate = async () => {
    const identifier = librarySelect.value;
    if (!identifier || !(await confirmDiscardEditor())) return;
    saving = true;
    refreshControls();
    try {
      const template = await templateRequest("GET", "/templates/" + encodeURIComponent(identifier));
      applyEditorModel(template);
      setTemplateStatus(templateStatus, "templates.loaded", "success", {name: template.name});
    } catch (error) {
      setTemplateStatus(templateStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    } finally {
      saving = false;
      refreshControls();
    }
  };
  const startNewTemplate = async () => {
    if (!(await confirmDiscardEditor())) return;
    editorElements = [];
    editorElementsNode.replaceChildren();
    updateEditorLabels();
    templateNameInput.value = "";
    editorMediaSelect.value = settings.elements.namedItem("media_id").value;
    openTemplateId = null;
    editorDirty = false;
    invalidateDesignedJob();
    updateEditorPreview();
    setTemplateStatus(templateStatus, "templates.new_started");
    templateNameInput.focus();
  };
  const saveTemplate = async (asCopy = false) => {
    const model = editorModel();
    const overlaps = editorLayoutState().overlaps;
    if (overlaps.size) {
      const affected = editorElements
        .map((item, index) => overlaps.has(item) ? formatNumber(index + 1) : null)
        .filter(Boolean)
        .join(", ");
      setTemplateStatus(templateStatus, "editor.preview_overlap", "error", {elements: affected});
      return;
    }
    if (!model.name) {
      setTemplateStatus(templateStatus, "templates.name_required", "error");
      templateNameInput.focus();
      return;
    }
    if (!model.elements.length) {
      setTemplateStatus(templateStatus, "error.layout_invalid", "error", {max: 20});
      return;
    }
    saving = true;
    refreshControls();
    try {
      const create = asCopy || !openTemplateId;
      const saved = await templateRequest(
        create ? "POST" : "PUT",
        create ? "/templates" : "/templates/" + encodeURIComponent(openTemplateId),
        model,
      );
      openTemplateId = saved.id;
      templateNameInput.value = saved.name;
      editorDirty = false;
      await loadTemplateLibrary();
      await loadMediaCatalog();
      librarySelect.value = saved.id;
      setTemplateStatus(templateStatus, create ? "templates.saved" : "templates.updated", "success", {name: saved.name});
    } catch (error) {
      setTemplateStatus(templateStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    } finally {
      saving = false;
      refreshControls();
    }
  };
  const pdfFileName = (name) => {
    const cleaned = String(name).replace(/[\u0000-\u001f\u007f/\\]/g, "").replace(/^[.\s]+|[.\s]+$/g, "").slice(0, 120);
    return (cleaned || "label") + ".pdf";
  };
  const responseFileName = (headers, fallback) => {
    const disposition = headers?.get?.("Content-Disposition") || "";
    const extended = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (extended) {
      try { return decodeURIComponent(extended[1]); } catch (_) { /* fall through to plain filename */ }
    }
    const plain = disposition.match(/filename="([^"]+)"/i);
    if (plain) return plain[1];
    return fallback;
  };
  const downloadPdf = async () => {
    if (pdfDownloading || saving || preparing || sending || confirming) return;
    const model = editorModel();
    if (editorPreviewTimer !== null) {
      clearTimeout(editorPreviewTimer);
      editorPreviewTimer = null;
    }
    editorPreviewRevision += 1;
    pdfDownloading = true;
    refreshControls();
    setTemplateStatus(editorPdfStatus, "editor.pdf_preparing");
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await queuedEditorFetch("/labels/pdf", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
        body: JSON.stringify({media_id: model.media_id, elements: model.elements, name: model.name}),
        cache: "no-store",
        signal: controller.signal,
      });
      if (!response.ok) {
        let payload = {};
        try { payload = await response.json(); } catch (_) {}
        const error = new Error(payload.error || t("error.request_not_completed"));
        error.errorCode = payload.error_code;
        error.errorParams = payload.error_params || {};
        throw error;
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = responseFileName(response.headers, pdfFileName(model.name));
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setTemplateStatus(editorPdfStatus, "editor.pdf_started", "success");
    } catch (error) {
      if (error.name === "AbortError") {
        setTemplateStatus(editorPdfStatus, "editor.pdf_timeout", "error");
      } else {
        setTemplateStatus(editorPdfStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
      }
    } finally {
      clearTimeout(deadline);
      pdfDownloading = false;
      refreshControls();
      updateEditorPreview();
    }
  };
  const deleteSelectedTemplate = async () => {
    const identifier = librarySelect.value;
    const selected = libraryTemplates.find((template) => template.id === identifier);
    if (!selected) return;
    confirming = true;
    refreshControls();
    let accepted = false;
    try {
      accepted = await confirmAction({
        titleKey: "templates.delete_title",
        descriptionKey: "templates.delete_description",
        fileName: selected.name,
        cancelKey: "modal.cancel",
        acceptKey: "templates.delete",
      });
    } finally {
      confirming = false;
      refreshControls();
    }
    if (!accepted) return;
    saving = true;
    refreshControls();
    try {
      await templateRequest("DELETE", "/templates/" + encodeURIComponent(identifier));
      if (openTemplateId === identifier) {
        openTemplateId = null;
        editorDirty = true;
      }
      await loadTemplateLibrary();
      await loadMediaCatalog();
      librarySelect.value = "";
      setTemplateStatus(templateStatus, "templates.deleted", "success", {name: selected.name});
    } catch (error) {
      setTemplateStatus(templateStatus, error.errorCode || "error.request_not_completed", "error", error.errorParams || {});
    } finally {
      saving = false;
      refreshControls();
    }
  };
  const addSelectedTemplateToQueue = () => {
    const template = libraryTemplates.find((item) => item.id === readyTemplateSelect.value);
    const completedBatch = batchId && batchState?.state === "sent";
    if (
      !template || template.printable === false || (!completedBatch && queueItems.length >= 10)
      || saving || preparing || sending || confirming
    ) return;
    if (batchId) {
      if (!completedBatch) return;
      clearQueue();
    }
    queueItems.push({
      id: nextQueueItemId++,
      templateId: template.id,
      template,
      copies: 1,
      job: null,
      type: "label",
      state: "selected",
    });
    selectedFile = queueItems.length === 1 ? null : queueItems[0]?.file || null;
    setTemplateStatus(readyTemplateStatus, "templates.added_to_queue", "success", {name: template.name});
    renderQueue();
    refreshControls();
  };
  const clearQueue = (discardServerBatch = true) => {
    if (confirming && confirmationResolve) confirmationDialog.close("cancel");
    selectionVersion += 1;
    if (batchId) {
      if (discardServerBatch) discardBatch();
    } else queueItems.forEach((item) => discard(item.job));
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
  const cancelBatch = async () => {
    const identifier = batchId;
    if (
      !identifier || !batchState || ["sending", "unknown", "recovering", "sent"].includes(batchState.state)
      || confirming || preparing || sending || saving
    ) return;
    confirming = true;
    refreshControls();
    try {
      const accepted = await confirmAction({
        titleKey: "queue.cancel_title",
        descriptionKey: "queue.cancel_description",
        cancelKey: "modal.cancel",
        acceptKey: "queue.cancel",
      });
      if (!accepted || identifier !== batchId) return;
      await postJson("/batches/" + encodeURIComponent(identifier) + "/discard", {});
      if (identifier !== batchId) return;
      clearQueue(false);
      showStatus("queue.canceled", "success");
    } catch (error) {
      showError(error);
    } finally {
      confirming = false;
      refreshControls();
    }
  };
  const setFile = (file) => {
    clearQueue();
    uncertain = false;
    if (file) appendFiles([file]);
    else showStatus("");
  };
  const appendFiles = (files) => {
    editorRevision += 1;
    if (activeJob?.type === "label") clearJob();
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
          && !progress.unknown && !item.file && !item.templateId)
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
    for (const field of ["name", "host", "port", "dpi", "media_id"]) {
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

  const workflowTabs = [readyTab, templatesTab];
  const activateWorkflowTab = (selectedTab, focus = false) => {
    for (const tab of workflowTabs) {
      const active = tab === selectedTab;
      tab.setAttribute("aria-selected", String(active));
      tab.tabIndex = active ? 0 : -1;
    }
    readyPanel.hidden = selectedTab !== readyTab;
    templatesPanel.hidden = selectedTab !== templatesTab;
    if (focus) selectedTab.focus();
  };
  for (const tab of workflowTabs) {
    tab.addEventListener("click", () => activateWorkflowTab(tab));
    tab.addEventListener("keydown", (event) => {
      const currentIndex = workflowTabs.indexOf(tab);
      let nextIndex = currentIndex;
      if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % workflowTabs.length;
      else if (event.key === "ArrowLeft") nextIndex = (currentIndex + workflowTabs.length - 1) % workflowTabs.length;
      else if (event.key === "Home") nextIndex = 0;
      else if (event.key === "End") nextIndex = workflowTabs.length - 1;
      else return;
      event.preventDefault();
      activateWorkflowTab(workflowTabs[nextIndex], true);
    });
  }
  activateWorkflowTab(readyTab);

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
    const opener = confirmationOpener;
    const openerPanel = confirmationOpenerPanel;
    confirmationOpener = null;
    confirmationOpenerPanel = null;
    queueMicrotask(() => {
      const activePanel = readyPanel.hidden ? templatesPanel : readyPanel;
      const canRestoreOpener = opener && opener.isConnected !== false && !opener.disabled && !opener.hidden
        && activePanel === openerPanel;
      const fallback = activePanel === readyPanel && opener === printButton ? fileInput : activePanel;
      (canRestoreOpener ? opener : fallback).focus();
    });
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
  document.querySelector("#editor-add-text").addEventListener("click", () => addEditorElement("text"));
  document.querySelector("#editor-add-qr").addEventListener("click", () => addEditorElement("qr"));
  document.querySelector("#editor-add-code128").addEventListener("click", () => addEditorElement("code128"));
  editorAddImageButton.addEventListener("click", () => addEditorElement("image"));
  editorCenterButton.addEventListener("click", centerEditorElements);
  readyTemplateSelect.addEventListener("change", refreshControls);
  librarySelect.addEventListener("change", refreshControls);
  readyTemplateAdd.addEventListener("click", addSelectedTemplateToQueue);
  discardBatchButton.addEventListener("click", cancelBatch);
  templateNewButton.addEventListener("click", startNewTemplate);
  templateOpenButton.addEventListener("click", loadSelectedTemplate);
  templateSaveButton.addEventListener("click", () => saveTemplate(false));
  templateSaveAsButton.addEventListener("click", () => saveTemplate(true));
  templateDeleteButton.addEventListener("click", deleteSelectedTemplate);
  editorPdfButton.addEventListener("click", downloadPdf);
  mediaManagerSelect.addEventListener("change", chooseManagedMedia);
  mediaNewButton.addEventListener("click", startNewMedia);
  mediaSaveButton.addEventListener("click", saveManagedMedia);
  mediaDeleteButton.addEventListener("click", deleteManagedMedia);
  templateNameInput.addEventListener("input", () => {
    editorDirty = true;
    invalidateDesignedJob();
  });
  editorMediaSelect.addEventListener("change", markEditorChanged);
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
        media_id: values.get("media_id"),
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
      await loadMediaCatalog(false);
      updateEditorPreview();
      showStatus(changed && selectedFile
        ? "status.profile_saved_prepare"
        : "status.profile_saved", "success", {
        dpi: formatNumber(saved.printer.dpi),
        media: formatNumber(saved.printer.media_width_mm) + " × "
          + formatNumber(saved.printer.media_height_mm) + " mm",
      });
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
    if (job.type === "pdf" || job.type === "label") {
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
    if (!targets.length || targets.some(({item}) => !item.file && !item.templateId)) {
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
        if (item.file?.name.toLowerCase().endsWith(".zpl")) {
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
        let job;
        if (item.templateId) {
          const labelRequest = {template_id: item.templateId};
          if (isPausedBatch() && item.templateRevision) labelRequest.template_revision = item.templateRevision;
          job = await postJson("/labels", labelRequest, {"X-Printer-Revision": revision});
        } else {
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
          job = await readResponse(response);
        }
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
        if (queueItems.length === 1 && ["pdf", "label"].includes(job.type)) renderPreview(job);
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
    const preparedPrinter = queueItems.find((item, index) => {
      const progress = batchState?.items?.[index];
      return item.job?.printer && (!batchId || !progress
        || (!progress.unknown && progress.sent + progress.skipped < progress.copies));
    })?.job.printer;
    const counts = queueCounts();
    const printerName = preparedPrinter?.name || document.querySelector("#printer-label").textContent;
    const printerAddress = preparedPrinter?.host || document.querySelector("#printer-address").textContent;
    const printerPort = preparedPrinter?.port || settings.elements.namedItem("port").value;
    const printerDpi = preparedPrinter?.dpi || settings.elements.namedItem("dpi").value;
    const mediaWidth = formatNumber(preparedPrinter?.media_width_mm || 100);
    const mediaHeight = formatNumber(preparedPrinter?.media_height_mm || 150);
    confirming = true;
    refreshControls();
    let accepted = false;
    try {
      accepted = await confirmAction({
        titleKey: "queue.confirm_title",
        descriptionKey: hasZpl ? "queue.confirm_zpl" : "queue.confirm_description",
        descriptionParams: {
          width: mediaWidth,
          height: mediaHeight,
        },
        details: [
          {labelKey: "queue.confirm_positions", value: counts.items},
          {labelKey: "queue.copies", value: counts.copies},
          {labelKey: "queue.confirm_pdf_labels", value: counts.pdfLabels},
          {labelKey: "queue.confirm_zpl_files", value: counts.zplFiles},
          {labelKey: "printer.heading", value: printerName},
          {labelKey: "printer.host", value: `${printerAddress}:${printerPort}`},
          {labelKey: "printer.resolution", value: `${printerDpi} dpi`},
          {labelKey: "printer.media", value: t("queue.confirm_media_value", {width: mediaWidth, height: mediaHeight})},
        ],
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
    if ((!selectedFile && !activeJob) || confirming || preparing || sending || saving || uncertain) return;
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
      updateMediaSelects();
      updateTemplateSelects();
      rerenderMediaStatus();
      rerenderTemplateStatuses();
      updateEditorLabels();
      updateEditorPreview();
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
  updateEditorPreview();
  buttonText(buttonState.key, buttonState.params);
  renderQueue();
  refreshControls();
  loadTemplateLibrary();
  loadMediaCatalog();
  restoreBatch();
})();
