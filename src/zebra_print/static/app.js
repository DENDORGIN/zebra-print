(() => {
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const fileInput = document.querySelector("#label-file");
  const dropZone = document.querySelector("#drop-zone");
  const fileCard = document.querySelector("#file-card");
  const printButton = document.querySelector("#print-button");
  const status = document.querySelector("#status");
  const previewSection = document.querySelector("#preview-section");
  const previewPages = document.querySelector("#preview-pages");
  const pageCount = document.querySelector("#page-count");
  const settings = document.querySelector("#printer-settings");
  const settingsToggle = document.querySelector("#settings-toggle");
  let selectedFile = null;
  let activeJob = null;
  let preparing = false;

  const sizeText = (size) => size < 1024 * 1024
    ? String(Math.max(1, Math.round(size / 1024))) + " КіБ"
    : (size / (1024 * 1024)).toFixed(1) + " МіБ";
  const showStatus = (message, kind = "") => {
    status.textContent = message;
    status.className = "status " + kind;
  };
  const setFile = (file) => {
    selectedFile = file;
    activeJob = null;
    previewPages.replaceChildren();
    previewSection.hidden = true;
    if (!file) {
      fileCard.hidden = true;
      printButton.disabled = true;
      printButton.firstElementChild.textContent = "Підготувати етикетку";
      showStatus("");
      return;
    }
    const extension = file.name.split(".").pop().toLowerCase();
    if (!["pdf", "zpl"].includes(extension) || file.size > 20 * 1024 * 1024) {
      setFile(null);
      showStatus(extension === "pdf" || extension === "zpl"
        ? "Файл перевищує дозволений розмір 20 МіБ."
        : "Оберіть файл із розширенням PDF або ZPL.", "error");
      return;
    }
    document.querySelector("#file-name").textContent = file.name;
    document.querySelector("#file-size").textContent = sizeText(file.size);
    document.querySelector("#file-type").textContent = extension.toUpperCase();
    fileCard.hidden = false;
    printButton.disabled = false;
    printButton.firstElementChild.textContent = "Підготувати етикетку";
    showStatus(extension === "zpl" ? "Готовий ZPL-файл буде переданий як є." : "");
  };
  const postJson = async (path, body) => {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(body),
      cache: "no-store",
    });
    const payload = await response.json();
    if (!response.ok) {
      const error = new Error(payload.error || "Запит не виконано.");
      error.state = payload.state;
      throw error;
    }
    return payload;
  };

  fileInput.addEventListener("change", () => setFile(fileInput.files[0] || null));
  document.querySelector("#remove-file").addEventListener("click", () => {
    fileInput.value = "";
    setFile(null);
  });
  for (const eventName of ["dragenter", "dragover"]) {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.add("dragging");
    });
  }
  for (const eventName of ["dragleave", "drop"]) {
    dropZone.addEventListener(eventName, (event) => {
      event.preventDefault();
      dropZone.classList.remove("dragging");
    });
  }
  dropZone.addEventListener("drop", (event) => setFile(event.dataTransfer.files[0] || null));
  settingsToggle.addEventListener("click", () => {
    const expanded = settingsToggle.getAttribute("aria-expanded") === "true";
    settingsToggle.setAttribute("aria-expanded", String(!expanded));
    settings.hidden = expanded;
  });
  settings.addEventListener("submit", async (event) => {
    event.preventDefault();
    const values = new FormData(settings);
    try {
      const saved = await postJson("/settings/printer", {
        name: values.get("name"),
        host: values.get("host"),
        port: Number(values.get("port")),
        dpi: Number(values.get("dpi")),
      });
      document.querySelector("#printer-label").textContent = saved.name;
      document.querySelector("#printer-address").textContent = values.get("host");
      document.querySelector("#connection-dot").classList.remove("offline");
      document.querySelector("#connection-dot").setAttribute("aria-label", "Налаштований профіль");
      showStatus("Профіль збережено. Роздільність: " + saved.dpi + " dpi.", "success");
    } catch (error) {
      showStatus(error.message, "error");
    }
  });

  printButton.addEventListener("click", async () => {
    if (preparing) return;
    if (!activeJob) {
      if (!selectedFile) return;
      if (selectedFile.name.toLowerCase().endsWith(".zpl")
          && !window.confirm("Цей довірений ZPL-файл може містити команди принтера. Передати його як є?")) {
        return;
      }
      preparing = true;
      printButton.disabled = true;
      printButton.firstElementChild.textContent = "Готуємо файл…";
      showStatus("Файл готується. Передача на принтер ще не почалася.");
      try {
        const response = await fetch("/jobs", {
          method: "POST",
          headers: {
            "X-CSRF-Token": csrf,
            "X-Filename": encodeURIComponent(selectedFile.name),
            "Content-Type": "application/octet-stream",
          },
          body: selectedFile,
          cache: "no-store",
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || "Не вдалося підготувати файл.");
        activeJob = payload;
        if (payload.type === "pdf") {
          previewPages.replaceChildren(...Array.from({ length: payload.pages }, (_, index) => {
            const image = document.createElement("img");
            image.src = "/jobs/" + encodeURIComponent(payload.id) + "/preview/" + (index + 1);
            image.alt = "Попередній перегляд етикетки " + (index + 1);
            return image;
          }));
          const countText = payload.pages === 1 ? "сторінка" : "сторінок";
          pageCount.textContent = payload.pages + " " + countText + " · "
            + payload.width_dots + " × " + payload.height_dots + " точок · "
            + payload.dpi + " dpi";
          previewSection.hidden = false;
        } else {
          pageCount.textContent = "Готовий ZPL-файл";
          previewSection.hidden = false;
        }
        printButton.firstElementChild.textContent = payload.pages > 1
          ? "Друкувати " + payload.pages + " етикетки"
          : "Друкувати етикетку";
        printButton.disabled = false;
        showStatus(payload.type === "zpl"
          ? "Файл перевірено. Підтвердьте передачу на принтер."
          : "Перевірте попередній перегляд і підтвердьте передачу на принтер.");
      } catch (error) {
        printButton.firstElementChild.textContent = "Підготувати етикетку";
        showStatus(error.message, "error");
      } finally {
        preparing = false;
        printButton.disabled = !selectedFile;
      }
      return;
    }

    printButton.disabled = true;
    printButton.firstElementChild.textContent = "Передаємо…";
    showStatus("З’єднуємось із принтером. Не повторюйте завдання.");
    try {
      const result = await postJson("/jobs/" + encodeURIComponent(activeJob.id) + "/print", {});
      if (result.state === "sent") {
        showStatus("Передачу завершено. Перевірте етикетку на принтері.", "success");
        activeJob = null;
        printButton.firstElementChild.textContent = "Готово";
        selectedFile = null;
        fileInput.value = "";
        fileCard.hidden = true;
      } else {
        showStatus("Завдання вже передається. Перевірте його стан.", "success");
        printButton.firstElementChild.textContent = "Передається…";
      }
    } catch (error) {
      if (error.state === "connection_failed" || error.state === "printer_busy") {
        const message = error.state === "printer_busy"
          ? "Інше завдання передається на принтер. Спробуйте ще раз за мить."
          : "З’єднання не встановлено. Перевірте адресу й доступність принтера. Завдання можна повторити.";
        showStatus(message, "error");
        printButton.firstElementChild.textContent = "Повторити передачу";
        printButton.disabled = false;
      } else {
        showStatus("Результат передачі невідомий. Перевірте принтер перед повторним друком.", "error");
        printButton.firstElementChild.textContent = "Перевірити принтер";
      }
    }
  });
})();
