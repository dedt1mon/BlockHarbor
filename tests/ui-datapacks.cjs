const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const helpers = require("../ui/datapacks.js");
const source = fs.readFileSync(path.join(__dirname, "..", "ui", "datapacks.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const target = {id: "build-a", scope: "world", world: "Мой мир"};
const good = {status: "compatible", message: "Совместим с Minecraft 1.21.1", format: 48, targetFormat: 48};
const state = (overrides = {}) => ({...target, profile: {id: target.id, name: "Первая сборка", version: "1.21.1", loader: "neoforge"}, targetLabel: "Первая сборка → Мой мир", supported: true, reason: "", warnings: [], running: false,
  packs: [{name: "example.zip", filename: "example.zip", sha256: "a".repeat(64), enabled: true, source: "world", compatibility: good, size: 1024, readOnly: false}],
  paxi: {status: "ready", message: "", required: []}, ...overrides});
const preview = (overrides = {}) => ({...state(), token: "preview-one", name: "pack.zip", size: 512, compatibility: good, blocked: false, errors: [], paxiConsentRequired: false, worldgen: false, ...overrides});
function deferred() {let resolve, reject; const promise = new Promise((yes, no) => {resolve = yes; reject = no;}); return {promise, resolve, reject};}
function node(dataset = {}) {
  let html = "";
  const children = new Map(), listeners = {};
  return {dataset, listeners, isConnected: true, checked: false, disabled: false, hidden: false, value: "", files: [], textContent: "",
    set innerHTML(value) {html = value; children.clear();}, get innerHTML() {return html;},
    querySelector(selector) {
      if (!children.has(selector)) {
        const child = node();
        child.checked = selector === "[data-datapack-backup]" && /data-datapack-backup checked/.test(html);
        children.set(selector, child);
      }
      return children.get(selector);
    },
    closest() {return this;}, click() {},
    matches(selector) {return selector.split(", ").some(part => part.replace(/^\[data-/, "").replace(/\]$/, "").replace(/-([a-z])/g, (_, letter) => letter.toUpperCase()) in dataset);},
    addEventListener(type, callback) {listeners[type] = callback;},
    insertAdjacentHTML(_where, value) {html += value;},
  };
}
function harness() {
  let host, timer = 0, refreshes = 0;
  const requests = [], timers = new Map(), notices = [], closes = [], globalListeners = {};
  const dialog = {open: false};
  const context = {window: {}, URLSearchParams, Set, WeakMap, encodeURIComponent, document: {
    querySelector: selector => selector === "#dialog" ? dialog : host,
    querySelectorAll: () => [], addEventListener: (type, callback) => {globalListeners[type] = callback;},
  }, modal(_title, markup) {if (host) host.isConnected = false; host = node(); host.innerHTML = markup; dialog.open = true;},
  whenDialogClosed(_dialog, scope, callback) {closes.push({scope, callback});},
  closeDialog() {dialog.open = false; closes.forEach(row => row.callback());},
  api(url, options = {}) {const request = deferred(); requests.push({url, options, ...request}); return request.promise;},
  notice(...args) {notices.push(args);}, refresh: async () => {refreshes++;},
  esc: value => String(value ?? "").replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]),
  ic: () => "", setTimeout(callback, delay) {timers.set(++timer, {callback, delay}); return timer;}, clearTimeout: id => timers.delete(id),
  lastJob: "", acceptedJobGeneration: 0};
  vm.createContext(context); vm.runInContext(source, context);
  return {requests, timers, notices, dialog,
    get host() {return host;}, get refreshes() {return refreshes;}, get lastJob() {return context.lastJob;},
    render: profile => context.window.DatapacksUI.render(profile),
    open: (id = target.id, world = target.world) => context.window.DatapacksUI.openWorld(id, world),
    async loaded(data = state()) {const opened = data.scope === "build" ? context.window.DatapacksUI.openBuild(data.id) : context.window.DatapacksUI.openWorld(data.id, data.world); requests.at(-1).resolve(data); await opened;},
    async preview(data = preview()) {const pending = this.file(); requests.at(-1).resolve(data); await pending;},
    file(file = {name: "pack.zip", size: 512}) {const input = node({datapackFile: ""}); input.files = [file]; return host.listeners.change({target: input});},
    click(action, index = "0") {return host.listeners.click({target: node({datapackAction: action, datapackIndex: index})});},
    check(selector, checked) {host.querySelector(selector).checked = checked; const dataset = {[selector.slice(6, -1).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())]: ""}; return host.listeners.change({target: node(dataset)});},
    close: context.closeDialog,
    async tick() {const [id, item] = timers.entries().next().value || []; assert.ok(item); timers.delete(id); item.callback(); await flush();},
  };
}

