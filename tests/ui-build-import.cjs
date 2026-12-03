const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const helpers = require("../ui/build-import.js");
const source = fs.readFileSync(path.join(__dirname, "..", "ui", "build-import.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const plain = value => JSON.parse(JSON.stringify(value));

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
  return {promise, resolve, reject};
}
function node(dataset = {}) {
  const children = new Map();
  const classes = new Set();
  return {dataset, isConnected: true, hidden: false, disabled: false, innerHTML: "", textContent: "", value: "", checked: false,
    classList: {toggle(key, selected) { selected ? classes.add(key) : classes.delete(key); }},
    querySelector(selector) {if (!children.has(selector)) children.set(selector, node()); return children.get(selector);},
    querySelectorAll() {return [];},
    removeAttribute(name) {delete this[name];},
    hasAttribute(name) {return name.replace(/^data-/, "").replace(/-([a-z])/g, (_, value) => value.toUpperCase()) in this.dataset;},
    matches(selector) {return /^\[data-[a-z-]+\]$/.test(selector) && this.hasAttribute(selector.slice(1, -1));},
    closest() {return this;}, click() {},
  };
}
function preview(overrides = {}) {
  return {token: "token-one", revision: 1, format: "modrinth", name: "Pinned pack", minecraft: "1.21.1", loader: "neoforge", loaderVersion: "21.1.267",
    supported: true, state: "preview", warnings: [], files: [{id: "fixed", name: "fixed.jar", path: "mods/fixed.jar", size: 20, required: true, mode: "automatic"}],
    scan: {status: "pending"}, ...overrides};
}
function harness() {
  let host, listeners, timerId = 0, refreshes = 0, closes = 0;
  const requests = [], timers = new Map(), notices = [], closeListeners = [];
  const dialog = {open: false};
  const context = {window: {}, URL, URLSearchParams, AbortController, Set, Intl,
    document: {querySelector(selector) {return selector === "#dialog" ? dialog : host;}},
    modal(title, markup) {
      if (host) host.isConnected = false;
      host = node();
      host.markup = markup;
      listeners = {};
      host.addEventListener = (type, callback) => {listeners[type] = callback;};
      dialog.open = true;
    },
    whenDialogClosed(_dialog, scope, callback) {closeListeners.push({scope, callback});},
    closeDialog() {closes++; dialog.open = false; closeListeners.forEach(item => item.callback());},
    api(url, options = {}) {
      const pending = deferred(); requests.push({url, options, ...pending}); return pending.promise;
    },
    refresh: async () => {refreshes++;},
    notice: (...args) => notices.push(args),
    esc: value => String(value ?? "").replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]),
    ic: () => "", loaders: {neoforge: "NeoForge"},
    setTimeout(callback, delay) {timers.set(++timerId, {callback, delay}); return timerId;},
    clearTimeout(id) {timers.delete(id);},
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return {
    requests, timers, notices, dialog,
    get host() {return host;}, get refreshes() {return refreshes;}, get closes() {return closes;},
    open: file => context.window.BuildImportUI.open(file || {name: "anything.zip", size: 400}),
    click(dataset) {listeners.click({target: node(dataset)});},
    optional(id, checked) {const target = node({importOptional: id}); target.checked = checked; listeners.change({target});},
    search(value) {const target = node({importSearch: ""}); target.value = value; listeners.input({target});},
    manual(file) {const target = node({importManual: ""}); target.files = [file]; listeners.change({target});},
    close: context.closeDialog,
    async tick() {const [id, timer] = timers.entries().next().value || []; assert.ok(timer, "No scheduled state request"); timers.delete(id); timer.callback(); await flush();},
    async loaded(data = preview()) {const pending = context.window.BuildImportUI.open({name: "anything.zip", size: 400}); requests.at(-1).resolve(data); await pending;},
  };
}

test("loading the import module performs no startup I/O or polling", () => {
  const h = harness();
  assert.equal(h.requests.length, 0);
  assert.equal(h.timers.size, 0);
  assert.equal(h.host, undefined);
  const index = fs.readFileSync(path.join(__dirname, "..", "ui", "index.html"), "utf8");
  assert.doesNotMatch(index, /(?:src|href)="\/build-import\.(?:js|css)"/);
  assert.match(index, /id="buildZipPick"[^>]*\.mrpack/);
});

