const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const {webcrypto} = require("node:crypto");

const app = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.js"), "utf8");
const template = fs.readFileSync(path.join(__dirname, "../src/zebra_print/templates/index.html"), "utf8");
const stylesheet = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.css"), "utf8");

test("all locale catalogs have matching keys and interpolation parameters", () => {
  const languages = ["en", "pl", "de", "fr", "es", "uk"];
  const catalogs = languages.map((language) => JSON.parse(
    fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/i18n", language + ".json"), "utf8"),
  ));
  const keys = Object.keys(catalogs[0]).sort();
  for (const catalog of catalogs.slice(1)) assert.deepEqual(Object.keys(catalog).sort(), keys);
  for (const key of keys) {
    const expected = [...catalogs[0][key].matchAll(/\{([A-Za-z0-9_]+)\}/g)].map((match) => match[1]).sort();
    for (const catalog of catalogs.slice(1)) {
      const actual = [...catalog[key].matchAll(/\{([A-Za-z0-9_]+)\}/g)].map((match) => match[1]).sort();
      assert.deepEqual(actual, expected, `${key} placeholders`);
    }
  }
});

test("home page separates accessible print and layout tabs", () => {
  assert.match(template, /role="tablist"/);
  assert.match(template, /role="tab"/);
  assert.match(template, /aria-controls="ready-panel"/);
  assert.match(template, /aria-controls="templates-panel"/);
  assert.match(template, /id="ready-template-add"/);
  assert.match(template, /id="template-save-as"/);
  assert.match(template, /id="editor-center"[^>]*type="button"[^>]*data-i18n="editor\.center"/);
  assert.match(template, /id="editor-add-image"[^>]*type="button"[^>]*data-i18n="editor\.add_image"/);
  assert.match(template, /class="editor-image-help"[^>]*data-i18n="editor\.image_help"/);
  assert.match(template, /id="editor-preview-board"[^>]*role="img"/);
  assert.match(template, /<img id="editor-preview-image" class="editor-preview-image" alt="" hidden>/);
  assert.match(template, /id="editor-preview-status"[^>]*role="status"[^>]*aria-live="polite"/);
  assert.match(template, /id="editor-pdf-download"[^>]*class="secondary-button"[^>]*type="button"[^>]*data-i18n="editor\.pdf_download"/);
  assert.match(template, /id="editor-pdf-status"[^>]*class="status editor-pdf-status"[^>]*role="status"[^>]*aria-live="polite"/);
  assert.match(stylesheet, /\.template-actions \{ display: flex; flex-wrap: wrap;/);
  assert.match(template, /id="media-manager-heading"[^>]*data-i18n="media\.manage_heading"/);
  assert.match(template, /id="media-manager-status"[^>]*role="status"[^>]*aria-live="polite"/);
  assert.match(stylesheet, /\.media-manager \{ display: grid;[^}]*border-top:/);
  assert.match(stylesheet, /\.media-dimensions \{ display: grid; grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);/);
  assert.match(stylesheet, /\.secondary-button:disabled \{ cursor: not-allowed;/);
  assert.match(stylesheet, /\.confirmation-details th, \.confirmation-details td \{/);
  assert.match(template, /id="confirmation-details" class="confirmation-details" hidden/);
  assert.match(stylesheet, /\.editor-preview-board \{[^}]*width: min\(100%,/);
  assert.match(stylesheet, /\.editor-preview-elements \{ overflow: hidden;/);
  assert.match(stylesheet, /@media \(max-width: 360px\) \{\s*\.editor-toolbar \{ display: grid; grid-template-columns: minmax\(0, 1fr\); \}\s*\.editor-toolbar button \{ width: 100%; \}/);
  assert.doesNotMatch(template, /id="editor-prepare"/);
});

const MEDIA_DIMENSIONS = {
  "100x150": [100, 150], "40x25": [40, 25], "32x25": [32, 25],
  "57x43": [57, 43], "50x30": [50, 30], "custom-size": [60, 40],
};

async function fixture(existingSessionStorage = null, savedTemplates = [], {
  deferPreview = false, customMedia = [], printerMediaId = "100x150",
} = {}) {
  const elements = new Map();
  const requests = [];
  const previewRequests = [];
  const pdfRequests = [];
  const downloads = [];
  const revokedObjectUrls = [];
  const templates = savedTemplates;
  const mediaProfiles = Object.entries(MEDIA_DIMENSIONS).filter(([id]) => id !== "custom-size").map(([id, [width_mm, height_mm]]) => ({
    id, name: `${width_mm} × ${height_mm} mm`, width_mm, height_mm, builtin: true, in_use: false,
  }));
  mediaProfiles.push(...customMedia);
  const [printerWidth, printerHeight] = MEDIA_DIMENSIONS[printerMediaId] || [100, 150];
  const printer = {
    name: "Synthetic receiver", host: "127.0.0.1", port: 19010, dpi: 203,
    media_id: printerMediaId, media_width_mm: printerWidth, media_height_mm: printerHeight, revision: "a",
  };
  let activeElement = null;
  const savedSession = new Map();
  const sessionStorage = existingSessionStorage || {
    getItem(key) { return savedSession.get(key) ?? null; },
    setItem(key, value) { savedSession.set(key, String(value)); },
    removeItem(key) { savedSession.delete(key); },
    keys() { return [...savedSession.keys()]; },
  };

  function makeElement(selector) {
    return {
      selector, textContent: "", firstElementChild: {textContent: ""}, events: {}, files: [], children: [], attributes: {},
      content: selector.includes("printer-revision") ? "a" : "test-csrf", value: "", hidden: false, disabled: false, dataset: {},
      style: {setProperty(name, value) { this[name] = value; }},
      isConnected: true,
      classList: {add() {}, remove() {}},
      querySelector(query) {
        if (query.startsWith("[data-queue-action=")) {
          const value = query.match(/data-queue-action="([^"]+)"/)?.[1];
          const visit = (node) => node.attributes?.["data-queue-action"] === value
            ? node : node.children?.map(visit).find(Boolean);
          return this.children.map(visit).find(Boolean) || null;
        }
        return element(query);
      },
      replaceChildren(...children) { this.children = children; },
      appendChild(child) { this.children.push(child); return child; },
      addEventListener(name, callback) {
        this.events[name] = (...args) => {
          if (name === "click" && !this.disabled) this.focus();
          return callback(...args);
        };
      },
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; if (name === "src") this.src = ""; },
      getAttribute(name) { return this.attributes[name] ?? (name === "aria-expanded" ? "false" : null); },
      focus() { activeElement = this; },
      click() {
        if (this.disabled) return;
        if (this.download) downloads.push({href: this.href, download: this.download});
        this.events.click?.();
      },
      remove() { this.isConnected = false; },
      showModal() { this.open = true; this.showCount = (this.showCount || 0) + 1; },
      close(value = "") {
        this.open = false;
        this.returnValue = value;
        this.events.close?.();
      },
      cancel() { this.close(""); },
    };
  }

  function element(selector) {
    if (elements.has(selector)) return elements.get(selector);
    const item = makeElement(selector);
    if (selector === "#printer-settings") {
      item.elements = {namedItem: (name) => element(name === "media_id" ? "#printer-media" : "#printer-" + name)};
    }
    if (selector === "#language-select") item.value = "browser";
    if (selector === "#printer-media") item.value = "40x25";
    if (selector === "#editor-media") {
      item.value = "40x25";
      Object.defineProperty(item, "selectedOptions", {get() {
        const [widthMm, heightMm] = MEDIA_DIMENSIONS[this.value] || [];
        return [{dataset: {widthMm: String(widthMm), heightMm: String(heightMm)}}];
      }});
    }
    if (selector === "#connection-dot") item.attributes["data-configured"] = "false";
    elements.set(selector, item);
    return item;
  }

  const document = {
    querySelector: element,
    querySelectorAll: () => [],
    createElement: (tag) => makeElement(tag),
    documentElement: {lang: "uk"},
    body: makeElement("body"),
  };
  Object.defineProperty(document, "activeElement", {get: () => activeElement});
  vm.runInNewContext(app, {
    document,
    queueMicrotask,
    // The 15 s PDF export deadline is shortened so tests can observe aborts quickly.
    setTimeout: (callback, delay, ...args) => globalThis.setTimeout(callback, delay === 15000 ? 5 : delay, ...args),
    clearTimeout,
    AbortController: globalThis.AbortController,
    URL: {
      createObjectURL: () => "blob:editor-preview-" + (previewRequests.length),
      revokeObjectURL(url) { revokedObjectUrls.push(url); },
    },
    crypto: webcrypto,
    FormData: function() {
      return {get: (name) => ({
        name: "Synthetic receiver", host: "127.0.0.1", port: "19010", dpi: "203", media_id: element("#printer-media").value,
      })[name]};
    },
    fetch(url, options = {}) {
      if (url === "/labels/preview") {
        const request = {url, method: options.method, body: options.body, headers: options.headers || {}};
        previewRequests.push(request);
        if (deferPreview) {
          return new Promise((resolve) => {
            request.respond = (image = {}, status = 200) => resolve({
              ok: status >= 200 && status < 300,
              blob: async () => image,
              json: async () => image,
            });
          });
        }
        return Promise.resolve({ok: true, blob: async () => ({})});
      }
      if (url === "/labels/pdf") {
        const request = {url, method: options.method, body: options.body, headers: options.headers || {}, signal: options.signal};
        pdfRequests.push(request);
        return new Promise((resolve, reject) => {
          request.respond = (blob = {}, status = 200, payload = blob, headers = {}) => resolve({
            ok: status >= 200 && status < 300,
            status,
            blob: async () => blob,
            json: async () => payload,
            headers: {get: (name) => headers[String(name).toLowerCase()] || null},
          });
          request.fail = (error) => reject(error);
          if (options.signal) {
            options.signal.addEventListener("abort", () => {
              reject(Object.assign(new Error("The operation was aborted."), {name: "AbortError"}));
            });
          }
        });
      }
      if (url.startsWith("/i18n/")) {
        const language = path.basename(url, ".json");
        const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/i18n", language + ".json"), "utf8"));
        return Promise.resolve({ok: true, json: async () => catalog});
      }
      if (url === "/media" && (!options.method || options.method === "GET")) {
        const media = mediaProfiles.map((item) => ({
          ...item,
          in_use: item.id === printer.media_id || templates.some((templateRecord) => templateRecord.media_id === item.id),
        }));
        return Promise.resolve({ok: true, json: async () => ({media})});
      }
      if (url === "/templates" && (!options.method || options.method === "GET")) {
        return Promise.resolve({ok: true, json: async () => ({
          templates: templates.map(({id, name, media_id, updated_at, elements}) => ({
            id, name, media_id, updated_at, printable: Array.isArray(elements) && elements.length > 0,
          })), errors: [],
        })});
      }
      if (url.startsWith("/templates/") && options.method === "GET") {
        const record = templates.find((item) => item.id === decodeURIComponent(url.split("/").at(-1)));
        return Promise.resolve({ok: Boolean(record), status: record ? 200 : 404, json: async () => record || {}});
      }
      return new Promise((resolve, reject) => {
        requests.push({url, method: options.method || "GET", body: options.body, headers: options.headers || {}, respond(data, status = 200) {
          if (url === "/templates" && options.method === "POST" && status < 300) {
            templates.push(data);
          } else if (url.startsWith("/templates/") && options.method === "PUT" && status < 300) {
            const index = templates.findIndex((item) => item.id === data.id);
            if (index >= 0) templates[index] = data;
          } else if (url.startsWith("/templates/") && options.method === "DELETE" && status < 300) {
            const id = url.split("/").at(-1);
            const index = templates.findIndex((item) => item.id === id);
            if (index >= 0) templates.splice(index, 1);
          } else if (url === "/media" && options.method === "POST" && status < 300) {
            mediaProfiles.push({...data, builtin: false, in_use: false});
          } else if (url.startsWith("/media/") && options.method === "PUT" && status < 300) {
            const id = decodeURIComponent(url.split("/").at(-1));
            const index = mediaProfiles.findIndex((item) => item.id === id);
            if (index >= 0) mediaProfiles[index] = {...mediaProfiles[index], ...data};
          } else if (url.startsWith("/media/") && options.method === "DELETE" && status < 300) {
            const id = decodeURIComponent(url.split("/").at(-1));
            const index = mediaProfiles.findIndex((item) => item.id === id);
            if (index >= 0) mediaProfiles.splice(index, 1);
          } else if (url === "/settings/printer" && options.method === "POST" && status < 300) {
            printer.media_id = JSON.parse(options.body).media_id;
          }
          resolve({ok: status >= 200 && status < 300, status, json: async () => data});
        }, reject});
      });
    },
    sessionStorage,
  });
  await new Promise((resolve) => setImmediate(resolve));
  const button = element("#print-button");
  const input = element("#label-file");
  const choose = (name, contents) => {
    input.files = [{ name, contents, size: contents.length }];
    input.events.change();
  };
  const chooseFiles = (...files) => {
    input.files = files.map(({name, contents}) => ({name, contents, size: contents.length}));
    input.events.change();
  };
  const remove = () => element("#remove-file").events.click();
  const prepared = (id, type = "zpl", pages = 1) => ({id, pages, type, printer, width_dots: 800, height_dots: 1200, dpi: 203});
  return {
    element, button, input, choose, chooseFiles, remove, prepared, requests, previewRequests, pdfRequests,
    downloads, revokedObjectUrls, document, sessionStorage, mediaProfiles,
    printer,
    dialog: element("#confirmation-dialog"),
    cancelConfirmation: element("#confirmation-cancel"),
    acceptConfirmation: element("#confirmation-accept"),
  };
}

const nextTurn = () => new Promise((resolve) => setImmediate(resolve));
const rowCopyInput = (row) => row.children[1].children[0].children[0];

test("custom media controls update both selectors, retain failed input, and support CRUD", async () => {
  const ui = await fixture();
  await nextTurn();
  ui.element("#media-new").events.click();
  assert.equal(ui.document.activeElement, ui.element("#media-name"));
  ui.element("#media-name").value = "Custom roll";
  ui.element("#media-width").value = "60";
  ui.element("#media-height").value = "40";

  const creating = ui.element("#media-save").events.click();
  const createRequest = ui.requests.at(-1);
  assert.equal(createRequest.url, "/media");
  assert.equal(createRequest.method, "POST");
  assert.deepEqual(JSON.parse(createRequest.body), {name: "Custom roll", width_mm: 60, height_mm: 40});
  createRequest.respond({id: "custom-size", name: "Custom roll", width_mm: 60, height_mm: 40, builtin: false, in_use: false}, 201);
  await creating;
  assert.ok(ui.element("#printer-media").children.some((option) => option.value === "custom-size"));
  assert.ok(ui.element("#editor-media").children.some((option) => option.value === "custom-size"));
  ui.element("#editor-media").value = "custom-size";
  assert.deepEqual(ui.element("#editor-media").selectedOptions[0].dataset, {widthMm: "60", heightMm: "40"});

  ui.element("#media-manager-select").value = "custom-size";
  ui.element("#media-manager-select").events.change();
  ui.element("#media-name").value = "Keep this name";
  ui.element("#media-width").value = "61";
  ui.element("#media-height").value = "41";
  const failedUpdate = ui.element("#media-save").events.click();
  const updateRequest = ui.requests.at(-1);
  assert.equal(updateRequest.method, "PUT");
  updateRequest.respond({error_code: "error.media_invalid"}, 400);
  await failedUpdate;
  assert.equal(ui.element("#media-name").value, "Keep this name");
  assert.equal(ui.element("#media-width").value, "61");
  assert.equal(ui.element("#media-height").value, "41");
  assert.match(ui.element("#media-manager-status").className, /\bstatus\b/);
  assert.match(ui.element("#media-manager-status").className, /\berror\b/);

  const deletion = ui.element("#media-delete").events.click();
  await nextTurn();
  assert.equal(ui.dialog.open, true);
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const deleteRequest = ui.requests.at(-1);
  assert.equal(deleteRequest.method, "DELETE");
  deleteRequest.respond({deleted: true});
  await deletion;
  assert.equal(ui.mediaProfiles.some((media) => media.id === "custom-size"), false);
  assert.equal(ui.element("#media-name").value, "");
});

test("custom media becomes deletable after the printer profile stops using it", async () => {
  const ui = await fixture(null, [], {
    customMedia: [{id: "custom-size", name: "Custom roll", width_mm: 60, height_mm: 40, builtin: false}],
  });
  ui.element("#media-manager-select").value = "custom-size";
  ui.element("#media-manager-select").events.change();

  ui.element("#printer-media").value = "custom-size";
  const saving = ui.element("#printer-settings").events.submit({preventDefault() {}});
  const customProfileRequest = ui.requests.at(-1);
  assert.equal(JSON.parse(customProfileRequest.body).media_id, "custom-size");
  customProfileRequest.respond({printer: {
    ...ui.printer, media_id: "custom-size", media_width_mm: 60, media_height_mm: 40, revision: "b",
  }});
  await saving;
  assert.equal(ui.element("#media-delete").disabled, true);

  ui.element("#printer-media").value = "40x25";
  const changing = ui.element("#printer-settings").events.submit({preventDefault() {}});
  const builtInProfileRequest = ui.requests.at(-1);
  assert.equal(JSON.parse(builtInProfileRequest.body).media_id, "40x25");
  builtInProfileRequest.respond({printer: {
    ...ui.printer, media_id: "40x25", media_width_mm: 40, media_height_mm: 25, revision: "c",
  }});
  await changing;
  assert.equal(ui.element("#media-delete").disabled, false);
});

test("saving a layout that uses custom media locks its deletion", async () => {
  const ui = await fixture(null, [], {
    customMedia: [{id: "custom-size", name: "Custom roll", width_mm: 60, height_mm: 40, builtin: false}],
  });
  ui.element("#media-manager-select").value = "custom-size";
  ui.element("#media-manager-select").events.change();
  assert.equal(ui.element("#media-delete").disabled, false);

  ui.element("#editor-media").value = "custom-size";
  ui.element("#editor-add-text").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  fieldset.children[1].children[1].value = "Synthetic";
  ui.element("#template-name").value = "Custom layout";
  const saving = ui.element("#template-save").events.click();
  const request = ui.requests.at(-1);
  assert.equal(request.url, "/templates");
  assert.equal(JSON.parse(request.body).media_id, "custom-size");
  request.respond({
    id: "custom-template", name: "Custom layout", media_id: "custom-size",
    elements: [{type: "text", value: "Synthetic", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
  }, 201);
  await saving;

  assert.equal(ui.element("#media-delete").disabled, true);
});

test("custom media becomes deletable after the saved layout using it is deleted", async () => {
  const template = {
    id: "custom-template", name: "Custom label", media_id: "custom-size", updated_at: "2026-12-25T12:00:00Z",
    elements: [{type: "text", value: "Synthetic", x_mm: 1, y_mm: 1, width_mm: 20, height_mm: 8}],
  };
  const ui = await fixture(null, [template], {
    customMedia: [{id: "custom-size", name: "Custom roll", width_mm: 60, height_mm: 40, builtin: false}],
  });
  ui.element("#media-manager-select").value = "custom-size";
  ui.element("#media-manager-select").events.change();
  assert.equal(ui.element("#media-delete").disabled, true);

  ui.element("#library-select").value = template.id;
  ui.element("#library-select").events.change();
  const deleting = ui.element("#template-delete").events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const request = ui.requests.at(-1);
  assert.equal(request.method, "DELETE");
  request.respond({deleted: true});
  await deleting;

  assert.equal(ui.element("#media-delete").disabled, false);
});

const batchPayload = (id, state, attempt, items) => ({
  id,
  state,
  attempt,
  items: items.map((item) => ({
    job_id: item.job_id,
    template_id: item.template_id || null,
    template_revision: item.template_revision || null,
    printer: item.printer || null,
    type: item.type,
    pages: item.pages,
    copies: item.copies,
    sent: item.sent || 0,
    skipped: item.skipped || 0,
    unknown: Boolean(item.unknown),
    state: item.state || "queued",
  })),
  total_copies: items.reduce((sum, item) => sum + item.copies, 0),
  sent_copies: items.reduce((sum, item) => sum + (item.sent || 0), 0),
  skipped_copies: items.reduce((sum, item) => sum + (item.skipped || 0), 0),
  unknown_copies: items.filter((item) => item.unknown).length,
});

test("queue appends files in order, validates copies, and supports keyboard reorder and removal", async () => {
  const ui = await fixture();
  ui.chooseFiles(
    {name: "first.pdf", contents: "pdf-one"},
    {name: "second.zpl", contents: "^XA^XZ"},
  );
  let rows = ui.element("#queue-items").children;
  assert.equal(rows.length, 2);
  assert.equal(rows[0].children[0].children[0].textContent, "first.pdf");
  assert.equal(rows[1].children[0].children[0].textContent, "second.zpl");
  assert.equal(rowCopyInput(rows[0]).getAttribute("aria-label"), "Копії 1");
  assert.equal(rowCopyInput(rows[0]).min, "1");
  assert.equal(rowCopyInput(rows[0]).max, "10");

  rowCopyInput(rows[1]).value = "11";
  rowCopyInput(rows[1]).events.input();
  assert.equal(ui.button.disabled, true);
  rowCopyInput(rows[1]).value = "3";
  rowCopyInput(rows[1]).events.input();
  assert.equal(ui.button.disabled, false);

  rows[1].children[1].children[1].events.click();
  rows = ui.element("#queue-items").children;
  assert.equal(rows[0].children[0].children[0].textContent, "second.zpl");
  assert.equal(ui.document.activeElement.getAttribute("data-queue-action"), "down-2");
  assert.equal(rowCopyInput(rows[0]).value, "3");

  rows[0].children[1].children[3].events.click();
  assert.equal(ui.element("#queue-items").hidden, true);
  assert.equal(ui.element("#file-name").textContent, "first.pdf");
  assert.match(ui.element("#queue-summary").textContent, /Позицій: 1/);

  ui.chooseFiles(...Array.from({length: 10}, (_, index) => ({
    name: `overflow-${index}.zpl`, contents: "^XA^XZ",
  })));
  rows = ui.element("#queue-items").children;
  assert.equal(rows.length, 10);
  assert.equal(rows[0].children[0].children[0].textContent, "first.pdf");
  assert.equal(rows.some((row) => row.children[0].children[0].textContent === "overflow-9.zpl"), false);
  assert.equal(ui.element("#status").className, "status error");
});

test("mixed queue prepares sequentially, confirms summary, and starts in displayed order", async () => {
  const ui = await fixture();
  ui.chooseFiles(
    {name: "pages.pdf", contents: "synthetic PDF"},
    {name: "trusted.zpl", contents: "^XA^XZ"},
  );
  let rows = ui.element("#queue-items").children;
  rowCopyInput(rows[0]).value = "2";
  rowCopyInput(rows[0]).events.input();
  rowCopyInput(rows[1]).value = "3";
  rowCopyInput(rows[1]).events.input();

  const preparing = ui.button.events.click();
  assert.equal(ui.requests[0].url, "/jobs");
  ui.requests[0].respond(ui.prepared("pdf-job", "pdf", 2));
  await nextTurn();
  assert.equal(ui.dialog.open, true);
  assert.equal(ui.element("#confirmation-file").textContent, "trusted.zpl");
  ui.acceptConfirmation.events.click();
  await nextTurn();
  assert.equal(ui.requests[1].url, "/jobs");
  ui.requests[1].respond(ui.prepared("zpl-job"));
  await preparing;
  rows = ui.element("#queue-items").children;
  assert.equal(rows[0].children[0].children[2].textContent, "Переглянути PDF, позиція 1");
  rows[0].children[0].children[2].events.click();
  assert.equal(ui.element("#preview-section").hidden, false);
  assert.equal(ui.element("#preview-pages").children.length, 2);
  assert.match(ui.element("#queue-summary").textContent, /відомо етикеток PDF: 4/);

  const printing = ui.button.events.click();
  assert.equal(ui.dialog.open, true);
  assert.equal(ui.element("#confirmation-title").textContent, "Перевірте чергу друку");
  assert.equal(ui.element("#confirmation-file").hidden, true);
  const detailRows = ui.element("#confirmation-details").children[0].children[0].children;
  assert.deepEqual(detailRows.map((row) => row.children.map((cell) => cell.textContent)), [
    ["Позицій у черзі", "2"],
    ["Копії", "5"],
    ["Відомо етикеток PDF", "4"],
    ["Файлів ZPL (кількість етикеток невідома)", "1"],
    ["Принтер", "Synthetic receiver"],
    ["IP-адреса або ім’я в мережі", "127.0.0.1:19010"],
    ["Роздільність", "203 dpi"],
    ["Розмір носія", "100 × 150 мм"],
  ]);
  ui.acceptConfirmation.events.click();
  await nextTurn();
  assert.equal(ui.requests[2].url, "/batches");
  const createRequest = JSON.parse(ui.requests[2].body);
  const batchId = createRequest.id;
  assert.match(batchId, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.deepEqual(createRequest.items, [
    {job_id: "pdf-job", copies: 2}, {job_id: "zpl-job", copies: 3},
  ]);
  ui.requests[2].respond(batchPayload(batchId, "ready", 0, [
    {job_id: "pdf-job", type: "pdf", pages: 2, copies: 2},
    {job_id: "zpl-job", type: "zpl", pages: 1, copies: 3},
  ]));
  await nextTurn();
  assert.equal(ui.requests[3].url, `/batches/${batchId}/start`);
  assert.deepEqual(JSON.parse(ui.requests[3].body), {attempt: 1});
  ui.requests[3].respond(batchPayload(batchId, "sent", 1, [
    {job_id: "pdf-job", type: "pdf", pages: 2, copies: 2, sent: 2, state: "sent"},
    {job_id: "zpl-job", type: "zpl", pages: 1, copies: 3, sent: 3, state: "sent"},
  ]));
  await printing;
  assert.equal(ui.sessionStorage.getItem("zebra-print.batch"), batchId);
  assert.deepEqual(ui.sessionStorage.keys(), ["zebra-print.batch"]);
  assert.match(ui.element("#status").textContent, /TCP-передачу завершено для 5 із 5 копій/);
});

test("uncertain queue copies are not retried until the user confirms a skip", async () => {
  const ui = await fixture();
  ui.choose("two-copies.pdf", "synthetic PDF");
  ui.element("#copy-count").value = "2";
  ui.element("#copy-count").events.input();
  const preparing = ui.button.events.click();
  ui.requests[0].respond(ui.prepared("two-copy-job", "pdf", 1));
  await preparing;

  const printing = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const batchId = JSON.parse(ui.requests[1].body).id;
  ui.requests[1].respond(batchPayload(batchId, "ready", 0, [
    {job_id: "two-copy-job", type: "pdf", pages: 1, copies: 2},
  ]));
  await nextTurn();
  ui.requests[2].respond({
    error: "unknown", error_code: "error.send_unknown", state: "unknown",
    batch: batchPayload(batchId, "unknown", 1, [
      {job_id: "two-copy-job", type: "pdf", pages: 1, copies: 2, unknown: true, state: "unknown"},
    ]),
  }, 503);
  await printing;
  assert.equal(ui.requests.length, 3);
  assert.equal(ui.element("#skip-unknown").hidden, false);

  const canceledSkip = ui.element("#skip-unknown").events.click();
  ui.cancelConfirmation.events.click();
  await canceledSkip;
  assert.equal(ui.requests.length, 3);

  const skip = ui.element("#skip-unknown").events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  assert.equal(ui.requests[3].url, `/batches/${batchId}/start`);
  assert.deepEqual(JSON.parse(ui.requests[3].body), {attempt: 2, skip_unknown: true});
  ui.requests[3].respond(batchPayload(batchId, "sent", 2, [
    {job_id: "two-copy-job", type: "pdf", pages: 1, copies: 2, sent: 1, skipped: 1, state: "skipped"},
  ]));
  await skip;
  assert.equal(ui.requests.length, 4);
});

test("reloading restores only the opaque batch ID and never starts a transfer", async () => {
  const first = await fixture();
  first.sessionStorage.setItem("zebra-print.batch", "saved-batch-id");
  const ui = await fixture(first.sessionStorage);
  assert.equal(ui.requests[0].url, "/batches/saved-batch-id");
  ui.requests[0].respond(batchPayload("saved-batch-id", "connection_failed", 1, [
    {job_id: "job-a", type: "pdf", pages: 1, copies: 2},
    {job_id: "job-b", type: "zpl", pages: 1, copies: 1},
  ]));
  await nextTurn();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.button.firstElementChild.textContent, "Продовжити чергу");
  assert.equal(ui.element("#queue-items").children[0].children[0].children[0].textContent, "Позиція черги 1");
  assert.deepEqual(ui.sessionStorage.keys(), ["zebra-print.batch"]);
});

test("a lost batch-creation response is recovered by ID without starting the print", async () => {
  const ui = await fixture();
  ui.choose("label.pdf", "synthetic PDF");
  ui.element("#copy-count").value = "2";
  ui.element("#copy-count").events.input();
  const preparing = ui.button.events.click();
  ui.requests[0].respond(ui.prepared("recoverable-job", "pdf", 1));
  await preparing;

  const confirming = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const batchId = JSON.parse(ui.requests[1].body).id;
  assert.equal(ui.sessionStorage.getItem("zebra-print.batch"), batchId);
  ui.requests[1].reject(new Error("connection dropped after create"));
  await nextTurn();
  assert.equal(ui.requests[2].url, `/batches/${batchId}`);
  ui.requests[2].respond(batchPayload(batchId, "ready", 0, [
    {job_id: "recoverable-job", type: "pdf", pages: 1, copies: 2},
  ]));
  await confirming;
  assert.equal(ui.requests.length, 3);
  assert.equal(ui.element("#status").textContent, "Стан черги завантажено із сервера. Друк автоматично не запускався.");

  const resumed = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  assert.equal(ui.requests[3].url, `/batches/${batchId}/start`);
  assert.deepEqual(JSON.parse(ui.requests[3].body), {attempt: 1});
  ui.requests[3].respond(batchPayload(batchId, "sent", 1, [
    {job_id: "recoverable-job", type: "pdf", pages: 1, copies: 2, sent: 2, state: "sent"},
  ]));
  await resumed;
  assert.equal(ui.requests.length, 4);
});

test("active queue status polls TCP progress without repeating the start request", async () => {
  const ui = await fixture();
  ui.choose("two-labels.pdf", "synthetic PDF");
  ui.element("#copy-count").value = "2";
  ui.element("#copy-count").events.input();
  const preparing = ui.button.events.click();
  ui.requests[0].respond(ui.prepared("progress-job", "pdf", 1));
  await preparing;

  const printing = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const batchId = JSON.parse(ui.requests[1].body).id;
  ui.requests[1].respond(batchPayload(batchId, "ready", 0, [
    {job_id: "progress-job", type: "pdf", pages: 1, copies: 2},
  ]));
  await nextTurn();
  await new Promise((resolve) => setTimeout(resolve, 550));
  assert.equal(ui.requests[3].url, `/batches/${batchId}`);
  ui.requests[3].respond(batchPayload(batchId, "sending", 1, [
    {job_id: "progress-job", type: "pdf", pages: 1, copies: 2, sent: 1, state: "sending"},
  ]));
  await nextTurn();
  assert.equal(ui.element("#status").textContent, "Передано 1 із 2 копій.");
  assert.equal(ui.requests.filter((request) => request.url.endsWith("/start")).length, 1);

  ui.requests[2].respond(batchPayload(batchId, "sent", 1, [
    {job_id: "progress-job", type: "pdf", pages: 1, copies: 2, sent: 2, state: "sent"},
  ]));
  await printing;
  assert.equal(ui.requests.filter((request) => request.url.endsWith("/start")).length, 1);
});

test("an expired server batch clears its ID and requires fresh preparation", async () => {
  const ui = await fixture();
  ui.choose("restart-recovery.pdf", "synthetic PDF");
  ui.element("#copy-count").value = "2";
  ui.element("#copy-count").events.input();
  const preparing = ui.button.events.click();
  ui.requests[0].respond(ui.prepared("expired-job", "pdf", 1));
  await preparing;

  const printing = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const batchId = JSON.parse(ui.requests[1].body).id;
  ui.requests[1].respond(batchPayload(batchId, "ready", 0, [
    {job_id: "expired-job", type: "pdf", pages: 1, copies: 2},
  ]));
  await nextTurn();
  ui.requests[2].respond({
    error: "expired", error_code: "error.batch_not_found", state: "expired",
  }, 404);
  await printing;
  await nextTurn();
  assert.deepEqual(ui.sessionStorage.keys(), []);
  assert.equal(ui.button.firstElementChild.textContent, "Підготувати чергу");
  assert.equal(ui.requests.filter((request) => request.url.endsWith("/start")).length, 1);

  const reprepare = ui.button.events.click();
  const newJobRequest = ui.requests.at(-1);
  assert.equal(newJobRequest.url, "/jobs");
  newJobRequest.respond(ui.prepared("fresh-after-restart", "pdf", 1));
  await reprepare;
  assert.equal(ui.requests.filter((request) => request.url.endsWith("/start")).length, 1);
  assert.equal(ui.element("#status").textContent, "Усі позиції черги підготовлено. Перед продовженням перевірте принтер, порядок, кількість копій і відому кількість етикеток PDF.");
});

test("an expired job in a retained batch preserves progress and replaces only pending items", async () => {
  const ui = await fixture();
  ui.chooseFiles(
    {name: "completed.pdf", contents: "synthetic completed PDF"},
    {name: "remaining.pdf", contents: "synthetic remaining PDF"},
  );
  let rows = ui.element("#queue-items").children;
  rowCopyInput(rows[1]).value = "2";
  rowCopyInput(rows[1]).events.input();

  const preparing = ui.button.events.click();
  ui.requests[0].respond(ui.prepared("completed-job", "pdf", 1));
  await nextTurn();
  ui.requests[1].respond(ui.prepared("expired-job", "pdf", 1));
  await preparing;

  const printing = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const batchId = JSON.parse(ui.requests[2].body).id;
  const queuedItems = [
    {job_id: "completed-job", type: "pdf", pages: 1, copies: 1},
    {job_id: "expired-job", type: "pdf", pages: 1, copies: 2},
  ];
  ui.requests[2].respond(batchPayload(batchId, "ready", 0, queuedItems));
  await nextTurn();
  ui.requests[3].respond({
    error: "connection_failed", error_code: "error.connection_failed", state: "connection_failed",
    batch: batchPayload(batchId, "connection_failed", 1, [
      {...queuedItems[0], sent: 1, state: "sent"},
      {...queuedItems[1], sent: 1, state: "connection_failed"},
    ]),
  }, 503);
  await printing;

  const retrying = ui.button.events.click();
  assert.deepEqual(JSON.parse(ui.requests[4].body), {attempt: 2});
  ui.requests[4].respond({
    error: "batch_not_found", error_code: "error.batch_not_found", state: "expired",
    batch: batchPayload(batchId, "expired", 1, [
      {...queuedItems[0], sent: 1, state: "sent"},
      {...queuedItems[1], sent: 1, state: "expired"},
    ]),
  }, 404);
  await retrying;

  assert.deepEqual(ui.sessionStorage.keys(), ["zebra-print.batch"]);
  assert.equal(ui.sessionStorage.getItem("zebra-print.batch"), batchId);
  assert.equal(ui.button.firstElementChild.textContent, "Підготувати решту файлів");
  const reprepare = ui.button.events.click();
  assert.equal(ui.requests[5].url, "/jobs");
  assert.equal(ui.requests[5].body.name, "remaining.pdf");
  ui.requests[5].respond(ui.prepared("fresh-job", "pdf", 1));
  await nextTurn();
  assert.equal(ui.requests[6].url, `/batches/${batchId}/replace`);
  assert.deepEqual(JSON.parse(ui.requests[6].body), {items: [{index: 1, job_id: "fresh-job"}]});
  ui.requests[6].respond(batchPayload(batchId, "ready", 1, [
    {...queuedItems[0], sent: 1, state: "sent"},
    {job_id: "fresh-job", type: "pdf", pages: 1, copies: 2, sent: 1},
  ]));
  await reprepare;
  assert.equal(ui.sessionStorage.getItem("zebra-print.batch"), batchId);
  assert.equal(ui.element("#status").textContent, "Решту позицій черги підготовлено для поточного принтера. Перевірте чергу й підтвердьте її знову.");

  const resumed = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  assert.equal(ui.requests[7].url, `/batches/${batchId}/start`);
  assert.deepEqual(JSON.parse(ui.requests[7].body), {attempt: 2});
  ui.requests[7].respond(batchPayload(batchId, "sent", 2, [
    {...queuedItems[0], sent: 1, state: "sent"},
    {job_id: "fresh-job", type: "pdf", pages: 1, copies: 2, sent: 2, state: "sent"},
  ]));
  await resumed;
  assert.equal(ui.requests.filter((request) => request.url.endsWith("/start")).length, 3);
  assert.equal(ui.element("#status").textContent, "TCP-передачу завершено для 3 із 3 копій. Це не підтверджує фізичний друк.");
});

test("confirmation dialog has an accessible name, description, and responsive styling", () => {
  assert.match(template, /<dialog id="confirmation-dialog"[^>]*aria-labelledby="confirmation-title" aria-describedby="confirmation-description confirmation-file"/);
  assert.match(template, /id="label-file"[^>]*multiple/);
  assert.match(template, /id="copy-count"[^>]*type="number"[^>]*min="1"[^>]*max="10"/);
  assert.match(template, /<h2 id="confirmation-title"><\/h2>/);
  assert.match(template, /<p id="confirmation-description"><\/p>/);
  assert.match(stylesheet, /\.confirmation-dialog::backdrop/);
  assert.match(stylesheet, /\.confirmation-dialog \{[^}]*max-height:/);
});

test("canceling ZPL confirmation makes no request and restores focus", async () => {
  const ui = await fixture();
  ui.choose("label<unsafe>.zpl", "^XA^XZ");
  const preparing = ui.button.events.click();

  assert.equal(ui.dialog.open, true);
  assert.equal(ui.element("#confirmation-title").textContent, "Підтвердьте підготовку ZPL");
  assert.match(ui.element("#confirmation-description").textContent, /команди/);
  assert.equal(ui.element("#confirmation-file").textContent, "label<unsafe>.zpl");
  assert.equal(ui.document.activeElement, ui.cancelConfirmation);
  ui.cancelConfirmation.events.click();
  await preparing;

  assert.equal(ui.requests.length, 0);
  assert.equal(ui.document.activeElement, ui.button);
});

test("Escape cancels the confirmation", async () => {
  const ui = await fixture();
  ui.choose("label.zpl", "^XA^XZ");
  const preparing = ui.button.events.click();
  ui.dialog.cancel();
  await preparing;

  assert.equal(ui.requests.length, 0);
  assert.equal(Boolean(ui.dialog.open), false);
});

test("Tab and Shift+Tab wrap focus within the confirmation dialog", async () => {
  const ui = await fixture();
  ui.choose("label.zpl", "^XA^XZ");
  const preparing = ui.button.events.click();
  let prevented = false;

  ui.dialog.events.keydown({key: "Tab", shiftKey: true, preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(ui.document.activeElement, ui.acceptConfirmation);
  prevented = false;
  ui.dialog.events.keydown({key: "Tab", shiftKey: false, preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  assert.equal(ui.document.activeElement, ui.cancelConfirmation);

  ui.cancelConfirmation.events.click();
  await preparing;
});

test("repeated clicks while confirmation is open create one preparation request", async () => {
  const ui = await fixture();
  ui.choose("label.zpl", "^XA^XZ");
  const preparing = ui.button.events.click();
  await ui.button.events.click();

  assert.equal(ui.dialog.showCount, 1);
  ui.acceptConfirmation.events.click();
  await Promise.resolve();
  assert.equal(ui.button.disabled, true);
  assert.equal(ui.document.activeElement, ui.input);
  assert.deepEqual(ui.requests.map(({url}) => url), ["/jobs"]);
  ui.requests[0].respond(ui.prepared("one"));
  await preparing;
});

test("PDF preparation skips confirmation", async () => {
  const ui = await fixture();
  ui.choose("label.pdf", "synthetic PDF");
  const preparing = ui.button.events.click();

  assert.equal(ui.dialog.open, undefined);
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].url, "/jobs");
  ui.requests[0].respond({...ui.prepared("pdf"), type: "pdf"});
  await preparing;
});

test("changing the file while confirmation is pending prevents a stale request", async () => {
  const ui = await fixture();
  ui.choose("original.zpl", "^XA^XZ");
  const preparing = ui.button.events.click();
  ui.choose("replacement.zpl", "^XA^FDreplacement^FS^XZ");
  ui.acceptConfirmation.events.click();
  await preparing;

  assert.equal(ui.requests.length, 0);
  assert.equal(ui.element("#file-name").textContent, "replacement.zpl");
});

test("changing the printer revision while confirmation is pending prevents a stale request", async () => {
  const ui = await fixture();
  ui.choose("label.zpl", "^XA^XZ");
  const preparing = ui.button.events.click();
  const saving = ui.element("#printer-settings").events.submit({preventDefault() {}});
  ui.requests[0].respond({printer: {...ui.prepared("unused").printer, revision: "b"}});
  await saving;
  ui.acceptConfirmation.events.click();
  await preparing;

  assert.deepEqual(ui.requests.map(({url}) => url), ["/settings/printer"]);
});

test("removing a file while preparation is pending discards the late job", async () => {
  const { element, button, choose, remove, prepared, requests, acceptConfirmation } = await fixture();
  choose("old.zpl", "^XA^XZ");
  const preparing = button.events.click();
  acceptConfirmation.events.click();
  await Promise.resolve();
  remove();
  requests[0].respond(prepared("old"));
  await preparing;

  assert.equal(element("#preview-section").hidden, true);
  assert.equal(button.disabled, true);
  assert.equal(requests[1].url, "/jobs/old/discard");
  requests[1].respond({ok: true});
  await button.events.click();
  assert.equal(requests.length, 2);
});

test("replacing a file during preparation submits only the replacement for printing", async () => {
  const { element, button, choose, prepared, requests, acceptConfirmation } = await fixture();
  choose("old.zpl", "^XA^FDold^FS^XZ");
  const oldPreparation = button.events.click();
  acceptConfirmation.events.click();
  await Promise.resolve();
  choose("replacement.zpl", "^XA^FDreplacement^FS^XZ");
  requests[0].respond(prepared("old"));
  await oldPreparation;
  assert.equal(element("#file-name").textContent, "replacement.zpl");
  assert.equal(element("#preview-section").hidden, true);
  assert.equal(requests[1].url, "/jobs/old/discard");
  requests[1].respond({ok: true});

  const newPreparation = button.events.click();
  acceptConfirmation.events.click();
  await Promise.resolve();
  assert.equal(requests[2].body.contents, "^XA^FDreplacement^FS^XZ");
  assert.equal(requests[2].headers["X-Printer-Revision"], "a");
  requests[2].respond(prepared("new"));
  await newPreparation;
  assert.match(element("#job-printer").textContent, /Synthetic receiver.*19010/);
  const sending = button.events.click();
  assert.equal(requests[3].url, "/jobs/new/print");
  assert.equal(element("#label-file").disabled, true);
  choose("during-send.zpl", "^XA^XZ");
  assert.equal(element("#file-name").textContent, "replacement.zpl");
  requests[3].respond({state: "sent"});
  await sending;
  assert.equal(element("#label-file").disabled, false);
  assert.equal(element("#preview-section").hidden, true);
});

test("switching locales preserves the prepared job, form values, and printer revision", async () => {
  const ui = await fixture();
  ui.element("#printer-name").value = "Saved fixture";
  ui.element("#printer-host").value = "127.0.0.1";
  ui.choose("label.pdf", "synthetic PDF");
  const preparing = ui.button.events.click();
  ui.requests[0].respond({
    ...ui.prepared("prepared-id"),
    type: "pdf",
    pages: 2,
    width_dots: 812,
    height_dots: 1218,
  });
  await preparing;
  assert.equal(ui.element("#preview-section").hidden, false);

  const language = ui.element("#language-select");
  language.value = "fr";
  const frenchSwitch = language.events.change();
  assert.equal(ui.requests[1].url, "/settings/language");
  assert.deepEqual(JSON.parse(ui.requests[1].body), {language: "fr"});
  ui.requests[1].respond({language: "fr", manual: true});
  await frenchSwitch;

  assert.equal(ui.document.documentElement.lang, "fr");
  assert.equal(ui.element("#file-name").textContent, "label.pdf");
  assert.equal(ui.element("#preview-section").hidden, false);
  assert.match(ui.element("#status").textContent, /Vérifiez les étiquettes/);
  assert.equal(ui.element("#printer-name").value, "Saved fixture");
  assert.equal(ui.element("#printer-host").value, "127.0.0.1");
  assert.match(ui.element("#job-printer").textContent, /Synthetic receiver.*19010/);
  assert.equal(ui.element("#connection-dot").getAttribute("aria-label"), "Profil non configuré");
  assert.equal(ui.requests.length, 2);

  language.value = "browser";
  const browserSwitch = language.events.change();
  assert.deepEqual(JSON.parse(ui.requests[2].body), {language: null});
  ui.requests[2].respond({language: "de", manual: false});
  await browserSwitch;
  assert.equal(ui.document.documentElement.lang, "de");
  assert.equal(language.value, "browser");
  assert.equal(ui.element("#preview-section").hidden, false);
  assert.match(ui.element("#status").textContent, /Prüfen Sie Etiketten/);
  assert.equal(ui.requests.length, 3);

  const sending = ui.button.events.click();
  assert.equal(ui.requests[3].url, "/jobs/prepared-id/print");
  assert.equal(ui.requests[3].headers["X-CSRF-Token"], "test-csrf");
  ui.requests[3].respond({state: "sent"});
  await sending;
  assert.match(ui.element("#status").textContent, /Übertragung abgeschlossen/);
});

test("accessible workflow tabs preserve the file queue and unsaved editor draft", async () => {
  const ui = await fixture();
  ui.choose("ready.pdf", "synthetic PDF");
  const readyTab = ui.element("#ready-tab");
  const templatesTab = ui.element("#templates-tab");
  readyTab.events.keydown({key: "ArrowRight", preventDefault() { this.prevented = true; }});
  assert.equal(readyTab.getAttribute("aria-selected"), "false");
  assert.equal(templatesTab.getAttribute("aria-selected"), "true");
  assert.equal(ui.element("#ready-panel").hidden, true);
  assert.equal(ui.element("#templates-panel").hidden, false);

  ui.element("#editor-add-qr").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  const value = fieldset.children[1].children[1];
  value.value = "synthetic-qr-123";
  value.events.input();
  ui.element("#template-name").value = "Draft QR";
  ui.element("#template-name").events.input();

  readyTab.events.keydown({key: "ArrowRight", preventDefault() { this.prevented = true; }});
  assert.equal(ui.element("#file-name").textContent, "ready.pdf");
  templatesTab.events.keydown({key: "ArrowLeft", preventDefault() { this.prevented = true; }});
  assert.equal(ui.element("#editor-elements").children[0].children[1].children[1].value, "synthetic-qr-123");
  assert.equal(ui.element("#template-name").value, "Draft QR");
  assert.equal(ui.requests.some((request) => ["/labels", "/batches"].includes(request.url)), false);
});

test("editor preview debounces, ignores stale responses, marks invalid geometry, and blocks overlaps", async () => {
  const ui = await fixture(null, [], {deferPreview: true});
  ui.element("#editor-add-text").events.click();
  const first = ui.element("#editor-elements").children[0];
  const value = first.children[1].children[1];
  value.value = "first-state";
  value.events.input();
  value.value = "latest-state";
  value.events.input();
  ui.element("#template-name").value = "Preview fixture";
  ui.element("#template-name").events.input();
  await new Promise((resolve) => setTimeout(resolve, 180));

  assert.equal(ui.previewRequests.length, 1);
  const firstRequest = ui.previewRequests[0];
  assert.deepEqual(JSON.parse(firstRequest.body), {
    media_id: "40x25",
    elements: [{type: "text", value: "latest-state", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
  });
  assert.equal(firstRequest.headers["X-CSRF-Token"], "test-csrf");

  value.value = "newest-state";
  value.events.input();
  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(ui.previewRequests.length, 1);
  firstRequest.respond({stale: true});
  await nextTurn();
  assert.equal(ui.previewRequests.length, 2);
  assert.equal(ui.element("#editor-preview-image").hidden, true);
  const newestRequest = ui.previewRequests[1];
  newestRequest.respond({newest: true});
  await nextTurn();
  assert.equal(ui.element("#editor-preview-image").hidden, false);
  assert.equal(ui.element("#editor-preview-image").src, "blob:editor-preview-2");

  value.value = "";
  value.events.input();
  assert.equal(ui.element("#editor-preview-image").hidden, true);
  assert.match(ui.element("#editor-preview-status").textContent, /коректні додатні розміри/);
  value.value = "newest-state";
  value.events.input();

  const x = first.children[2].children[0].children[1];
  const y = first.children[2].children[1].children[1];
  for (const [field, outsideValue] of [[x, "-1"], [x, "21"], [y, "-1"], [y, "18"]]) {
    field.value = outsideValue;
    field.events.input();
    assert.equal(ui.element("#editor-preview-image").hidden, true);
    assert.match(ui.element("#editor-preview-elements").children[0].className, /is-outside/);
    assert.match(ui.element("#editor-preview-status").textContent, /виходять за межі/);
  }
  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(ui.previewRequests.length, 2);

  x.value = "2";
  y.value = "2";
  x.events.input();
  y.events.input();
  ui.element("#editor-add-qr").events.click();
  assert.match(ui.element("#editor-preview-elements").children[0].className, /is-overlap/);
  assert.match(ui.element("#editor-preview-elements").children[1].className, /is-overlap/);
  assert.equal(ui.element("#template-save").disabled, true);
  assert.equal(ui.element("#template-save-as").disabled, true);
  assert.match(ui.element("#editor-preview-status").textContent, /перекриваються/);
  ui.element("#template-save").events.click();
  assert.equal(ui.requests.some((request) => request.url === "/templates" && request.method === "POST"), false);

  const second = ui.element("#editor-elements").children[1];
  const secondX = second.children[2].children[0].children[1];
  const secondWidth = second.children[2].children[2].children[1];
  secondX.value = "22";
  secondWidth.value = "18";
  secondX.events.input();
  secondWidth.events.input();
  assert.doesNotMatch(ui.element("#editor-preview-elements").children[0].className, /is-overlap/);
  assert.doesNotMatch(ui.element("#editor-preview-elements").children[1].className, /is-overlap/);
  assert.equal(ui.element("#template-save").disabled, false);
});

test("image editor uploads a local file, previews its reference, and saves asset metadata", async () => {
  const ui = await fixture();
  ui.element("#editor-add-image").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  const fileInput = fieldset.children[2].children[1];
  const file = {name: "synthetic-logo.png", size: 128};
  fileInput.files = [file];
  fileInput.events.change();

  const upload = ui.requests[0];
  assert.equal(upload.url, "/templates/assets");
  assert.equal(upload.method, "POST");
  assert.equal(upload.headers["X-CSRF-Token"], "test-csrf");
  assert.equal(upload.body, file);
  upload.respond({
    asset_id: "a3b7c84a-6127-4a2c-9b43-b9b5503b4e14",
    asset_sha256: "b".repeat(64), asset_format: "png",
  }, 201);
  await nextTurn();
  await nextTurn();

  assert.equal(fieldset.children[1].children[1].value, file.name);
  assert.equal(ui.element("#template-save").disabled, true);
  ui.element("#template-name").value = "Image fixture";
  ui.element("#template-name").events.input();
  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.deepEqual(JSON.parse(ui.previewRequests[0].body).elements[0], {
    type: "image", value: file.name, x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 15,
    asset_id: "a3b7c84a-6127-4a2c-9b43-b9b5503b4e14", asset_sha256: "b".repeat(64), asset_format: "png",
  });

  const saving = ui.element("#template-save").events.click();
  const save = ui.requests[1];
  assert.equal(save.url, "/templates");
  assert.equal(JSON.parse(save.body).elements[0].asset_id, "a3b7c84a-6127-4a2c-9b43-b9b5503b4e14");
  save.respond({
    schema_version: 1, id: "image-template", name: "Image fixture", media_id: "40x25",
    elements: JSON.parse(save.body).elements,
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  }, 201);
  await saving;
  assert.equal(ui.element("#template-status").textContent, "Макет «Image fixture» збережено в локальній бібліотеці.");
});

test("image editor rejects other file extensions and oversized local files before upload", async () => {
  const ui = await fixture();
  ui.element("#editor-add-image").events.click();
  const fileInput = ui.element("#editor-elements").children[0].children[2].children[1];
  fileInput.files = [{name: "synthetic.jpg", size: 128}];
  fileInput.events.change();
  assert.equal(ui.requests.length, 0);
  assert.match(ui.element("#template-status").textContent, /PNG|SVG/);

  fileInput.files = [{name: "oversized.png", size: 2 * 1024 * 1024 + 1}];
  fileInput.events.change();
  assert.equal(ui.requests.length, 0);
  assert.match(ui.element("#template-status").textContent, /ліміт/);
});

test("centering independently aligns every editor element to the selected media", async () => {
  const saved = {
    schema_version: 1, id: "centering-template", name: "Centering fixture", media_id: "57x43",
    elements: [
      {type: "qr", value: "synthetic-qr", x_mm: 1.1, y_mm: 1.3, width_mm: 20.2, height_mm: 15.4},
      {type: "code128", value: "BOX-2048", x_mm: 8.4, y_mm: 9.2, width_mm: 47, height_mm: 8},
    ],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const ui = await fixture(null, [saved]);
  ui.element("#library-select").value = saved.id;
  ui.element("#library-select").events.change();
  await ui.element("#template-open").events.click();
  const media = ui.element("#editor-media");
  media.value = "57x43";
  const fieldsets = ui.element("#editor-elements").children;
  const readFields = (fieldset) => ({
    type: fieldset.children[0].textContent,
    value: fieldset.children[1].children[1].value,
    x: fieldset.children[2].children[0].children[1].value,
    y: fieldset.children[2].children[1].children[1].value,
    width: fieldset.children[2].children[2].children[1].value,
    height: fieldset.children[2].children[3].children[1].value,
  });
  const before = fieldsets.map(readFields);

  ui.element("#editor-center").events.click();

  const after = ui.element("#editor-elements").children.map(readFields);
  assert.equal(after.length, 2);
  assert.deepEqual(after.map(({type, value, width, height}) => ({type, value, width, height})),
    before.map(({type, value, width, height}) => ({type, value, width, height})));
  assert.deepEqual(after.map(({x, y}) => [Number(x), Number(y)]), [[18.4, 13.8], [5, 17.5]]);
  for (const {x, y, width, height} of after) {
    assert.ok(Math.abs(Number(x) + Number(width) / 2 - 28.5) <= 0.1);
    assert.ok(Math.abs(Number(y) + Number(height) / 2 - 21.5) <= 0.1);
    assert.ok(Number(x) >= 0 && Number(y) >= 0);
    assert.ok(Number(x) + Number(width) <= 57 && Number(y) + Number(height) <= 43);
  }
  assert.equal(ui.element("#template-status").className, "status success");
  assert.match(ui.element("#template-status").textContent, /центровано/i);
  assert.equal(ui.requests.length, 0);

  const replaceDraft = ui.element("#template-new").events.click();
  assert.equal(ui.dialog.open, true);
  ui.cancelConfirmation.events.click();
  await replaceDraft;
});

test("centering rejects empty, invalid, and oversized geometry without partial changes", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  ui.element("#editor-center").events.click();
  assert.equal(ui.element("#editor-elements").children.length, 0);
  assert.equal(ui.element("#template-status").className, "status error");

  ui.element("#editor-add-text").events.click();
  ui.element("#editor-add-qr").events.click();
  ui.element("#editor-media").value = "57x43";
  const fieldsets = ui.element("#editor-elements").children;
  const xInputs = fieldsets.map((fieldset) => fieldset.children[2].children[0].children[1]);
  const yInputs = fieldsets.map((fieldset) => fieldset.children[2].children[1].children[1]);
  const widthInputs = fieldsets.map((fieldset) => fieldset.children[2].children[2].children[1]);
  const heightInputs = fieldsets.map((fieldset) => fieldset.children[2].children[3].children[1]);
  xInputs.forEach((input, index) => { input.value = String(2 + index); });
  yInputs.forEach((input, index) => { input.value = String(3 + index); });
  widthInputs[0].value = "20";
  heightInputs[0].value = "8";
  widthInputs[1].value = "58";
  heightInputs[1].value = "10";
  const originalCoordinates = fieldsets.map((_, index) => [
    xInputs[index].value, yInputs[index].value, widthInputs[index].value, heightInputs[index].value,
  ]);

  ui.element("#editor-center").events.click();
  assert.deepEqual(fieldsets.map((_, index) => [
    xInputs[index].value, yInputs[index].value, widthInputs[index].value, heightInputs[index].value,
  ]), originalCoordinates);
  assert.equal(ui.element("#template-status").className, "status error");
  assert.match(ui.element("#template-status").textContent, /не вдалося центр|не вміщ/i);

  widthInputs[1].value = "20";
  xInputs[0].value = "";
  const invalidCoordinates = fieldsets.map((_, index) => [
    xInputs[index].value, yInputs[index].value, widthInputs[index].value, heightInputs[index].value,
  ]);
  ui.element("#editor-center").events.click();
  assert.deepEqual(fieldsets.map((_, index) => [
    xInputs[index].value, yInputs[index].value, widthInputs[index].value, heightInputs[index].value,
  ]), invalidCoordinates);
  assert.equal(ui.element("#template-status").className, "status error");
});

test("centering an already centered saved layout does not mark it dirty", async () => {
  const saved = {
    schema_version: 1, id: "already-centered", name: "Centered fixture", media_id: "40x25",
    elements: [{type: "text", value: "synthetic", x_mm: 10, y_mm: 8.5, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const ui = await fixture(null, [saved]);
  ui.element("#library-select").value = saved.id;
  ui.element("#library-select").events.change();
  await ui.element("#template-open").events.click();

  ui.element("#editor-center").events.click();
  await ui.element("#template-new").events.click();

  assert.equal(Boolean(ui.dialog.open), false);
  assert.equal(ui.element("#template-name").value, "");
  assert.equal(ui.element("#editor-elements").children.length, 0);
});

test("canceling template dialogs restores their opener or the active panel", async () => {
  const saved = {
    schema_version: 1, id: "legacy-template", name: "Saved layout", media_id: "40x25",
    elements: [{type: "text", value: "synthetic", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const ui = await fixture(null, [saved]);
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  ui.element("#template-name").value = "Unsaved draft";
  ui.element("#template-name").events.input();

  const newButton = ui.element("#template-new");
  const discard = newButton.events.click();
  assert.equal(ui.dialog.open, true);
  ui.cancelConfirmation.events.click();
  await discard;
  await nextTurn();
  assert.equal(ui.document.activeElement, newButton);

  const discardedAgain = newButton.events.click();
  newButton.isConnected = false;
  ui.cancelConfirmation.events.click();
  await discardedAgain;
  await nextTurn();
  assert.equal(ui.document.activeElement, ui.element("#templates-panel"));

  ui.element("#library-select").value = saved.id;
  ui.element("#library-select").events.change();
  const deletion = ui.element("#template-delete").events.click();
  ui.cancelConfirmation.events.click();
  await deletion;
  await nextTurn();
  assert.equal(ui.document.activeElement, ui.element("#template-delete"));
  assert.equal(ui.requests.some((request) => request.method === "DELETE"), false);
});

test("empty layouts cannot be saved and legacy empty drafts are editable but not printable", async () => {
  const legacy = {
    schema_version: 1, id: "empty-legacy", name: "Legacy empty draft", media_id: "40x25", elements: [],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const ui = await fixture(null, [legacy]);
  assert.equal(ui.element("#library-select").children.some((option) => option.value === legacy.id), true);
  assert.equal(ui.element("#ready-template-select").children.some((option) => option.value === legacy.id), false);

  ui.element("#templates-tab").events.click();
  ui.element("#library-select").value = legacy.id;
  const opening = ui.element("#template-open").events.click();
  await opening;
  assert.equal(ui.element("#template-name").value, legacy.name);
  assert.equal(ui.element("#editor-elements").children.length, 0);

  ui.element("#template-name").value = "Still empty";
  ui.element("#template-name").events.input();
  await ui.element("#template-save").events.click();
  await ui.element("#template-save-as").events.click();
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.element("#template-status").className, "status error");
  assert.match(ui.element("#template-status").textContent, /1.*20/);

  ui.element("#editor-add-text").events.click();
  const saving = ui.element("#template-save").events.click();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].method, "PUT");
  assert.equal(JSON.parse(ui.requests[0].body).elements.length, 1);
  ui.requests[0].respond({...legacy, ...JSON.parse(ui.requests[0].body), updated_at: "2026-12-25T12:01:00Z"});
  await saving;
  assert.match(ui.element("#template-status").textContent, /Still empty/);
});

test("recovered template batches restore their source and actual printer media", async () => {
  const template = {
    schema_version: 1, id: "recovered-template", name: "Recovered layout", media_id: "50x30",
    elements: [{type: "text", value: "synthetic", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const storage = {
    getItem: (key) => key === "zebra-print.batch" ? "recovered-batch" : null,
    setItem() {}, removeItem() {}, keys: () => ["zebra-print.batch"],
  };
  const ui = await fixture(storage, [template]);
  Object.assign(ui.printer, {
    media_id: "50x30", media_width_mm: 50, media_height_mm: 30, revision: "a",
  });
  const recovery = ui.requests.find((request) => request.url === "/batches/recovered-batch");
  assert.ok(recovery);
  recovery.respond(batchPayload("recovered-batch", "profile_changed", 1, [{
    job_id: "old-template-job", type: "label", pages: 1, copies: 3, sent: 1,
    template_id: template.id,
    template_revision: "a".repeat(64),
    printer: {...ui.printer, media_id: "40x25", media_width_mm: 40, media_height_mm: 25, revision: "old-revision"},
  }]));
  await nextTurn();

  const reprepare = ui.button.events.click();
  const preparation = ui.requests.find((request) => request.url === "/labels");
  assert.ok(preparation);
  assert.deepEqual(JSON.parse(preparation.body), {
    template_id: template.id, template_revision: "a".repeat(64),
  });
  preparation.respond(ui.prepared("replacement-template-job", "label"), 201);
  await nextTurn();
  const replacement = ui.requests.find((request) => request.url === "/batches/recovered-batch/replace");
  assert.ok(replacement);
  assert.deepEqual(JSON.parse(replacement.body), {items: [{index: 0, job_id: "replacement-template-job"}]});
  replacement.respond(batchPayload("recovered-batch", "ready", 1, [{
    job_id: "replacement-template-job", type: "label", pages: 1, copies: 3, sent: 1,
    template_id: template.id, template_revision: "a".repeat(64), printer: {...ui.printer},
  }]));
  await reprepare;

  const confirmation = ui.button.events.click();
  assert.equal(ui.dialog.open, true);
  const confirmationRows = ui.element("#confirmation-details").children[0].children[0].children;
  assert.equal(confirmationRows[7].children[1].textContent, "50 × 30 мм");
  assert.doesNotMatch(ui.element("#confirmation-description").textContent, /\{(?:width|height)\}/);
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const start = ui.requests.find((request) => request.url === "/batches/recovered-batch/start");
  assert.ok(start);
  assert.deepEqual(JSON.parse(start.body), {attempt: 2});
  start.respond(batchPayload("recovered-batch", "sent", 2, [{
    job_id: "replacement-template-job", type: "label", pages: 1, copies: 3, sent: 3,
    template_id: template.id, template_revision: "a".repeat(64), printer: {...ui.printer}, state: "sent",
  }]));
  await confirmation;
});

test("template revision conflicts can be explicitly canceled before starting a fresh queue", async () => {
  assert.match(template, /id="discard-batch"/);
  const updatedTemplate = {
    schema_version: 1, id: "edited-template", name: "Updated layout", media_id: "50x30",
    elements: [{type: "text", value: "new content", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:05:00Z",
  };
  let storedBatchId = "template-conflict-batch";
  const storage = {
    getItem: (key) => key === "zebra-print.batch" ? storedBatchId : null,
    setItem(key, value) { if (key === "zebra-print.batch") storedBatchId = value; },
    removeItem(key) { if (key === "zebra-print.batch") storedBatchId = null; },
    keys: () => storedBatchId ? ["zebra-print.batch"] : [],
  };
  const ui = await fixture(storage, [updatedTemplate]);
  const recovery = ui.requests.find((request) => request.url === "/batches/template-conflict-batch");
  recovery.respond(batchPayload("template-conflict-batch", "profile_changed", 1, [{
    job_id: "old-template-job", type: "label", pages: 1, copies: 2, sent: 1,
    template_id: updatedTemplate.id, template_revision: "c".repeat(64), printer: {...ui.printer},
  }]));
  await nextTurn();

  const reprepare = ui.button.events.click();
  const preparation = ui.requests.find((request) => request.url === "/labels");
  assert.deepEqual(JSON.parse(preparation.body), {
    template_id: updatedTemplate.id, template_revision: "c".repeat(64),
  });
  preparation.respond({error: "Layout changed", error_code: "error.template_changed"}, 409);
  await reprepare;
  assert.match(ui.element("#status").textContent, /Скасуйте чергу/);
  assert.equal(ui.element("#discard-batch").hidden, false);

  const cancel = ui.element("#discard-batch").events.click();
  assert.equal(ui.dialog.open, true);
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const discard = ui.requests.find((request) => request.url === "/batches/template-conflict-batch/discard");
  assert.ok(discard);
  discard.respond({ok: true});
  await cancel;
  assert.equal(storedBatchId, null);

  ui.element("#ready-template-select").value = updatedTemplate.id;
  ui.element("#ready-template-select").events.change();
  ui.element("#ready-template-add").events.click();
  assert.equal(ui.element("#file-name").textContent, updatedTemplate.name);
  assert.match(ui.element("#queue-summary").textContent, /Позицій: 1/);
});

test("completed saved-layout queues allow the next queue but lock during sending and unknown results", async () => {
  const template = {
    schema_version: 1, id: "repeat-template", name: "Repeat layout", media_id: "50x30",
    elements: [{type: "text", value: "synthetic", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const ui = await fixture(null, [template]);
  Object.assign(ui.printer, {media_id: "50x30", media_width_mm: 50, media_height_mm: 30});
  ui.element("#ready-template-select").value = template.id;
  ui.element("#ready-template-add").events.click();

  const preparing = ui.button.events.click();
  ui.requests[0].respond(ui.prepared("first-template-job", "label"), 201);
  await preparing;
  const printing = ui.button.events.click();
  const confirmationRows = ui.element("#confirmation-details").children[0].children[0].children;
  assert.equal(confirmationRows[7].children[1].textContent, "50 × 30 мм");
  assert.doesNotMatch(ui.element("#confirmation-description").textContent, /\{(?:width|height)\}/);
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const firstBatchId = JSON.parse(ui.requests[1].body).id;
  ui.requests[1].respond(batchPayload(firstBatchId, "ready", 0, [{
    job_id: "first-template-job", type: "label", pages: 1, copies: 1,
    template_id: template.id, printer: {...ui.printer},
  }]));
  await nextTurn();
  assert.equal(ui.requests[2].url, `/batches/${firstBatchId}/start`);
  assert.equal(ui.element("#ready-template-add").disabled, true);
  assert.equal(ui.element("#discard-batch").hidden, true);
  ui.element("#ready-template-add").events.click();
  assert.equal(ui.element("#file-name").textContent, template.name);
  ui.requests[2].respond({
    error: "unknown", error_code: "error.send_unknown", state: "unknown",
    batch: batchPayload(firstBatchId, "unknown", 1, [{
      job_id: "first-template-job", type: "label", pages: 1, copies: 1, unknown: true,
      template_id: template.id, printer: {...ui.printer}, state: "unknown",
    }]),
  }, 503);
  await printing;
  assert.equal(ui.element("#ready-template-add").disabled, true);
  assert.equal(ui.element("#discard-batch").hidden, true);
  ui.element("#ready-template-add").events.click();
  assert.equal(ui.element("#file-name").textContent, template.name);

  const skip = ui.element("#skip-unknown").events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  assert.equal(ui.requests[3].url, `/batches/${firstBatchId}/start`);
  ui.requests[3].respond(batchPayload(firstBatchId, "sent", 2, [{
    job_id: "first-template-job", type: "label", pages: 1, copies: 1, skipped: 1,
    template_id: template.id, printer: {...ui.printer}, state: "skipped",
  }]));
  await skip;

  assert.equal(ui.element("#ready-template-add").disabled, false);
  ui.element("#ready-template-add").events.click();
  assert.equal(ui.element("#queue-items").children.length, 0);
  assert.equal(ui.element("#file-name").textContent, template.name);
  assert.equal(ui.sessionStorage.getItem("zebra-print.batch"), null);
  const nextPreparation = ui.button.events.click();
  ui.requests[4].respond(ui.prepared("second-template-job", "label"), 201);
  await nextPreparation;
  const nextPrint = ui.button.events.click();
  ui.acceptConfirmation.events.click();
  await nextTurn();
  const secondBatchId = JSON.parse(ui.requests[5].body).id;
  assert.notEqual(secondBatchId, firstBatchId);
  ui.requests[5].respond(batchPayload(secondBatchId, "ready", 0, [{
    job_id: "second-template-job", type: "label", pages: 1, copies: 1,
    template_id: template.id, printer: {...ui.printer},
  }]));
  await nextTurn();
  assert.equal(ui.requests[6].url, `/batches/${secondBatchId}/start`);
  ui.requests[6].respond(batchPayload(secondBatchId, "sent", 1, [{
    job_id: "second-template-job", type: "label", pages: 1, copies: 1, sent: 1,
    template_id: template.id, printer: {...ui.printer}, state: "sent",
  }]));
  await nextPrint;
});

test("completed ten-item template queues clear before applying the queue limit", async () => {
  const template = {
    schema_version: 1, id: "ten-queue-template", name: "Next layout", media_id: "50x30",
    elements: [{type: "text", value: "synthetic", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  let storedBatchId = "completed-ten-item-batch";
  const storage = {
    getItem: (key) => key === "zebra-print.batch" ? storedBatchId : null,
    setItem(key, value) { if (key === "zebra-print.batch") storedBatchId = value; },
    removeItem(key) { if (key === "zebra-print.batch") storedBatchId = null; },
    keys: () => storedBatchId ? ["zebra-print.batch"] : [],
  };
  const ui = await fixture(storage, [template]);
  const recovery = ui.requests.find((request) => request.url === "/batches/completed-ten-item-batch");
  recovery.respond(batchPayload("completed-ten-item-batch", "sent", 1, Array.from({length: 10}, (_, index) => ({
    job_id: `sent-job-${index}`, type: "label", pages: 1, copies: 1, sent: 1, template_id: template.id,
    template_revision: "b".repeat(64), printer: {...ui.printer}, state: "sent",
  }))));
  await nextTurn();

  const addButton = ui.element("#ready-template-add");
  ui.element("#ready-template-select").value = template.id;
  ui.element("#ready-template-select").events.change();
  assert.equal(addButton.disabled, false);
  addButton.events.click();
  assert.equal(ui.element("#file-name").textContent, template.name);
  assert.match(ui.element("#queue-summary").textContent, /Позицій: 1/);
  assert.equal(storedBatchId, null);
});

test("queue confirmation uses the printer for unfinished items only", async () => {
  const storage = {
    getItem: (key) => key === "zebra-print.batch" ? "partially-sent-batch" : null,
    setItem() {}, removeItem() {}, keys: () => ["zebra-print.batch"],
  };
  const ui = await fixture(storage);
  const completedPrinter = {
    name: "Previous printer", host: "127.0.0.1", port: 19010, dpi: 203,
    media_id: "40x25", media_width_mm: 40, media_height_mm: 25, revision: "old",
  };
  const pendingPrinter = {
    name: "Current printer", host: "127.0.0.1", port: 19011, dpi: 300,
    media_id: "50x30", media_width_mm: 50, media_height_mm: 30, revision: "new",
  };
  const recovery = ui.requests.find((request) => request.url === "/batches/partially-sent-batch");
  recovery.respond(batchPayload("partially-sent-batch", "ready", 2, [
    {job_id: "finished", type: "label", pages: 1, copies: 1, sent: 1, printer: completedPrinter, state: "sent"},
    {job_id: "remaining", type: "label", pages: 1, copies: 2, sent: 1, printer: pendingPrinter},
  ]));
  await nextTurn();

  const confirmation = ui.button.events.click();
  const confirmationRows = ui.element("#confirmation-details").children[0].children[0].children;
  assert.equal(confirmationRows[4].children[1].textContent, "Current printer");
  assert.equal(confirmationRows[6].children[1].textContent, "300 dpi");
  assert.equal(confirmationRows[7].children[1].textContent, "50 × 30 мм");
  assert.equal(confirmationRows.some((row) => row.children[1].textContent.includes("Previous printer")), false);
  ui.cancelConfirmation.events.click();
  await confirmation;
});

test("saved layouts are prepared in the ready tab and require normal print confirmation", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-qr").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  const value = fieldset.children[1].children[1];
  value.value = "synthetic-qr-123";
  value.events.input();
  ui.element("#template-name").value = "Saved QR";
  ui.element("#template-name").events.input();

  const saving = ui.element("#template-save").events.click();
  assert.equal(ui.requests[0].method, "POST");
  assert.equal(ui.requests[0].url, "/templates");
  assert.equal(ui.requests[0].headers["X-CSRF-Token"], "test-csrf");
  assert.equal(JSON.parse(ui.requests[0].body).media_id, "40x25");
  const templateRecord = {
    schema_version: 1, id: "template-1", name: "Saved QR", media_id: "40x25",
    elements: [{type: "qr", value: "synthetic-qr-123", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 20}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  ui.requests[0].respond(templateRecord, 201);
  await saving;
  assert.equal(ui.requests.some((request) => request.url === "/labels" || request.url === "/batches"), false);

  ui.element("#ready-tab").events.click();
  ui.element("#ready-template-select").value = templateRecord.id;
  ui.element("#ready-template-select").events.change();
  ui.element("#ready-template-add").events.click();
  assert.equal(ui.element("#file-name").textContent, "Saved QR");
  assert.equal(ui.element("#remove-file").getAttribute("aria-label"), "Прибрати позицію 1");
  const preparing = ui.button.events.click();
  assert.equal(ui.requests[1].url, "/labels");
  assert.equal(ui.requests[1].headers["X-Printer-Revision"], "a");
  assert.deepEqual(JSON.parse(ui.requests[1].body), {template_id: "template-1"});
  ui.requests[1].respond(ui.prepared("template-job", "label"), 201);
  await preparing;
  assert.equal(ui.element("#preview-section").hidden, false);
  assert.equal(ui.element("#preview-pages").children.length, 1);

  const confirmation = ui.button.events.click();
  assert.equal(ui.dialog.open, true);
  assert.equal(ui.requests.length, 2);
  ui.cancelConfirmation.events.click();
  await confirmation;
  assert.equal(ui.requests.some((request) => request.url.includes("/print")), false);
});

test("template library opens and renames a saved layout, duplicates it, and confirms deletion", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  fieldset.children[1].children[1].value = "synthetic value";
  ui.element("#template-name").value = "Original";

  const created = {
    schema_version: 1, id: "template-original", name: "Original", media_id: "40x25",
    elements: [{type: "text", value: "synthetic value", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const creating = ui.element("#template-save").events.click();
  ui.requests[0].respond(created, 201);
  await creating;
  ui.element("#library-select").value = created.id;
  const opening = ui.element("#template-open").events.click();
  await opening;
  assert.equal(ui.element("#template-name").value, "Original");

  ui.element("#template-name").value = "Renamed";
  ui.element("#template-name").events.input();
  const updating = ui.element("#template-save").events.click();
  assert.equal(ui.requests[1].method, "PUT");
  ui.requests[1].respond({...created, name: "Renamed", updated_at: "2026-12-25T12:01:00Z"});
  await updating;
  assert.equal(ui.element("#template-name").value, "Renamed");

  const duplicating = ui.element("#template-save-as").events.click();
  assert.equal(ui.requests[2].method, "POST");
  ui.requests[2].respond({...created, id: "template-copy", name: "Renamed"}, 201);
  await duplicating;
  ui.element("#library-select").value = "template-copy";
  const removing = ui.element("#template-delete").events.click();
  assert.equal(ui.dialog.open, true);
  ui.acceptConfirmation.events.click();
  await Promise.resolve();
  const deletion = ui.requests[3];
  assert.equal(deletion.method, "DELETE");
  deletion.respond({deleted: true});
  await removing;
  assert.equal(ui.element("#template-name").value, "Renamed");
});

test("editor exports the current draft to PDF with sanitized filenames and live status", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  fieldset.children[1].children[1].value = "synthetic value";

  const first = ui.element("#editor-pdf-download").events.click();
  assert.equal(ui.pdfRequests.length, 1);
  const request = ui.pdfRequests[0];
  assert.equal(request.method, "POST");
  assert.equal(request.headers["X-CSRF-Token"], "test-csrf");
  assert.deepEqual(JSON.parse(request.body), {
    media_id: "40x25",
    elements: [{type: "text", value: "synthetic value", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    name: "",
  });
  assert.equal(ui.element("#editor-pdf-download").disabled, true);
  assert.equal(ui.element("#editor-pdf-status").textContent, "Підготовка PDF…");
  request.respond({});
  await first;
  assert.equal(ui.downloads.length, 1);
  assert.match(ui.downloads[0].href, /^blob:/);
  assert.equal(ui.downloads[0].download, "label.pdf");
  assert.equal(ui.element("#editor-pdf-status").textContent, "Завантаження розпочато…");
  assert.equal(ui.element("#editor-pdf-status").className, "status success");
  assert.deepEqual(ui.revokedObjectUrls, [ui.downloads[0].href]);
  assert.equal(ui.element("#editor-pdf-download").disabled, false);

  ui.element("#template-name").value = "evil/../my\u0000label";
  const second = ui.element("#editor-pdf-download").events.click();
  assert.equal(ui.pdfRequests.length, 2);
  ui.pdfRequests[1].respond({});
  await second;
  assert.equal(ui.downloads[1].download, "evil..mylabel.pdf");

  ui.element("#template-name").value = "Моє тестування";
  const third = ui.element("#editor-pdf-download").events.click();
  ui.pdfRequests[2].respond({});
  await third;
  assert.equal(ui.downloads[2].download, "Моє тестування.pdf");
  assert.equal(ui.downloads.length, 3);
});

test("editor PDF export errors keep the draft editable and allow retry and library save", async () => {
  const saved = {
    schema_version: 1, id: "template-saved", name: "Saved layout", media_id: "40x25",
    elements: [{type: "text", value: "saved value", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    created_at: "2026-12-25T12:00:00Z", updated_at: "2026-12-25T12:00:00Z",
  };
  const ui = await fixture(null, [saved], {deferPreview: true});
  ui.element("#templates-tab").events.click();
  ui.element("#library-select").value = saved.id;
  const opening = ui.element("#template-open").events.click();
  await opening;
  assert.equal(ui.element("#template-name").value, "Saved layout");

  const fieldset = ui.element("#editor-elements").children[0];
  fieldset.children[1].children[1].value = "edited value";

  const failing = ui.element("#editor-pdf-download").events.click();
  ui.pdfRequests[0].respond({}, 429, {error_code: "error.concurrent_job"});
  await failing;
  assert.equal(ui.downloads.length, 0);
  assert.equal(ui.element("#editor-pdf-status").textContent, "Зараз готується інше завдання. Спробуйте пізніше.");
  assert.equal(ui.element("#editor-pdf-status").className, "status error");
  assert.equal(ui.element("#editor-pdf-download").disabled, false);

  const retry = ui.element("#editor-pdf-download").events.click();
  assert.deepEqual(JSON.parse(ui.pdfRequests[1].body), {
    media_id: "40x25",
    elements: [{type: "text", value: "edited value", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}],
    name: "Saved layout",
  });
  ui.pdfRequests[1].respond({});
  await retry;
  assert.equal(ui.downloads[0].download, "Saved layout.pdf");
  assert.equal(ui.element("#editor-pdf-status").className, "status success");

  const saving = ui.element("#template-save").events.click();
  assert.equal(ui.requests[0].url, "/templates/template-saved");
  assert.equal(ui.requests[0].method, "PUT");
  ui.requests[0].respond({...saved, elements: [{type: "text", value: "edited value", x_mm: 2, y_mm: 2, width_mm: 20, height_mm: 8}], updated_at: "2026-12-25T12:01:00Z"});
  await saving;
  assert.equal(ui.element("#template-status").textContent, "Макет «Saved layout» оновлено в локальній бібліотеці.");

  const reopening = ui.element("#template-open").events.click();
  await reopening;
  const reopened = ui.element("#editor-elements").children[0];
  assert.equal(reopened.children[1].children[1].value, "edited value");
});

test("PDF export cancels the pending preview debounce and ignores an in-flight preview response", async () => {
  const first = await fixture(null, [], {deferPreview: true});
  first.element("#templates-tab").events.click();
  first.element("#editor-add-text").events.click();
  const firstValue = first.element("#editor-elements").children[0].children[1].children[1];
  firstValue.value = "synthetic value";
  firstValue.events.input();
  const downloading = first.element("#editor-pdf-download").events.click();
  assert.equal(first.previewRequests.length, 0);
  assert.equal(first.pdfRequests.length, 1);
  first.pdfRequests[0].respond({});
  await downloading;
  assert.equal(first.downloads.length, 1);
  assert.equal(first.element("#editor-pdf-status").textContent, "Завантаження розпочато…");

  const second = await fixture(null, [], {deferPreview: true});
  second.element("#templates-tab").events.click();
  second.element("#editor-add-text").events.click();
  const secondValue = second.element("#editor-elements").children[0].children[1].children[1];
  secondValue.value = "synthetic value";
  secondValue.events.input();
  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(second.previewRequests.length, 1);
  const exporting = second.element("#editor-pdf-download").events.click();
  assert.equal(second.pdfRequests.length, 0);
  assert.equal(second.element("#editor-pdf-download").disabled, true);
  second.previewRequests[0].respond({});
  await nextTurn();
  assert.equal(second.pdfRequests.length, 1);
  second.pdfRequests[0].respond({});
  await exporting;
  assert.equal(second.element("#editor-preview-image").hidden, true);
  assert.equal(second.downloads.length, 1);
  assert.equal(second.element("#editor-pdf-status").textContent, "Завантаження розпочато…");
  assert.equal(second.element("#editor-pdf-status").className, "status success");
});

test("editor PDF export prefers the server-provided filename and falls back to the local name", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  ui.element("#template-name").value = "Local draft";
  ui.element("#template-name").events.input();

  const first = ui.element("#editor-pdf-download").events.click();
  assert.equal(JSON.parse(ui.pdfRequests[0].body).name, "Local draft");
  ui.pdfRequests[0].respond({}, 200, {}, {
    "content-disposition": "attachment; filename=\"label.pdf\"; filename*=UTF-8''%D0%9C%D0%BE%D1%94%20%D1%82%D0%B5%D1%81%D1%82%D1%83%D0%B2%D0%B0%D0%BD%D0%BD%D1%8F.pdf",
  });
  await first;
  assert.equal(ui.downloads[0].download, "Моє тестування.pdf");

  const second = ui.element("#editor-pdf-download").events.click();
  ui.pdfRequests[1].respond({}, 200, {}, {"content-disposition": "attachment; filename=\"server-name.pdf\""});
  await second;
  assert.equal(ui.downloads[1].download, "server-name.pdf");

  const third = ui.element("#editor-pdf-download").events.click();
  ui.pdfRequests[2].respond({}, 200, {});
  await third;
  assert.equal(ui.downloads[2].download, "Local draft.pdf");
  assert.equal(ui.downloads.length, 3);
});

test("editor PDF export aborts at the deadline and reports a localized timeout", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  const fieldset = ui.element("#editor-elements").children[0];
  fieldset.children[1].children[1].value = "synthetic value";

  const downloading = ui.element("#editor-pdf-download").events.click();
  assert.equal(ui.pdfRequests.length, 1);
  assert.equal(ui.element("#editor-pdf-download").disabled, true);
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(ui.element("#editor-pdf-status").textContent, "Час виконання запиту вичерпано. Спробуйте ще раз або спростіть макет.");
  assert.equal(ui.element("#editor-pdf-status").className, "status error");
  assert.equal(ui.element("#editor-pdf-download").disabled, false);
  assert.equal(ui.downloads.length, 0);
  assert.equal(ui.element("#editor-elements").children[0].children[1].children[1].value, "synthetic value");

  const retry = ui.element("#editor-pdf-download").events.click();
  ui.pdfRequests[1].respond({});
  await retry;
  assert.equal(ui.downloads.length, 1);
  assert.equal(ui.element("#editor-pdf-status").className, "status success");
});

test("editor skips stale queued previews so PDF export uses the current snapshot", async () => {
  // REV-001: preview revisions are checked when each queued request reaches
  // the head of the queue, so stale snapshots cannot delay the PDF export.
  const ui = await fixture(null, [], {deferPreview: true});
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  const value = ui.element("#editor-elements").children[0].children[1].children[1];
  value.value = "first value";
  value.events.input();
  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(ui.previewRequests.length, 1);
  assert.equal(JSON.parse(ui.previewRequests[0].body).elements[0].value, "first value");

  for (const snapshot of ["second value", "third value", "current value"]) {
    value.value = snapshot;
    value.events.input();
    await new Promise((resolve) => setTimeout(resolve, 180));
    assert.equal(ui.previewRequests.length, 1, "preview waits behind the active request");
  }

  const exporting = ui.element("#editor-pdf-download").events.click();
  assert.equal(ui.pdfRequests.length, 0);
  assert.equal(ui.element("#editor-pdf-download").disabled, true);

  ui.previewRequests[0].respond({});
  await nextTurn();
  assert.equal(ui.previewRequests.length, 1, "queued stale snapshots do not reach the server");
  assert.equal(ui.pdfRequests.length, 1);
  assert.equal(JSON.parse(ui.pdfRequests[0].body).elements[0].value, "current value");

  ui.pdfRequests[0].respond({});
  await exporting;
  assert.equal(ui.downloads.length, 1);
  assert.equal(ui.element("#editor-pdf-status").textContent, "Завантаження розпочато…");
  assert.equal(ui.element("#editor-pdf-status").className, "status success");

  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(ui.previewRequests.length, 2);
  assert.equal(JSON.parse(ui.previewRequests[1].body).elements[0].value, "current value");
  ui.previewRequests[1].respond({});
  await nextTurn();
  assert.equal(ui.element("#editor-preview-image").hidden, false);
  assert.equal(ui.element("#editor-preview-status").textContent, "Попередній перегляд оновлено. Фактичний друк може відрізнятися.");
  assert.equal(ui.element("#editor-preview-status").className, "status editor-preview-status success");
});

test("editor PDF export queued behind a preview aborts at the deadline without a deferred request", async () => {
  // REV-005: the 15 s deadline (5 ms in the harness) also applies to waiting
  // in the queue; the overdue export must not issue a deferred HTTP request.
  const ui = await fixture(null, [], {deferPreview: true});
  ui.element("#templates-tab").events.click();
  ui.element("#editor-add-text").events.click();
  const value = ui.element("#editor-elements").children[0].children[1].children[1];
  value.value = "synthetic value";
  value.events.input();
  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(ui.previewRequests.length, 1);

  const exporting = ui.element("#editor-pdf-download").events.click();
  assert.equal(ui.pdfRequests.length, 0);
  assert.equal(ui.element("#editor-pdf-download").disabled, true);

  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(ui.element("#editor-pdf-status").textContent, "Час виконання запиту вичерпано. Спробуйте ще раз або спростіть макет.");
  assert.equal(ui.element("#editor-pdf-status").className, "status error");
  assert.equal(ui.element("#editor-pdf-download").disabled, false);
  assert.equal(ui.downloads.length, 0);
  assert.equal(value.value, "synthetic value");

  ui.previewRequests[0].respond({});
  await nextTurn();
  assert.equal(ui.pdfRequests.length, 0, "no deferred request after abort");

  await new Promise((resolve) => setTimeout(resolve, 180));
  assert.equal(ui.previewRequests.length, 2);
  ui.previewRequests[1].respond({});
  await nextTurn();
  assert.equal(ui.element("#editor-preview-image").hidden, false);

  const retry = ui.element("#editor-pdf-download").events.click();
  assert.equal(ui.pdfRequests.length, 1);
  ui.pdfRequests[0].respond({});
  await retry;
  assert.equal(ui.downloads.length, 1);
  assert.equal(ui.element("#editor-pdf-status").className, "status success");
});

test("editor save button is labelled «Зберегти макет» and enabled once a name is entered", async () => {
  // REV-006: the action must be explicitly named in all six catalogs; the
  // 320 px layout check is a browser-level verification.
  const labels = {
    uk: "Зберегти макет", en: "Save layout", de: "Layout speichern",
    fr: "Enregistrer la mise en page", es: "Guardar diseño", pl: "Zapisz układ",
  };
  for (const [language, label] of Object.entries(labels)) {
    const catalog = JSON.parse(fs.readFileSync(
      path.join(__dirname, "../src/zebra_print/static/i18n", language + ".json"), "utf8",
    ));
    assert.equal(catalog["templates.save"], label, language + " templates.save");
  }
  assert.match(template, /id="template-save"[^>]*data-i18n="templates\.save"/);

  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  assert.equal(ui.element("#template-save").disabled, true);
  ui.element("#editor-add-text").events.click();
  ui.element("#template-name").value = "Labeled fixture";
  ui.element("#template-name").events.input();
  assert.equal(ui.element("#editor-save-hint").textContent, "");
  assert.equal(ui.element("#template-save").disabled, false);
});

test("editor save hints describe missing name, overlaps, and incomplete images", async () => {
  const ui = await fixture();
  ui.element("#templates-tab").events.click();
  assert.equal(ui.element("#editor-save-hint").textContent, "Укажіть назву шаблону перед збереженням.");
  assert.equal(ui.element("#template-save").disabled, true);

  ui.element("#editor-add-text").events.click();
  assert.equal(ui.element("#editor-save-hint").textContent, "Укажіть назву шаблону перед збереженням.");

  ui.element("#editor-add-qr").events.click();
  assert.equal(ui.element("#editor-save-hint").textContent,
    "Укажіть назву шаблону перед збереженням. Перемістіть елементи, що перекриваються, перед збереженням.");
  assert.equal(ui.element("#template-save").disabled, true);

  ui.element("#editor-add-image").events.click();
  assert.equal(ui.element("#editor-save-hint").textContent,
    "Укажіть назву шаблону перед збереженням. Перемістіть елементи, що перекриваються, перед збереженням. Завантажте відсутнє зображення перед збереженням.");

  ui.element("#template-name").value = "Hint fixture";
  ui.element("#template-name").events.input();
  assert.equal(ui.element("#editor-save-hint").textContent,
    "Перемістіть елементи, що перекриваються, перед збереженням. Завантажте відсутнє зображення перед збереженням.");
  assert.equal(ui.element("#template-save").disabled, true);
});

test("printer settings submit the selected media id", async () => {
  const ui = await fixture();
  const saving = ui.element("#printer-settings").events.submit({preventDefault() {}});

  assert.equal(ui.requests[0].url, "/settings/printer");
  assert.equal(JSON.parse(ui.requests[0].body).media_id, "40x25");
  ui.requests[0].respond({
    printer: {
      ...ui.prepared("unused").printer,
      media_id: "40x25", media_width_mm: 40, media_height_mm: 25, revision: "b",
    },
  });
  await saving;
  assert.equal(ui.element("#printer-media").value, "40x25");
});