test("datapack code performs no startup reads and render binds only its build", () => {
  const h = harness();
  assert.equal(h.requests.length, 0); assert.equal(h.timers.size, 0);
  assert.match(h.render({id: "build-b"}), /data-datapack-id="build-b"/);
  assert.match(h.render({id: 'x"<img>'}), /&quot;&lt;img&gt;/);
  assert.equal(h.requests.length, 0);
});

test("compatibility and both consents are independent installation gates", () => {
  assert.equal(helpers.mayInstall(preview()), true);
  for (const status of ["incompatible", "unconfirmed", undefined]) assert.equal(helpers.mayInstall(preview({compatibility: {status}})), false);
  for (const override of [{blocked: true}, {running: true}, {errors: ["collision"]}, {supported: false}, {token: ""}]) assert.equal(helpers.mayInstall(preview(override)), false);
  const value = preview({paxiConsentRequired: true, worldgen: true});
  assert.equal(helpers.mayInstall(value, {consentPaxi: true}), false);
  assert.equal(helpers.mayInstall(value, {acknowledgeRisk: true}), false);
  assert.equal(helpers.mayInstall(value, {consentPaxi: true, acknowledgeRisk: true}), true);
});

test("world requests retain exact build/world and reject a different destination", async () => {
  const h = harness();
  const opened = h.open();
  assert.match(h.requests[0].url, /id=build-a&scope=world&world=/);
  h.requests[0].resolve(state({id: "build-b"})); await opened;
  assert.match(h.host.querySelector("[data-datapack-error]").textContent, /другой сборке/);
  assert.equal(helpers.sameTarget(state({scope: "build", world: ""}), target), false);
});

test("author-configured and unverified inherited files have no mutation controls", async () => {
  const h = harness();
  await h.loaded(state({packs: [
    {...state().packs[0], source: "build", readOnly: true, sha256: "", name: '<img src=x onerror="evil">'},
    {...state().packs[0], source: "configured", readOnly: true},
  ]}));
  assert.match(h.host.innerHTML, /Для всех миров этой сборки/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-action="(?:disable|remove)"/);
  assert.doesNotMatch(h.host.innerHTML, /<img/);
  assert.match(h.host.innerHTML, /&lt;img/);
});

test("a build without a selected world opens the shared manager without inventing a world", async () => {
  const h = harness();
  await h.loaded(state({scope: "build", world: "", packs: []}));
  assert.match(h.requests[0].url, /id=build-a&scope=build&world=$/);
  assert.match(h.host.innerHTML, /data-datapack-action="scope-world"[^>]*disabled/);
  assert.match(h.host.innerHTML, /data-datapack-action="worlds"/);
  await h.click("scope-world");
  assert.equal(h.requests.length, 1);
});

test("scope switching preserves the selected world and ignores stale responses", async () => {
  const h = harness(); await h.loaded();
  const toBuild = h.click("scope-build");
  assert.match(h.requests[1].url, /scope=build&world=$/);
  const toWorld = h.click("scope-world");
  assert.match(h.requests[2].url, /scope=world&world=/);
  h.requests[2].resolve(state()); await toWorld;
  h.requests[1].resolve(state({scope: "build", world: "", targetLabel: "Устаревшая область сборки"})); await toBuild;
  assert.match(h.host.innerHTML, /Датапаки мира/);
  assert.doesNotMatch(h.host.innerHTML, /Устаревшая область сборки/);
});

test("inherited ZIP removal is revalidated and explicitly confirmed for all worlds", async () => {
  const pack = {...state().packs[0], name: "shared.zip", source: "build"};
  const h = harness();
  await h.loaded(state({packs: [{...pack, readOnly: true, canChange: false}]}));
  assert.match(h.host.innerHTML, /data-datapack-action="remove"/);
  const remove = h.click("remove");
  assert.match(h.requests[1].url, /scope=build&world=$/);
  assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
  h.requests[1].resolve(state({scope: "build", world: "", targetLabel: "Все миры сборки «Первая сборка»", packs: [pack]}));
  await remove;
  assert.match(h.host.innerHTML, /Все миры сборки «Первая сборка»/);
  assert.match(h.host.innerHTML, /Создать копии всех миров этой сборки/);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  await h.check("[data-datapack-risk]", true);
  h.click("confirm-change");
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {id: target.id, scope: "build", world: "", name: "shared.zip", operation: "remove", expectedSha256: pack.sha256, backup: true, consentPaxi: false, acknowledgeRisk: true});
});

