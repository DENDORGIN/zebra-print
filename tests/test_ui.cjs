const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const app = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.js"), "utf8");
const template = fs.readFileSync(path.join(__dirname, "../src/zebra_print/templates/index.html"), "utf8");
const stylesheet = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.css"), "utf8");

async function fixture() {
  const elements = new Map();
  const requests = [];
  const printer = { name: "Synthetic receiver", host: "127.0.0.1", port: 19010, dpi: 203, revision: "a" };
  let activeElement = null;

  function element(selector) {
    if (elements.has(selector)) return elements.get(selector);
    const item = {
      textContent: "", firstElementChild: {textContent: ""}, events: {}, files: [], children: [], attributes: {},
      content: selector.includes("printer-revision") ? "a" : "test-csrf",
      classList: {add() {}, remove() {}},
      querySelector: element,
      replaceChildren(...children) { this.children = children; },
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
    createElement: () => ({}),
    documentElement: {lang: "uk"},
  };
  Object.defineProperty(document, "activeElement", {get: () => activeElement});
  vm.runInNewContext(app, {
    document,
    queueMicrotask,
    FormData: function() {
      return {get: (name) => ({name: "Synthetic receiver", host: "127.0.0.1", port: "19010", dpi: "203"})[name]};
    },
    fetch(url, options = {}) {
      if (url.startsWith("/i18n/")) {
        const language = path.basename(url, ".json");
        const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/i18n", language + ".json"), "utf8"));
        return Promise.resolve({ok: true, json: async () => catalog});
      }
      return new Promise((resolve) => {
        requests.push({url, body: options.body, headers: options.headers || {}, respond(data) {
          resolve({ok: true, json: async () => data});
        }});
      });
    },
  });
  await new Promise((resolve) => setImmediate(resolve));
  const button = element("#print-button");
  const input = element("#label-file");
  const choose = (name, contents) => {
    input.files = [{ name, contents, size: contents.length }];
    input.events.change();
  };
  const remove = () => element("#remove-file").events.click();
  const prepared = (id) => ({id, pages: 1, type: "zpl", printer});
  return {
    element, button, input, choose, remove, prepared, requests, document,
    dialog: element("#confirmation-dialog"),
    cancelConfirmation: element("#confirmation-cancel"),
    acceptConfirmation: element("#confirmation-accept"),
  };
}

test("confirmation dialog has an accessible name, description, and responsive styling", () => {
  assert.match(template, /<dialog id="confirmation-dialog"[^>]*aria-labelledby="confirmation-title" aria-describedby="confirmation-description confirmation-file"/);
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
