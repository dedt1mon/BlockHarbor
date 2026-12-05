const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const helpers = require("../ui/build-import.js");
const source = fs.readFileSync(path.join(__dirname, "..", "ui", "build-import.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
  return {promise, resolve, reject};
}
function node(dataset = {}) {
  const children = new Map(), classes = new Set(), listeners = {};
  return {dataset, listeners, isConnected: true, parentNode: null, hidden: false, disabled: false, innerHTML: "", textContent: "", value: "", checked: false,
    classList: {toggle(key, selected) { selected ? classes.add(key) : classes.delete(key); }},
    querySelector(selector) {if (!children.has(selector)) children.set(selector, node()); return children.get(selector);},
    querySelectorAll() {return [];},
    addEventListener(type, callback) {listeners[type] = callback;},
    setAttribute(name, value) {this[name] = value;},
    removeAttribute(name) {delete this[name];},
    append(child) {child.parentNode = this; child.isConnected = this.isConnected;},
    remove() {this.parentNode = null; this.isConnected = false;},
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
  let host, slot, view = "home", timerId = 0, refreshes = 0, modalCalls = 0;
  const requests = [], timers = new Map(), notices = [];
  const dialog = {open: false};
  const context = {window: {}, URL, URLSearchParams, AbortController, Set, Intl,
    document: {
      createElement() {host = node(); return host;},
      querySelector(selector) {return selector === "#buildImportHost" ? slot : selector === "#dialog" ? dialog : null;},
    },
    modal() {modalCalls++; dialog.open = true;},
    closeDialog() {dialog.open = false;},
    navigate(destination) {
      view = destination;
      if (host) {host.parentNode = null; host.isConnected = false;}
      slot = view === "builds" ? node() : null;
      context.window.BuildImportUI?.mount();
    },
    api(url, options = {}) {
      const pending = deferred(); requests.push({url, options, ...pending}); return pending.promise;
    },
    refresh: async () => {refreshes++; context.navigate(view);},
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
    get host() {return host;}, get refreshes() {return refreshes;}, get modalCalls() {return modalCalls;}, get view() {return view;},
    open: file => context.window.BuildImportUI.open(file || {name: "anything.zip", size: 400}),
    click(dataset) {host.listeners.click({target: node(dataset)});},
    optional(id, checked) {const target = node({importOptional: id}); target.checked = checked; host.listeners.change({target});},
    search(value) {const target = node({importSearch: ""}); target.value = value; host.listeners.input({target});},
    manual(file) {const target = node({importManual: ""}); target.files = [file]; host.listeners.change({target});},
    navigate: context.navigate,
    unrelatedDialog() {context.modal(); context.closeDialog();},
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
  for (const value of ["javascript:alert(1)", "file:///private", "http://modrinth.com/mod/x", "https://modrinth.com.evil.test/x", "https://token@modrinth.com/mod/x", "https://modrinth.com:8443/mod/x", null]) assert.equal(helpers.sourceUrl(value), "");
});

test("ready preview installs once automatically in the builds panel without a modal", async () => {
  const h = harness();
  await h.loaded();
  assert.equal(h.view, "builds");
  assert.ok(h.host.parentNode);
  assert.equal(h.modalCalls, 0);
  assert.equal(h.dialog.open, false);
  assert.equal(h.requests[1].url, "/api/build-import/install");
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {token: "token-one", revision: 1, optional: []});
  h.click({importInstall: ""});
  h.click({importInstall: ""});
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 1);
});

test("unsupported loaders and blocked scans remain visible without auto-install", async () => {
  for (const data of [preview({supported: false}), preview({scan: {status: "threat"}}), preview({scan: {status: "not-performed", blocked: true}})]) {
    const h = harness();
    await h.loaded(data);
    assert.equal(h.requests.length, 1);
    assert.equal(h.modalCalls, 0);
    assert.equal(h.host.querySelector("[data-import-details]").open, true);
    assert.equal(h.host.querySelector("[data-import-install]").disabled, true);
  }
});

test("an unavailable optional antivirus does not prevent an otherwise permitted import", async () => {
  const h = harness();
  await h.loaded(preview({scan: {status: "not-performed", blocked: false, message: "Scanner unavailable"}}));
  assert.equal(h.requests[1].url, "/api/build-import/install");
  assert.equal(h.host.querySelector("[data-import-scan]").querySelector("strong").textContent, "Сканирование не выполнено");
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
});

test("cancelling archive checking discards a late preview token without installing", async () => {
  const h = harness();
  const opening = h.open();
  h.click({importClose: ""});
  h.requests[0].resolve(preview());
  await opening;
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].url, "/api/build-import/discard");
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {token: "token-one"});
  assert.equal(h.timers.size, 0);
  assert.equal(h.refreshes, 0);
});