test("an inherited file changed or made read-only cannot be removed by its stale world row", async () => {
  const pack = {...state().packs[0], name: "shared.zip", source: "build"};
  for (const changed of [{...pack, sha256: "b".repeat(64)}, {...pack, readOnly: true, reason: "Порядок автора сохранён"}]) {
    const h = harness(); await h.loaded(state({packs: [{...pack, readOnly: true}]}));
    const remove = h.click("remove");
    h.requests[1].resolve(state({scope: "build", world: "", packs: [changed]})); await remove;
    assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
    assert.ok(h.host.querySelector("[data-datapack-error]").textContent);
    assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
  }
});

test("late preview after closing discards the token without installing", async () => {
  const h = harness(); await h.loaded();
  const pending = h.file(); h.close();
  h.requests[1].resolve(preview()); await pending;
  assert.equal(h.requests[2].url, "/api/datapacks/discard");
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {token: "preview-one"});
  assert.equal(h.requests.filter(row => row.url.endsWith("/install")).length, 0);
});

test("cancelled preview cannot replace the reopened file list", async () => {
  const h = harness(); await h.loaded();
  const upload = h.file(); const back = h.click("back");
  h.requests[2].resolve(state()); await back;
  h.requests[1].resolve(preview()); await upload;
  assert.match(h.host.innerHTML, /Датапаки мира/);
  assert.doesNotMatch(h.host.innerHTML, /Проверка перед установкой/);
  assert.equal(h.requests[3].url, "/api/datapacks/discard");
});

test("Paxi consent is unchecked, backup checked, and duplicate confirm submits once", async () => {
  const h = harness(); await h.loaded();
  await h.preview(preview({paxiConsentRequired: true, paxi: {required: [{name: "Paxi", version: "5.1.3"}, {name: "YUNG API", version: "5.1.9"}]}}));
  assert.equal(h.host.querySelector("[data-datapack-consent]").checked, false);
  assert.equal(h.host.querySelector("[data-datapack-backup]").checked, true);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  await h.click("install");
  assert.equal(h.requests.length, 2);
  await h.check("[data-datapack-consent]", true);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, false);
  const submitting = h.click("install"); await h.click("install");
  assert.equal(h.requests.filter(row => row.url.endsWith("/install")).length, 1);
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {token: "preview-one", backup: true, consentPaxi: true, acknowledgeRisk: false});
  h.requests[2].resolve({id: "job-a", kind: "datapack-install", profile: target.id, datapackScope: "world", datapackWorld: target.world, datapackToken: "preview-one", busy: true});
  await submitting;
  assert.equal(h.lastJob, "job-a"); assert.equal(h.timers.size, 1);
  h.close();
  assert.equal(h.timers.size, 0);
  assert.equal(h.requests.some(row => row.url.endsWith("/discard")), false, "An accepted worker owns its staged ZIP");
});

test("blocked preview never enables install even when consent is checked", async () => {
  const h = harness(); await h.loaded(); await h.preview(preview({blocked: true, errors: ["Имя уже занято"]}));
  assert.match(h.host.innerHTML, /Имя уже занято/);
  await h.check("[data-datapack-consent]", true);
  await h.check("[data-datapack-risk]", true);
  await h.click("install");
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  assert.equal(h.requests.length, 2);
});

test("disable/remove require risk acknowledgement and submit the listed file fingerprint", async () => {
  for (const operation of ["disable", "remove"]) {
    const h = harness(); await h.loaded(); await h.click(operation);
  assert.match(h.host.innerHTML, /Мир может зависеть от этого датапака/);
    assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
    await h.click("confirm-change"); assert.equal(h.requests.length, 1);
    await h.check("[data-datapack-risk]", true);
    assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, false);
    h.click("confirm-change");
    assert.deepEqual(JSON.parse(h.requests[1].options.body), {...target, name: "example.zip", operation, expectedSha256: "a".repeat(64), backup: true, consentPaxi: false, acknowledgeRisk: true});
  }
});

