const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const app = fs.readFileSync(path.join(__dirname, "../src/zebra_print/static/app.js"), "utf8");

function fixture() {
  const elements = new Map();
  const requests = [];
  const printer = { name: "Synthetic receiver", host: "127.0.0.1", port: 19010, dpi: 203, revision: "a" };

  function element(selector) {
    if (elements.has(selector)) return elements.get(selector);
    const item = {
      textContent: "", firstElementChild: {}, events: {}, files: [], children: [],
      content: selector.includes("printer-revision") ? "a" : "test-csrf",
      querySelector: element,
      replaceChildren(...children) { this.children = children; },
      addEventListener(name, callback) { this.events[name] = callback; },
    };
    elements.set(selector, item);
    return item;
  }

  vm.runInNewContext(app, {
    document: { querySelector: element, createElement: () => ({}) },
    window: { confirm: () => true },
    fetch(url, {body, headers}) {
      return new Promise((resolve) => {
        requests.push({url, body, headers, respond(data) {
          resolve({ok: true, json: async () => data});
        }});
      });
    },
  });
  const button = element("#print-button");
  const input = element("#label-file");
  const choose = (name, contents) => {
    input.files = [{ name, contents, size: contents.length }];
    input.events.change();
  };
  const remove = () => element("#remove-file").events.click();
  const prepared = (id) => ({id, pages: 1, type: "zpl", printer});
  return { element, button, input, choose, remove, prepared, requests };
}

test("removing a file while preparation is pending discards the late job", async () => {
  const { element, button, choose, remove, prepared, requests } = fixture();
  choose("old.zpl", "^XA^XZ");
  const preparing = button.events.click();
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
  const { element, button, choose, prepared, requests } = fixture();
  choose("old.zpl", "^XA^FDold^FS^XZ");
  const oldPreparation = button.events.click();
  choose("replacement.zpl", "^XA^FDreplacement^FS^XZ");
  requests[0].respond(prepared("old"));
  await oldPreparation;
  assert.equal(element("#file-name").textContent, "replacement.zpl");
  assert.equal(element("#preview-section").hidden, true);
  assert.equal(requests[1].url, "/jobs/old/discard");
  requests[1].respond({ok: true});

  const newPreparation = button.events.click();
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