test("required missing files block creation; optional files block only after selection", () => {
  const optional = new Set();
  const manual = {id: "manual", required: true, mode: "manual", ready: false};
  assert.equal(helpers.canInstall(preview({files: [manual]}), optional), false);
  assert.equal(helpers.canInstall(preview({files: [{...manual, ready: true}]}), optional), true);
  const data = preview({files: [{...manual, required: false}]});
  assert.equal(helpers.canInstall(data, optional), true);
  optional.add("manual");
  assert.equal(helpers.canInstall(data, optional), false);
  assert.equal(helpers.canInstall(preview({supported: false, files: []}), optional), false);
  assert.equal(helpers.canInstall(preview({scan: {status: "not-performed", blocked: true}}), optional), false);
  assert.equal(helpers.canInstall(preview({scan: {status: "threat"}}), optional), false);
});

test("checksums and absent scans never become a clean antivirus result", () => {
  for (const scan of [undefined, {}, {status: "not-performed"}, {status: "hash-verified"}]) {
    assert.equal(helpers.scanPresentation(scan).title, "Сканирование не выполнено");
  }
  assert.equal(helpers.scanPresentation({status: "clean"}).title, "Угроз не обнаружено");
  assert.match(helpers.scanPresentation({status: "threat"}).title, /заблокирована/);
});

test("manual links are restricted to official HTTPS origins", () => {
  assert.equal(helpers.sourceUrl("https://www.curseforge.com/minecraft/mc-mods/example/files/123"), "https://www.curseforge.com/minecraft/mc-mods/example/files/123");
  for (const url of ["https://gitlab.com/author/project/-/releases/v1/downloads/mod.jar", "https://raw.githubusercontent.com/author/project/pinned/config.json"]) assert.equal(helpers.sourceUrl(url), url);
  for (const value of ["javascript:alert(1)", "file:///private", "http://modrinth.com/mod/x", "https://modrinth.com.evil.test/x", "https://token@modrinth.com/mod/x", "https://modrinth.com:8443/mod/x", null]) {
    assert.equal(helpers.sourceUrl(value), "");
  }
});

test("preview renders a bounded file page and escapes archive-controlled text", async () => {
  const h = harness();
  const files = Array.from({length: 120}, (_, i) => ({id: "file" + i, path: "mods/file" + i + ".jar", name: i === 0 ? '<img src=x onerror="oops">' : "file" + i, required: true, mode: "automatic"}));
  await h.loaded(preview({files}));
  const rendered = () => h.host.querySelector("[data-import-files]").innerHTML;
  assert.equal((rendered().match(/<article/g) || []).length, 50);
  assert.doesNotMatch(rendered(), /<img/);
  assert.match(rendered(), /&lt;img/);
  h.click({importMore: ""});
  assert.equal((rendered().match(/<article/g) || []).length, 100);
  h.search("file119.jar");
  assert.equal((rendered().match(/<article/g) || []).length, 1);
  assert.equal(h.timers.size, 0);
});

test("closing before preview returns discards its late token without installing", async () => {
  const h = harness();
  const opening = h.open();
  h.close();
  h.requests[0].resolve(preview());
  await opening;
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].url, "/api/build-import/discard");
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {token: "token-one"});
  assert.equal(h.timers.size, 0);
  assert.equal(h.refreshes, 0);
});

test("duplicate install clicks submit once; closing an active operation cancels without discard", async () => {
  const h = harness();
  await h.loaded();
  h.click({importInstall: ""});
  h.click({importInstall: ""});
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 1);
  h.close();
  assert.equal(h.requests.at(-1).url, "/api/build-import/cancel");
  h.requests[1].resolve(preview({state: "installing"}));
  await flush();
  assert.equal(h.requests.some(item => item.url.endsWith("/discard")), false);
  assert.equal(h.refreshes, 0);
  assert.equal(h.timers.size, 0);
});

test("short state snapshots preserve files and selected optionals, and terminal state stops polling", async () => {
  const h = harness();
  const optional = {id: "extra", required: false, mode: "automatic", path: "mods/extra.jar"};
  await h.loaded(preview({files: [...preview().files, optional]}));
  h.optional("extra", true);
  h.click({importInstall: ""});
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {token: "token-one", revision: 1, optional: ["extra"]});
  h.requests[1].resolve({token: "token-one", revision: 1, state: "installing", progress: {done: 0, total: 2}});
  await flush();
  assert.match(h.host.querySelector("[data-import-files]").innerHTML, /mods\/extra.jar/);
  await h.tick();
  assert.match(h.requests[2].url, /after=1/);
  h.requests[2].resolve({token: "token-one", revision: 1, state: "complete", result: {id: "new-profile", name: "Pinned pack"}, scan: {status: "clean"}});
  await flush();
  assert.equal(h.refreshes, 1);
  assert.equal(h.timers.size, 0);
  assert.match(h.host.querySelector("[data-import-totals]").textContent, /Выбрано файлов: 2/);
  assert.equal(h.host.querySelector("[data-import-scan]").querySelector("strong").textContent, "Угроз не обнаружено");
});