test("an uncertain POST attaches only to its exact operation, without resubmission", async () => {
  const h = harness(); await h.loaded(); await h.preview();
  const submit = h.click("install");
  h.requests[2].reject(Object.assign(Error("connection"), {connection: true})); await flush();
  assert.equal(h.requests[3].url, "/api/job");
  h.requests[3].resolve({id: "unrelated", kind: "datapack-install", profile: "build-b", datapackScope: "world", datapackWorld: target.world, datapackToken: "preview-one", busy: true});
  await submit;
  assert.match(h.host.querySelector("[data-datapack-error]").textContent, /Не отправляем операцию повторно/);
  assert.equal(h.requests.filter(row => row.url.endsWith("/install")).length, 1);
  assert.equal(h.timers.size, 0);
});

test("job identity also distinguishes scope, world, filename and operation", () => {
  const request = {...target, name: "pack.zip", operation: "disable"};
  const job = {id: "job", kind: "datapack-change", profile: target.id, datapackScope: "world", datapackWorld: target.world, datapackName: "pack.zip", datapackOperation: "disable"};
  assert.equal(helpers.jobMatches(job, request), true);
  for (const override of [{datapackScope: "build"}, {datapackWorld: "Other"}, {datapackName: "other.zip"}, {datapackOperation: "remove"}, {profile: "build-b"}]) assert.equal(helpers.jobMatches({...job, ...override}, request), false);
});

test("re-enabling a worldgen pack requires its own explicit acknowledgement", async () => {
  const h = harness();
  await h.loaded(state({packs: [{...state().packs[0], name: "generation.zip.disabled", enabled: false, worldgen: true}]}));
  await h.click("enable");
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  assert.equal(h.host.querySelector("[data-datapack-risk]").checked, false);
  await h.click("confirm-change");
  assert.equal(h.requests.length, 1);
  await h.check("[data-datapack-risk]", true);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, false);
  assert.equal(helpers.needsChangeRisk("enable", {worldgen: false}), false);
});

test("five closed previews each release their token instead of exhausting the server cap", async () => {
  const h = harness();
  for (let index = 0; index < 5; index++) {
    await h.loaded();
    await h.preview(preview({token: "preview-" + index}));
    h.close();
    const discarded = h.requests.at(-1);
    assert.equal(discarded.url, "/api/datapacks/discard");
    assert.deepEqual(JSON.parse(discarded.options.body), {token: "preview-" + index});
    discarded.resolve({ok: true});
  }
  assert.equal(h.requests.filter(row => row.url.endsWith("/discard")).length, 5);
  assert.equal(h.requests.filter(row => row.url.endsWith("/install")).length, 0);
});

test("terminal failed jobs release previews before offering a new file", async () => {
  const h = harness(); await h.loaded(); await h.preview();
  const pending = h.click("install");
  h.requests[2].resolve({id: "job-a", kind: "datapack-install", profile: target.id, datapackScope: "world", datapackWorld: target.world, datapackToken: "preview-one", busy: false, ok: false, message: "Download failed"});
  await flush();
  assert.equal(h.requests[3].url, "/api/datapacks/discard");
  h.requests[3].resolve({ok: true});
  assert.match(h.requests[4].url, /^\/api\/datapacks\/state\?/);
  h.requests[4].resolve(state());
  await pending;
  assert.equal(h.host.querySelector("[data-datapack-error]").textContent, "Download failed");
  h.close();
  assert.equal(h.requests.filter(row => row.url.endsWith("/discard")).length, 1);
});

test("unsupported scope exposes no enabled mutation action", async () => {
  const h = harness(); await h.loaded(state({supported: false, reason: "Unsupported provider"}));
  assert.match(h.host.innerHTML, /data-datapack-action="disable"[^>]*disabled/);
  assert.match(h.host.innerHTML, /data-datapack-action="remove"[^>]*disabled/);
  await h.click("disable");
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
  assert.equal(h.requests.length, 1);
});

test("world file presence does not claim the pack is selected inside Minecraft", async () => {
  const h = harness(); await h.loaded();
  assert.match(h.host.innerHTML, /Только этот мир · Установлен/);
  assert.match(h.host.innerHTML, /Если пакет был отключён в самой игре/);
  assert.doesNotMatch(h.host.innerHTML, /Только этот мир · Включён/);
});
