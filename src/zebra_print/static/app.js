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
  let selectionVersion = 0;
  let confirming = false;
  let preparing = false;
  let sending = false;
  let saving = false;
  let uncertain = false;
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
    printButton.disabled = !selectedFile || confirming || preparing || sending || saving || uncertain;
    fileInput.disabled = sending;
    removeButton.disabled = sending;
    saveButton.disabled = saving || sending;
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
  const clearJob = () => {
    selectionVersion += 1;
    discard(activeJob);
    activeJob = null;
    previewPages.replaceChildren();
    previewSection.hidden = true;
    buttonText("file.prepare");
  };
  const setFile = (file) => {
    clearJob();
    uncertain = false;
    const extension = file?.name.split(".").pop().toLowerCase();
    const isLabel = /\.(pdf|zpl)$/i.test(file?.name || "");
    const tooLarge = file && file.size > 20 * 1024 * 1024;
    selectedFile = isLabel && !tooLarge ? file : null;
    fileCard.hidden = !selectedFile;
    if (selectedFile) {
      document.querySelector("#file-name").textContent = file.name;
      document.querySelector("#file-size").textContent = sizeText(file.size);
      document.querySelector("#file-type").textContent = extension.toUpperCase();
      showStatus(extension === "zpl" ? "status.zpl_ready" : "");
    } else if (file) {
      fileInput.value = "";
      showStatus(isLabel ? "status.file_too_large" : "status.invalid_file", "error");
    } else {
      showStatus("");
    }
    refreshControls();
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
    clearJob();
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
    if (!sending) setFile(fileInput.files[0] || null);
  });
  removeButton.addEventListener("click", () => {
    if (sending) return;
    fileInput.value = "";
    setFile(null);
  });
  for (const eventName of ["dragenter", "dragover"]) {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      if (!sending) dropZone.classList.add("dragging");
    });
  }
  for (const eventName of ["dragleave", "drop"]) {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.remove("dragging");
    });
  }
  dropZone.addEventListener("drop", (event) => {
    if (sending) return;
    fileInput.value = "";
    setFile(event.dataTransfer.files[0] || null);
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
      if (changed) clearJob();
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

  const showPrepared = (job, updateStatus = true) => {
    activeJob = job;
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
    if (!selectedFile || confirming || preparing || sending || saving || uncertain) return;
    if (activeJob) await print();
    else await prepare();
  });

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
      if (activeJob) showPrepared(activeJob, false);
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
})();