test("an uncertain install response queries its token instead of resubmitting", async () => {
  const h = harness();
  await h.loaded();
  h.click({importInstall: ""});
  h.requests[1].reject(new Error("connection interrupted"));
  await flush();
  assert.match(h.requests[2].url, /\/state\?/);
  h.requests[2].resolve({token: "token-one", state: "complete", result: {id: "new-profile", name: "Pinned pack"}});
  await flush();
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 1);
  assert.equal(h.refreshes, 1);
  assert.equal(h.timers.size, 0);
});

test("manual file is submitted by token and file ID; installation waits for backend verification", async () => {
  const h = harness();
  const file = {name: "not-trusted-name.jar", size: 20};
  const row = {id: "source:123/456", name: "pinned.jar", required: true, mode: "manual", size: 20, ready: false};
  await h.loaded(preview({files: [row]}));
  assert.equal(h.host.querySelector("[data-import-install]").disabled, true);
  h.click({importFile: row.id});
  h.manual(file);
  assert.equal(h.requests[1].url, "/api/build-import/manual?token=token-one&file=source%3A123%2F456");
  assert.equal(h.requests[1].options.body, file);
  assert.equal(h.host.querySelector("[data-import-install]").disabled, true);
  h.requests[1].resolve(preview({revision: 2, files: [{...row, ready: true}]}));
  await flush();
  assert.equal(h.host.querySelector("[data-import-install]").disabled, false);
  assert.equal(h.refreshes, 0);
});

test("invalid manual size does not upload, and mismatch keeps the required file blocked", async () => {
  const h = harness();
  await h.loaded(preview({files: [{id: "manual", mode: "manual", required: true, size: 20}]}));
  h.click({importFile: "manual"});
  h.manual({name: "wrong.jar", size: 21});
  assert.equal(h.requests.length, 1);
  assert.match(h.host.querySelector("[data-import-error]").textContent, /Размер выбранного файла/);
  h.click({importFile: "manual"});
  h.manual({name: "same-size-wrong-hash.jar", size: 20});
  h.requests[1].reject(new Error("Контрольная сумма не совпадает"));
  await flush();
  assert.equal(h.host.querySelector("[data-import-install]").disabled, true);
  assert.match(h.host.querySelector("[data-import-error]").textContent, /Контрольная сумма/);
});

test("an explicitly declared empty file is still sent for backend hash verification", async () => {
  const h = harness();
  const row = {id: "empty", mode: "manual", required: true, size: 0, path: "config/empty.txt"};
  await h.loaded(preview({files: [row]}));
  h.click({importFile: "empty"});
  const file = {name: "empty.txt", size: 0};
  h.manual(file);
  assert.equal(h.requests[1].options.body, file);
  assert.equal(h.host.querySelector("[data-import-install]").disabled, true);
  h.requests[1].resolve(preview({revision: 2, files: [{...row, ready: true}]}));
  await flush();
  assert.equal(h.host.querySelector("[data-import-install]").disabled, false);
});

test("cancel acknowledgement keeps the token and allows a retry after terminal cancellation", async () => {
  const h = harness();
  await h.loaded();
  h.click({importInstall: ""});
  h.requests[1].resolve(preview({state: "installing"}));
  await flush();
  h.click({importCancel: ""});
  h.requests[2].resolve({token: "token-one", state: "cancelled", message: "Cancelled"});
  await flush();
  assert.equal(h.requests.some(item => item.url.endsWith("/discard")), false);
  assert.equal(h.timers.size, 0);
  assert.equal(h.host.querySelector("[data-import-install]").disabled, false);
  h.click({importInstall: ""});
  assert.deepEqual(JSON.parse(h.requests[3].options.body), {token: "token-one", revision: 1, optional: []});
});

test("a cancellation revision wins over a late accepted response and retry uses the new revision", async () => {
  const h = harness();
  await h.loaded();
  h.click({importInstall: ""});
  assert.equal(JSON.parse(h.requests[1].options.body).revision, 1);
  h.click({importCancel: ""});
  h.requests[2].resolve({token: "token-one", revision: 3, state: "cancelled"});
  await flush();
  h.click({importInstall: ""});
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 1, "Retry raced an unresolved install request");
  h.requests[1].resolve({token: "token-one", revision: 2, state: "installing"});
  await flush();
  assert.equal(h.timers.size, 0, "Stale acceptance resurrected a cancelled operation");
  assert.equal(h.host.querySelector("[data-import-install]").disabled, false);
  h.click({importInstall: ""});
  assert.deepEqual(JSON.parse(h.requests[3].options.body), {token: "token-one", revision: 3, optional: []});
});
