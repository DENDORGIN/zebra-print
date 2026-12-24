(() => {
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
  let selectedFile = null;
  let activeJob = null;
  let selectionVersion = 0;
  let confirming = false;
  let preparing = false;
  let sending = false;
  let saving = false;
  let uncertain = false;
  let confirmationResolve = null;

  const sizeText = (size) => size < 1024 * 1024
    ? String(Math.max(1, Math.round(size / 1024))) + " КіБ"
    : (size / (1024 * 1024)).toFixed(1) + " МіБ";
  const showStatus = (message, kind = "") => {
    status.textContent = message;
    status.className = "status " + kind;
  };
  const confirmAction = ({title, description, fileName, cancelLabel, acceptLabel}) => {
    if (confirmationResolve) return Promise.resolve(false);
    confirmationTitle.textContent = title;
    confirmationDescription.textContent = description;
    confirmationFile.textContent = fileName || "";
    confirmationFile.hidden = !fileName;
    confirmationCancel.textContent = cancelLabel;
    confirmationAccept.textContent = acceptLabel;
    confirmationDialog.returnValue = "";
    const result = new Promise((resolve) => {
      confirmationResolve = resolve;
    });
    confirmationDialog.showModal();
    confirmationCancel.focus();
    return result;
  };
  const buttonText = (text) => { printButton.firstElementChild.textContent = text; };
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
    const payload = await response.json();
    if (!response.ok) {
      const error = new Error(payload.error || "Запит не виконано.");
      error.state = payload.state;
      error.printer = payload.printer;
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
    buttonText("Підготувати етикетку");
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
      showStatus(extension === "zpl" ? "Готовий ZPL-файл буде переданий як є." : "");
    } else if (file) {
      fileInput.value = "";
      showStatus(isLabel
        ? "Файл перевищує дозволений розмір 20 МіБ."
        : "Оберіть файл із розширенням PDF або ZPL.", "error");
    } else {
      showStatus("");
    }
    refreshControls();
  };
  const applyPrinter = (printer) => {
    profileRevision = printer.revision;
    document.querySelector("#printer-label").textContent = printer.name;
    document.querySelector("#printer-address").textContent = printer.host;
    document.querySelector("#connection-dot").classList.remove("offline");
    document.querySelector("#connection-dot").setAttribute("aria-label", "Налаштований профіль");
    for (const field of ["name", "host", "port", "dpi"]) {
      settings.elements.namedItem(field).value = String(printer[field]);
    }
  };
  const showProfileChange = (error) => {
    clearJob();
    if (error.printer) applyPrinter(error.printer);
    showStatus(error.message, "error");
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
        ? "Профіль збережено. Підготуйте файл для цього принтера."
        : "Профіль збережено. Роздільність: " + saved.printer.dpi + " dpi.", "success");
    } catch (error) {
      showStatus(error.message, "error");
    } finally {
      saving = false;
      refreshControls();
    }
  });

  const showPrepared = (job) => {
    activeJob = job;
    const {printer} = job;
    jobPrinter.textContent = "Принтер: " + printer.name + " · " + printer.host + " · TCP " + printer.port;
    if (job.type === "pdf") {
      previewPages.replaceChildren(...Array.from({ length: job.pages }, (_, index) => {
        const image = document.createElement("img");
        image.src = jobPath(job) + "/preview/" + (index + 1);
        image.alt = "Попередній перегляд етикетки " + (index + 1);
        return image;
      }));
      pageCount.textContent = job.pages + " · " + job.width_dots + " × " + job.height_dots
        + " точок · " + job.dpi + " dpi";
    } else {
      pageCount.textContent = "Готовий ZPL-файл";
    }
    previewSection.hidden = false;
    buttonText(job.pages > 1 ? "Друкувати (" + job.pages + ")" : "Друкувати етикетку");
    showStatus(job.type === "zpl"
      ? "Підтвердьте передачу довіреного ZPL на показаний принтер."
      : "Перевірте етикетки та принтер і підтвердьте передачу.");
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
          title: "Підтвердьте підготовку ZPL",
          description: "Готовий ZPL може містити команди, які змінюють стан принтера. Продовжуйте лише з довіреним файлом.",
          fileName: file.name,
          cancelLabel: "Скасувати",
          acceptLabel: "Підготувати",
        });
      } finally {
        confirming = false;
        refreshControls();
      }
      if (!accepted || file !== selectedFile || version !== selectionVersion || revision !== profileRevision) return;
    }
    preparing = true;
    refreshControls();
    buttonText("Готуємо файл…");
    showStatus("Файл готується.");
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
        buttonText("Підготувати етикетку");
        showStatus(error.message, "error");
      }
    } finally {
      preparing = false;
      refreshControls();
    }
  };
  const print = async () => {
    sending = true;
    refreshControls();
    buttonText("Передаємо…");
    showStatus("З’єднуємось із принтером. Не повторюйте завдання.");
    try {
      const result = await postJson(jobPath(activeJob) + "/print", {});
      if (result.state === "sent") {
        activeJob = null;
        fileInput.value = "";
        setFile(null);
        buttonText("Готово");
        showStatus("Передачу завершено. Перевірте етикетку на принтері.", "success");
      } else {
        uncertain = true;
        buttonText("Передається…");
        showStatus("Завдання вже передається. Перевірте принтер.");
      }
    } catch (error) {
      if (error.state === "profile_changed") {
        showProfileChange(error);
      } else if (error.state === "connection_failed" || error.state === "printer_busy") {
        showStatus(error.state === "printer_busy"
          ? "Інше завдання передається на принтер. Спробуйте ще раз за мить."
          : "З’єднання не встановлено. Перевірте адресу й доступність принтера. Завдання можна повторити.", "error");
        buttonText("Повторити передачу");
      } else if (error.state === "preparation_failed" || error.state === "expired") {
        clearJob();
        showStatus("Підготовлене завдання недоступне. Підготуйте файл повторно.", "error");
      } else {
        uncertain = true;
        showStatus("Результат передачі невідомий. Перевірте принтер перед повторним друком.", "error");
        buttonText("Перевірте принтер");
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
})();
