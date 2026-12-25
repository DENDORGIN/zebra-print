const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const {webcrypto} = require("node:crypto");

const app = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.js"), "utf8");
const template = fs.readFileSync(path.join(__dirname, "../src/zebra_print/templates/index.html"), "utf8");
const stylesheet = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.css"), "utf8");

async function fixture(existingSessionStorage = null) {
  const elements = new Map();
  const requests = [];
  const printer = { name: "Synthetic receiver", host: "127.0.0.1", port: 19010, dpi: 203, revision: "a" };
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
      content: selector.includes("printer-revision") ? "a" : "test-csrf", value: "", hidden: false, disabled: false,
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
      addEventListener(name, callback) { this.events[name] = callback; },
      setAttribute(name, value) { this.attributes[name] = value; },
      getAttribute(name) { return this.attributes[name] ?? (name === "aria-expanded" ? "false" : null); },
      focus() { activeElement = this; },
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
      item.elements = {namedItem: (name) => element("#printer-" + name)};
    }
    if (selector === "#language-select") item.value = "browser";
    if (selector === "#connection-dot") item.attributes["data-configured"] = "false";
    elements.set(selector, item);
    return item;
  }

  const document = {
    querySelector: element,
    querySelectorAll: () => [],
    createElement: (tag) => makeElement(tag),
    documentElement: {lang: "uk"},
  };
  Object.defineProperty(document, "activeElement", {get: () => activeElement});
  vm.runInNewContext(app, {
    document,
    queueMicrotask,
    setTimeout,
    clearTimeout,
    crypto: webcrypto,
    FormData: function() {
      return {get: (name) => ({name: "Synthetic receiver", host: "127.0.0.1", port: "19010", dpi: "203"})[name]};
    },
    fetch(url, options = {}) {
      if (url.startsWith("/i18n/")) {
        const language = path.basename(url, ".json");
        const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/i18n", language + ".json"), "utf8"));
        return Promise.resolve({ok: true, json: async () => catalog});
      }
      return new Promise((resolve, reject) => {
        requests.push({url, body: options.body, headers: options.headers || {}, respond(data, status = 200) {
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
    element, button, input, choose, chooseFiles, remove, prepared, requests, document, sessionStorage,
    dialog: element("#confirmation-dialog"),
    cancelConfirmation: element("#confirmation-cancel"),
    acceptConfirmation: element("#confirmation-accept"),
  };
}

const nextTurn = () => new Promise((resolve) => setImmediate(resolve));
const rowCopyInput = (row) => row.children[1].children[0].children[0];
const batchPayload = (id, state, attempt, items) => ({
  id,
  state,
  attempt,
  items: items.map((item) => ({
    job_id: item.job_id,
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
  assert.match(ui.element("#queue-summary").textContent, /Файлів: 1/);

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
  assert.match(ui.element("#confirmation-file").textContent, /Synthetic receiver · 127\.0\.0\.1:19010 · 203 dpi · носій 100 × 150 мм/);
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
  assert.equal(ui.element("#status").textContent, "Усі файли підготовлено. Перед продовженням перевірте принтер, порядок, кількість копій і відому кількість етикеток PDF.");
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
  assert.equal(ui.element("#status").textContent, "Решту файлів підготовлено для поточного принтера. Перевірте чергу й підтвердьте її знову.");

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
  assert.equal(ui.dialog.open, false);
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
