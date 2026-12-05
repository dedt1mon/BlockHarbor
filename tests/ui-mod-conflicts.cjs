const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const helpers = require("../ui/mod-conflicts.js");
const source = fs.readFileSync(path.join(__dirname, "..", "ui", "mod-conflicts.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const revision = letter => letter.repeat(64);

function identity(file, id, changes = {}) {
  return {file, id, name: id || file, version: "1.0", ids: id ? [id] : [], ...changes};
}
function finding(changes = {}) {
  return {code: "declared-conflict", severity: "conflict", confidence: "confirmed",
    source: identity("problem.jar", "problem", {name: "Same title"}),
    target: identity("base.jar", "base", {name: "Same title"}),
    related: [], relatedTotal: 0, constraint: ">=1", reason: "problem.jar declares a conflict with base.jar",
    recommendation: "Compare both releases or use the ordinary mod switch with dependency checks.",
    search: {query: "base", label: "Найти версии в каталоге"}, ...changes};
}
function report(changes = {}) {
  return {profile: {id: "a", name: "Build A", version: "1.20.1", loader: "fabric"}, revision: revision("a"),
    conflicts: [], warnings: [], required: [], findings: [], notice: "Metadata advice", status: "clear",
    summary: {active: 2, disabled: 0, checked: 2, described: 2, unknown: 0, missing: 0, conflicts: 0, warnings: 0, partial: false}, ...changes};
}
function problem(letter = "a", message = "problem.jar declares a conflict with base.jar") {
  const base = report();
  return {...base, revision: revision(letter), conflicts: [message], findings: [finding({reason: message})],
    summary: {...base.summary, conflicts: 1}};
}

function harness() {
  const requests = [], notices = [], modals = [], navigations = [], catalogs = [], listeners = {};
  let scope = null, closeCallbacks = [];
  const dialog = {open: false};
  const search = {value: "", events: [], focused: 0,
    dispatchEvent(event) {this.events.push(event.type);}, focus() {this.focused++;}};
  const catalogInput = {value: ""};
  const catalogForm = {submits: 0, querySelector() {return catalogInput;}, requestSubmit() {this.submits++;}};
  const state = {active: "a", profiles: [report().profile, {id: "b", name: "Build B", version: "1.21.1", loader: "neoforge"}],
    contents: {mods: [{name: "problem.jar", size: 100}, {name: "base.jar", size: 200}]}};
  const context = {window: {}, state, view: "addons", kind: "errors", URLSearchParams, AbortController, Event,
    document: {querySelector(selector) {
      if (selector === "#dialog") return dialog;
      if (selector === "[data-mod-conflicts-dialog]") return scope;
      if (selector === "[data-care-search]") return context.view === "addons" && context.kind === "mods" ? search : null;
      if (selector === "#dialog .catalog-search") return catalogs.length && scope === null ? catalogForm : null;
      return null;
    }, addEventListener(type, callback) {listeners[type] = callback;}},
    ic: name => '<i data-icon="' + name + '"></i>',
    modal(title, html, options) {
      if (scope) scope.isConnected = false;
      scope = {isConnected: true, innerHTML: "", dataset: {}};
      dialog.open = true;
      modals.push({title, html, options, scope});
    },
    whenDialogClosed(_dialog, _scope, callback) {closeCallbacks.push(callback);},
    closeDialog() {
      dialog.open = false;
      if (scope) scope.isConnected = false;
      const callbacks = closeCallbacks;
      closeCallbacks = [];
      callbacks.forEach(callback => callback());
    },
    api(url, options) {
      let resolve, reject;
      const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
      requests.push({url, options, resolve, reject});
      return promise;
    },
    navigateFresh: async destination => {navigations.push(destination); context.view = destination; return true;},
    openModrinth(profile, category) {
      catalogs.push({profile, category});
      if (scope) scope.isConnected = false;
      scope = null;
      dialog.open = true;
    },
    notice: (...args) => notices.push(args),
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return {ui: context.window.ModConflictsUI, context, state, requests, notices, modals, dialog, search, catalogs, catalogInput, catalogForm, navigations,
    get node() {return scope;},
    close: () => context.closeDialog(),
    replaceModal() {if (scope) scope.isConnected = false; scope = null; dialog.open = true;},
    async click(action, index = "0", position = "0", extra = {}) {
      const owner = scope;
      const element = {dataset: {modConflictsAction: action, finding: String(index), file: String(position)}, disabled: false,
        closest(selector) {return selector === "[data-mod-conflicts-dialog]" ? owner : this;}, ...extra};
      listeners.click({target: element, preventDefault() {}});
      await flush();
    },
    async clickOpen(pid = "a") {
      const element = {dataset: {modConflictsOpen: pid}, closest() {return this;}};
      listeners.click({target: element, preventDefault() {}});
      await flush();
    },
  };
}

test("report validation rejects inconsistent, missing, oversized and malformed findings", () => {
  const base = report(), issue = problem();
  assert.equal(helpers.validReport(base, "a"), true);
  assert.equal(helpers.validReport(issue, "a"), true);
  for (const bad of [null, {...base, profile: {id: "b"}}, {...base, revision: "untrusted"}, {...base, summary: true}, {...base, summary: []},
    {...base, summary: {...base.summary, checked: "2"}}, {...base, summary: {...base.summary, active: -1}},
    {...base, summary: {...base.summary, partial: "false"}}, {...base, summary: {...base.summary, checked: 3}},
    {...base, summary: {...base.summary, described: 0}}, {...base, summary: {...base.summary, missing: 1}},
    {...base, conflicts: ["Mismatch"]}, {...base, warnings: [{}], summary: {...base.summary, warnings: 1}},
    {...base, required: [{id: "x", installed: "false"}]}, {...base, findings: undefined}, {...base, notice: {}},
    {...issue, findings: []}, {...base, findings: Array.from({length: 258}, () => finding())},
    {...issue, findings: [finding({severity: "safe"})]}, {...issue, findings: [finding({confidence: "guessed"})]},
    {...issue, findings: [finding({source: {file: "incomplete.jar"}})]}, {...issue, findings: [finding({related: [null]})]},
    {...issue, findings: [finding({related: [identity("x.jar", "x")], relatedTotal: 0})]},
    {...issue, findings: [finding({search: {query: "", label: "Search"}})]},
    {...issue, findings: [finding({reason: "x".repeat(4097)})]},
  ]) assert.equal(helpers.validReport(bad, "a"), false, JSON.stringify(bad));
});

test("disabled mods alone are clear; missing, unknown, partial and structured findings remain issues", () => {
  const base = report();
  assert.equal(helpers.hasIssues({...base, summary: {...base.summary, disabled: 5}}), false);
  assert.equal(helpers.hasIssues({...base, required: [{id: "library", installed: true}]}), false);
  for (const data of [problem(), {...base, required: [{id: "library", installed: false}]},
    {...base, summary: {...base.summary, unknown: 1}}, {...base, summary: {...base.summary, partial: true}}, {...base, unavailable: true},
    {...base, findings: [finding({code: "incomplete-analysis"})]}]) assert.equal(helpers.hasIssues(data), true);
});

test("cards preserve exact filenames for identical names and escape every metadata field", () => {
  const payload = '<img src=x onerror="globalThis.attacked=true">';
  const row = finding({source: identity("problem.jar", "problem", {name: payload, version: payload}),
    target: identity("base.jar", "base", {name: payload}), constraint: payload, reason: payload, recommendation: payload,
    related: [identity(payload + ".jar", "extra")], relatedTotal: 2, search: {query: "base", label: payload}});
  const html = helpers.findingMarkup(row, 0);
  assert.doesNotMatch(html, /<img|<script|data-file="<|data-finding="</);
  assert.match(html, /&lt;img/);
  assert.match(html, /problem\.jar/);
  assert.match(html, /base\.jar/);
  assert.match(html, /Ещё файлов с этим ID: 1/);
  assert.deepEqual(helpers.filesFor(finding({related: [identity("problem.jar", "problem"), identity("third.jar", "base")]})),
    ["problem.jar", "base.jar", "third.jar"]);
});

test("module has no background reads, inline hosts or launch gate", async () => {
  const h = harness();
  h.ui.mount();
  h.ui.invalidate("a");
  assert.equal(h.requests.length, 0);
  assert.equal(h.ui.render, undefined);
  assert.equal(h.ui.beforePlay, undefined);
  assert.match(h.ui.button(h.state.profiles[0]), /data-mod-conflicts-open="a"/);
  assert.match(h.ui.button({id: '"><img src=x>'}), /&quot;&gt;&lt;img/);
  assert.equal(h.ui.button(null), "");
  assert.equal(await h.ui.open("b"), null);
  assert.equal(await h.ui.open("missing"), null);
  assert.equal(h.requests.length, 0);
});

test("only explicit open creates a large modal and a fresh authenticated-API request", async () => {
  const h = harness();
  await h.clickOpen();
  assert.equal(h.modals.length, 1);
  assert.equal(h.modals[0].title, "Конфликты модов");
  assert.equal(h.modals[0].options.size, "large");
  assert.equal(h.node.dataset.status, "loading");
  assert.match(h.requests[0].url, /^\/api\/mod-conflicts\?id=a&refresh=1$/);
  h.requests[0].resolve(problem());
  await flush();
  assert.equal(h.node.dataset.status, "issues");
  assert.match(h.node.innerHTML, /problem\.jar[\s\S]*base\.jar/);
  assert.match(h.node.innerHTML, /Что можно сделать/);
  assert.doesNotMatch(h.node.innerHTML, /data-mod-conflicts-action="(?:continue|disable|delete)"/);
  h.ui.mount();
  assert.equal(h.requests.length, 1);
});

test("closing the dialog aborts its check and discards a late result", async () => {
  const h = harness(), pending = h.ui.open("a"), node = h.node;
  h.close();
  assert.equal(h.requests[0].options.signal.aborted, true);
  h.requests[0].resolve(problem("a", "Late closed result"));
  assert.equal(await pending, null);
  assert.doesNotMatch(node.innerHTML, /Late closed result|Заявленных конфликтов не найдено/);
  h.ui.mount();
  h.ui.invalidate("a");
  assert.equal(h.requests.length, 1);
});

test("replacing a modal or switching the active profile never paints or closes another modal", async () => {
  for (const mode of ["modal", "profile"]) {
    const h = harness(), pending = h.ui.open("a"), node = h.node;
    if (mode === "modal") h.replaceModal();
    else h.state.active = "b";
    h.ui.mount();
    assert.equal(h.requests[0].options.signal.aborted, true);
    assert.equal(h.dialog.open, mode === "modal");
    h.requests[0].resolve(problem("a", "Only profile A"));
    assert.equal(await pending, null);
    assert.doesNotMatch(node.innerHTML, /Only profile A/);
    assert.equal(h.requests.length, 1);
  }
});

test("reopening and refreshing ignores superseded responses", async () => {
  const h = harness();
  const first = h.ui.open("a"), previous = h.node;
  const second = h.ui.open("a");
  assert.equal(h.requests[0].options.signal.aborted, true);
  h.requests[1].resolve(problem("b", "Current result"));
  await second;
  h.requests[0].resolve(report());
  await first;
  assert.notEqual(h.node, previous);
  assert.match(h.node.innerHTML, /Current result/);
  assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
  await h.click("refresh");
  assert.equal(h.requests.length, 3);
  assert.equal(h.node.dataset.status, "loading");
  h.requests[2].resolve(report());
  await flush();
  assert.equal(h.node.dataset.status, "clear");
});

test("inventory invalidation refreshes only the open build and aborts old work", async () => {
  const h = harness(), pending = h.ui.open("a");
  h.ui.invalidate("b");
  assert.equal(h.requests.length, 1);
  h.state.contents.mods.push({name: "new.jar", size: 300});
  h.ui.invalidate("a");
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[0].options.signal.aborted, true);
  h.requests[1].resolve(problem("b", "After mutation"));
  await flush();
  h.requests[0].resolve(report());
  await pending;
  assert.match(h.node.innerHTML, /After mutation/);
  h.close();
  h.ui.invalidate("a");
  assert.equal(h.requests.length, 2);
});

test("changes without invalidate cannot reuse a pending clear result", async () => {
  for (const mutate of [h => {h.state.profiles[0].version = "1.21.1";}, h => {h.state.contents.mods.push({name: "new.jar", size: 300});}]) {
    const h = harness(), pending = h.ui.open("a");
    mutate(h);
    h.requests[0].resolve(report());
    assert.equal(await pending, null);
    assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
    h.ui.mount();
    assert.equal(h.requests.length, 2);
    h.requests[1].resolve({...problem("b"), profile: {...h.state.profiles[0]}});
    await flush();
    assert.equal(h.node.dataset.status, "issues");
  }
});

test("wrong profile, old version, malformed reports and request failures remain unknown", async () => {
  for (const reply of [
    request => request.resolve({...problem(), profile: {id: "b", version: "1.20.1", loader: "fabric"}}),
    request => request.resolve({...report(), profile: {...report().profile, version: "1.19.4"}}),
    request => request.resolve({...problem(), findings: []}),
    request => request.reject(Error("Network unavailable")),
  ]) {
    const h = harness(), pending = h.ui.open("a");
    reply(h.requests[0]);
    assert.equal(await pending, null);
    assert.equal(h.node.dataset.status, "unknown");
    assert.match(h.node.innerHTML, /Проверка модов недоступна/);
    assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
    assert.match(h.node.innerHTML, /data-mod-conflicts-action="refresh"/);
  }
});

test("unknown metadata stays visible and capped lists explicitly report omissions", async () => {
  const h = harness(), pending = h.ui.open("a");
  const base = report();
  h.requests[0].resolve({...base, findings: Array.from({length: 100}, () => finding({severity: "unknown", confidence: "unknown"})),
    summary: {...base.summary, described: 1, unknown: 1, partial: true}});
  await pending;
  assert.equal(h.node.dataset.status, "unknown");
  assert.match(h.node.innerHTML, /Проверка неполная/);
  assert.equal((h.node.innerHTML.match(/<article /g) || []).length, 80);
  assert.match(h.node.innerHTML, /Ещё замечаний: 20/);
  assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
});

test("show-file opens the ordinary mod manager with an exact filename and performs no mutation", async () => {
  const h = harness(), pending = h.ui.open("a");
  h.requests[0].resolve(problem());
  await pending;
  await h.click("file", 0, 1);
  assert.equal(h.dialog.open, false);
  assert.deepEqual(h.navigations, ["addons"]);
  assert.equal(h.context.kind, "mods");
  assert.equal(h.search.value, "base.jar");
  assert.deepEqual(h.search.events, ["input"]);
  assert.equal(h.search.focused, 1);
  assert.equal(h.requests.length, 1);
  assert.equal(h.catalogs.length, 0);
});

test("catalog actions preserve build/category and search mod IDs without choosing or installing a release", async () => {
  const h = harness(), pending = h.ui.open("a");
  h.requests[0].resolve(problem());
  await pending;
  await h.click("catalog");
  assert.equal(h.catalogs.length, 1);
  assert.equal(h.catalogs[0].profile.id, "a");
  assert.equal(h.catalogs[0].category, "mods");
  assert.equal(h.catalogInput.value, "base");
  assert.equal(h.catalogForm.submits, 1);
  assert.equal(h.requests.length, 1);
  assert.equal(h.navigations.length, 0);
  assert.equal(h.dialog.open, true);
});

test("cancelled file navigation preserves a newer mod search and its focus", async () => {
  const h = harness(), pending = h.ui.open("a");
  h.requests[0].resolve(problem());
  await pending;
  let finishNavigation;
  h.context.navigateFresh = () => new Promise(resolve => {finishNavigation = resolve;});
  await h.click("file", 0, 1);
  h.context.view = "addons";
  h.context.kind = "mods";
  h.search.value = "new user search";
  finishNavigation(false);
  await flush();
  assert.equal(h.search.value, "new user search");
  assert.equal(h.search.focused, 0);
  assert.deepEqual(h.search.events, []);
});

test("stale reports refresh before any guided action", async () => {
  const h = harness(), pending = h.ui.open("a");
  h.requests[0].resolve(problem());
  await pending;
  h.state.contents.mods[0].size++;
  await h.click("file");
  assert.equal(h.requests.length, 2);
  assert.equal(h.navigations.length, 0);
  assert.equal(h.catalogs.length, 0);
  h.requests[1].resolve(report());
  await flush();
  await h.click("file");
  assert.equal(h.navigations.length, 0);
});

test("disabled, stale-scope, invalid-index and different-profile actions do nothing", async () => {
  const h = harness(), pending = h.ui.open("a");
  h.requests[0].resolve(problem());
  await pending;
  await h.click("file", 0, 0, {disabled: true});
  await h.click("file", 0, 0, {closest(selector) {return selector === "[data-mod-conflicts-dialog]" ? {} : this;}});
  await h.click("file", -1);
  await h.click("file", 80);
  await h.click("file", 0, -1);
  await h.click("file", 0, 2);
  await h.click("catalog", "invalid");
  h.state.active = "b";
  await h.click("file");
  await h.click("catalog");
  assert.equal(h.requests.length, 1);
  assert.equal(h.navigations.length, 0);
  assert.equal(h.catalogs.length, 0);
});

test("untrusted metadata and notices remain inert throughout modal rendering", async () => {
  const h = harness(), pending = h.ui.open("a"), payload = '<img src=x onerror="globalThis.attacked=true">';
  const data = problem();
  data.findings[0] = finding({source: identity("problem.jar", "problem", {name: payload}), reason: payload, recommendation: payload});
  data.notice = payload;
  h.requests[0].resolve(data);
  await pending;
  assert.doesNotMatch(h.node.innerHTML, /<img|<script/);
  assert.match(h.node.innerHTML, /&lt;img/);
  assert.equal(h.context.attacked, undefined);
});