test("navigation and unrelated dialogs preserve the import and its polling", async () => {
  const h = harness();
  await h.loaded();
  const panel = h.host;
  h.requests[1].resolve(preview({revision: 2, state: "installing"}));
  await flush();
  h.navigate("home");
  h.unrelatedDialog();
  assert.equal(panel.parentNode, null);
  assert.equal(h.requests.filter(item => /\/(cancel|discard)$/.test(item.url)).length, 0);
  await h.tick();
  h.requests[2].resolve({token: "token-one", revision: 3, state: "complete", result: {id: "new-profile", name: "Pinned pack"}, scan: {status: "clean"}});
  await flush();
  assert.equal(h.refreshes, 1);
  assert.equal(h.view, "home", "Completion changed the user's selected tab");
  assert.equal(h.timers.size, 0);
  h.navigate("builds");
  assert.equal(h.host, panel);
  assert.ok(panel.parentNode);
  assert.equal(panel.querySelector("[data-import-close]").textContent, "Готово");
});

test("a second archive never replaces a preparing or installing operation", async () => {
  const h = harness();
  const first = h.open();
  const panel = h.host;
  await h.open({name: "another.zip", size: 100});
  assert.equal(h.host, panel);
  assert.equal(h.requests.length, 1);
  h.requests[0].resolve(preview());
  await first;
  await h.open({name: "another.zip", size: 100});
  assert.equal(h.host, panel);
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests.some(item => /\/(cancel|discard)$/.test(item.url)), false);
  assert.equal(h.notices.length, 2);
});

test("manual verification resumes automatically with selected optionals and short snapshots preserve files", async () => {
  const h = harness();
  const row = {id: "manual", name: "pinned.jar", path: "mods/pinned.jar", required: true, mode: "manual", size: 20, ready: false};
  const optional = {id: "extra", required: false, mode: "automatic", path: "mods/extra.jar"};
  await h.loaded(preview({files: [row, optional]}));
  assert.equal(h.requests.length, 1);
  h.optional("extra", true);
  h.click({importFile: "manual"});
  h.manual({name: "manual.jar", size: 20});
  h.requests[1].resolve(preview({revision: 2, files: [{...row, ready: true}, optional]}));
  await flush();
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {token: "token-one", revision: 2, optional: ["extra"]});
  h.requests[2].resolve({token: "token-one", revision: 3, state: "installing", progress: {done: 0, total: 2}});
  await flush();
  assert.match(h.host.querySelector("[data-import-files]").innerHTML, /mods\/extra.jar/);
  await h.tick();
  assert.match(h.requests[3].url, /after=3/);
  h.requests[3].resolve({token: "token-one", revision: 3, state: "complete", result: {id: "new-profile", name: "Pinned pack"}, scan: {status: "clean"}});
  await flush();
  assert.equal(h.refreshes, 1);
  assert.equal(h.timers.size, 0);
  assert.match(h.host.querySelector("[data-import-totals]").textContent, /Выбрано файлов: 2/);
  assert.equal(h.host.querySelector("[data-import-scan]").querySelector("strong").textContent, "Угроз не обнаружено");
});

test("an uncertain install response queries its token instead of resubmitting", async () => {
  const h = harness();
  await h.loaded();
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
  h.click({importFile: row.id});
  h.manual(file);
  assert.equal(h.requests[1].url, "/api/build-import/manual?token=token-one&file=source%3A123%2F456");
  assert.equal(h.requests[1].options.body, file);
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 0);
  h.requests[1].resolve(preview({revision: 2, files: [{...row, ready: true}]}));
  await flush();
  assert.equal(h.requests[2].url, "/api/build-import/install");
  assert.equal(JSON.parse(h.requests[2].options.body).revision, 2);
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
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 0);
  assert.match(h.host.querySelector("[data-import-error]").textContent, /Контрольная сумма/);
});

test("a pending manual upload can be cancelled without a late automatic install", async () => {
  const h = harness();
  const row = {id: "manual", mode: "manual", required: true, size: 20, ready: false};
  await h.loaded(preview({files: [row]}));
  h.click({importFile: "manual"});
  h.manual({name: "file.jar", size: 20});
  assert.equal(h.host.querySelector("[data-import-close]").disabled, false);
  h.click({importClose: ""});
  assert.equal(h.requests[1].options.signal.aborted, true);
  h.requests[1].resolve(preview({revision: 2, files: [{...row, ready: true}]}));
  await flush();
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 0);
  assert.equal(h.timers.size, 0);
});

test("an explicitly declared empty file is still sent for backend hash verification", async () => {
  const h = harness();
  const row = {id: "empty", mode: "manual", required: true, size: 0, path: "config/empty.txt"};
  await h.loaded(preview({files: [row]}));
  h.click({importFile: "empty"});
  const file = {name: "empty.txt", size: 0};
  h.manual(file);
  assert.equal(h.requests[1].options.body, file);
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 0);
  h.requests[1].resolve(preview({revision: 2, files: [{...row, ready: true}]}));
  await flush();
  assert.equal(h.requests[2].url, "/api/build-import/install");
});

test("a failed automatic install stops and only an explicit retry restarts it", async () => {
  const h = harness();
  await h.loaded();
  h.requests[1].resolve(preview({revision: 2, state: "failed", message: "Download unavailable"}));
  await flush();
  assert.equal(h.timers.size, 0);
  assert.equal(h.requests.filter(item => item.url.endsWith("/install")).length, 1);
  assert.equal(h.host.querySelector("[data-import-install]").hidden, false);
  h.click({importInstall: ""});
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {token: "token-one", revision: 2, optional: []});
});

test("cancel acknowledgement keeps the token and allows a retry after terminal cancellation", async () => {
  const h = harness();
  await h.loaded();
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
