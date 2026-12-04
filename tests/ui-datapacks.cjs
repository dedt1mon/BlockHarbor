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
function overview(data = state(), overrides = {}) {
  const local = data.scope === "world" ? data.packs.filter(row => row.source === "world") : [];
  const shared = data.packs.filter(row => row.source !== "world").map(row => ({...row, readOnly: true, canChange: false}));
  return {id: data.id, profile: data.profile, targetLabel: "Все миры сборки «" + data.profile.name + "»", running: data.running,
    runningReason: data.runningReason, warnings: [], sharedPacks: shared,
    worlds: [{name: target.world, packs: local, supported: data.supported, reason: data.reason, warnings: []},
      {name: "Второй мир", packs: [], supported: true, warnings: []}], ...overrides};
}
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
  let host, timer = 0, refreshes = 0, modalTitle = "";
  const requests = [], timers = new Map(), notices = [], closes = [], globalListeners = {};
  const dialog = {open: false};
  const context = {window: {}, URLSearchParams, Set, WeakMap, encodeURIComponent, document: {
    querySelector: selector => selector === "#dialog" ? dialog : host,
    querySelectorAll: () => [], addEventListener: (type, callback) => {globalListeners[type] = callback;},
  }, modal(title, markup) {modalTitle = title; if (host) host.isConnected = false; host = node(); host.innerHTML = markup; dialog.open = true;},
  whenDialogClosed(_dialog, scope, callback) {closes.push({scope, callback});},
  closeDialog() {dialog.open = false; closes.forEach(row => row.callback());},
  api(url, options = {}) {const request = deferred(); requests.push({url, options, ...request}); return request.promise;},
  notice(...args) {notices.push(args);}, refresh: async () => {refreshes++;},
  esc: value => String(value ?? "").replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]),
  ic: () => "", setTimeout(callback, delay) {timers.set(++timer, {callback, delay}); return timer;}, clearTimeout: id => timers.delete(id),
  lastJob: "", acceptedJobGeneration: 0};
  vm.createContext(context); vm.runInContext(source, context);
  return {requests, timers, notices, dialog,
    get host() {return host;}, get modalTitle() {return modalTitle;}, get refreshes() {return refreshes;}, get lastJob() {return context.lastJob;},
    render: profile => context.window.DatapacksUI.render(profile),
    open: (id = target.id, world = target.world) => context.window.DatapacksUI.openWorld(id, world),
    async loaded(data = state()) {const opened = data.scope === "build" ? context.window.DatapacksUI.openBuild(data.id) : context.window.DatapacksUI.openWorld(data.id, data.world); requests.at(-1).resolve(overview(data)); await opened;},
    async loadOverview(data = overview(), world = "") {const opened = world ? context.window.DatapacksUI.openWorld(data.id, world) : context.window.DatapacksUI.openBuild(data.id); requests.at(-1).resolve(data); await opened;},
    async preview(data = preview()) {const pending = this.file(); requests.at(-1).resolve(data); await pending;},
    file(file = {name: "pack.zip", size: 512}) {const input = node({datapackFile: ""}); input.files = [file]; return host.listeners.change({target: input});},
    click(action, index = "0", worldIndex = "0") {return host.listeners.click({target: node({datapackAction: action, datapackIndex: index, datapackWorldIndex: worldIndex})});},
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

test("compatibility and worldgen acknowledgement gate installation, dependencies are automatic", () => {
  assert.equal(helpers.mayInstall(preview()), true);
  for (const status of ["incompatible", "unconfirmed", undefined]) assert.equal(helpers.mayInstall(preview({compatibility: {status}})), false);
  for (const override of [{blocked: true}, {running: true}, {errors: ["collision"]}, {supported: false}, {token: ""}]) assert.equal(helpers.mayInstall(preview(override)), false);
  const value = preview({paxiConsentRequired: true, worldgen: true});
  assert.equal(helpers.mayInstall(value, {consentPaxi: true}), false);
  assert.equal(helpers.mayInstall(value, {acknowledgeRisk: true}), true);
  assert.equal(helpers.mayInstall(value, {consentPaxi: true, acknowledgeRisk: true}), true);
});

test("world requests retain exact build/world and reject a different destination", async () => {
  const h = harness();
  const opened = h.open();
  assert.equal(h.requests[0].url, "/api/datapacks/worlds?id=build-a");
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
  assert.match(h.host.innerHTML, /Общие пакеты сборки/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-action="(?:disable|remove)"/);
  assert.doesNotMatch(h.host.innerHTML, /<img/);
  assert.match(h.host.innerHTML, /&lt;img/);
});

test("opening a build lists worlds with no implied target and only Add/Refresh", async () => {
  const h = harness();
  await h.loadOverview();
  assert.equal(h.requests[0].url, "/api/datapacks/worlds?id=build-a");
  assert.equal(h.modalTitle, "Датапаки сборки");
  assert.doesNotMatch(h.host.innerHTML, /<h2>Датапаки сборки/);
  assert.match(h.host.innerHTML, /Все миры сборки/);
  assert.match(h.host.innerHTML, /Мой мир/);
  assert.match(h.host.innerHTML, /Второй мир/);
  assert.match(h.host.innerHTML, /data-datapack-action="pick"[^>]*disabled/);
  assert.doesNotMatch(h.host.innerHTML, /Выбрать мир|scope-world|scope-build|Для работы нужен Paxi|всех существующих и новых/);
  await h.file();
  assert.equal(h.requests.length, 1, "No implicit upload to all worlds");
  await h.click("select-world", "0", "1");
  assert.match(h.host.innerHTML, /data-datapack-world-index="1" aria-pressed="true"/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-action="pick"[^>]*disabled/);
  const pending = h.file();
  assert.match(h.requests[1].url, /scope=world&world=%D0%92%D1%82%D0%BE%D1%80%D0%BE%D0%B9/);
  h.requests[1].resolve(preview({world: "Второй мир"})); await pending;
  assert.equal(h.requests.filter(row => /scope=build/.test(row.url)).length, 0);
});

test("refresh preserves selection and late overview responses cannot replace current data", async () => {
  const h = harness(); await h.loaded();
  const old = h.click("reload");
  await h.click("select-world", "0", "1");
  const current = h.click("reload");
  h.requests[2].resolve(overview(state(), {targetLabel: "Актуальная сборка"})); await current;
  h.requests[1].resolve(overview(state(), {targetLabel: "Устаревшая сборка"})); await old;
  assert.match(h.host.innerHTML, /Актуальная сборка/);
  assert.doesNotMatch(h.host.innerHTML, /Устаревшая сборка/);
  assert.match(h.host.innerHTML, /data-datapack-world-index="1" aria-pressed="true"/);
});

test("refresh removes a disappeared target instead of falling back to another world", async () => {
  const h = harness(); await h.loaded();
  const reload = h.click("reload");
  h.requests[1].resolve(overview(state(), {worlds: [{name: "Второй мир", packs: [], supported: true}]})); await reload;
  assert.match(h.host.innerHTML, /data-datapack-action="pick"[^>]*disabled/);
  await h.file();
  assert.equal(h.requests.length, 2);
});

test("inherited ZIP removal is revalidated and explicitly confirmed for all worlds", async () => {
  const pack = {...state().packs[0], name: "shared.zip", source: "build"};
  const h = harness();
  await h.loaded(state({packs: [{...pack, readOnly: true, canChange: false}]}));
  assert.match(h.host.innerHTML, /data-datapack-action="remove-shared"/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-action="remove"/);
  const remove = h.click("remove-shared");
  assert.match(h.requests[1].url, /scope=build&world=$/);
  assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
  h.requests[1].resolve(state({scope: "build", world: "", targetLabel: "Все миры сборки «Первая сборка»", packs: [pack]}));
  await remove;
  assert.match(h.host.innerHTML, /Все миры сборки «Первая сборка»/);
  assert.match(h.host.innerHTML, /Создать копии всех миров этой сборки/);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  await h.check("[data-datapack-risk]", true);
  h.click("confirm-change");
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {id: target.id, scope: "build", world: "", name: "shared.zip", operation: "remove", expectedSha256: pack.sha256, backup: true, acknowledgeRisk: true});
});

test("an inherited file changed or made read-only cannot be removed by its stale world row", async () => {
  const pack = {...state().packs[0], name: "shared.zip", source: "build"};
  for (const changed of [{...pack, sha256: "b".repeat(64)}, {...pack, readOnly: true, reason: "Порядок автора сохранён"}]) {
    const h = harness(); await h.loaded(state({packs: [{...pack, readOnly: true}]}));
    const remove = h.click("remove-shared");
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
  h.requests[2].resolve(overview()); await back;
  h.requests[1].resolve(preview()); await upload;
  assert.match(h.host.innerHTML, /Все миры сборки/);
  assert.doesNotMatch(h.host.innerHTML, /Проверка перед установкой/);
  assert.equal(h.requests[3].url, "/api/datapacks/discard");
});

test("dependency installation has no consent checkbox, backup defaults on and duplicate submit stays single", async () => {
  const h = harness(); await h.loaded();
  await h.preview(preview({paxiConsentRequired: true, paxi: {required: [{name: "Paxi", version: "5.1.3"}, {name: "YUNG API", version: "5.1.9"}]}}));
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-consent|Добавить поддержку|Paxi|YUNG/);
  assert.equal(h.host.querySelector("[data-datapack-backup]").checked, true);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, false);
  const submitting = h.click("install"); await h.click("install");
  assert.equal(h.requests.filter(row => row.url.endsWith("/install")).length, 1);
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {token: "preview-one", backup: true, acknowledgeRisk: false});
  h.requests[2].resolve({id: "job-a", kind: "datapack-install", profile: target.id, datapackScope: "world", datapackWorld: target.world, datapackToken: "preview-one", busy: true});
  await submitting;
  assert.equal(h.lastJob, "job-a"); assert.equal(h.timers.size, 1);
  h.close();
  assert.equal(h.timers.size, 0);
  assert.equal(h.requests.some(row => row.url.endsWith("/discard")), false, "An accepted worker owns its staged ZIP");
});

test("blocked preview never enables install even when risk is acknowledged", async () => {
  const h = harness(); await h.loaded(); await h.preview(preview({blocked: true, errors: ["Имя уже занято"]}));
  assert.match(h.host.innerHTML, /Имя уже занято/);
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
    assert.deepEqual(JSON.parse(h.requests[1].options.body), {...target, name: "example.zip", operation, expectedSha256: "a".repeat(64), backup: true, acknowledgeRisk: true});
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
  assert.match(h.requests[4].url, /^\/api\/datapacks\/worlds\?/);
  h.requests[4].resolve(overview());
  await pending;
  assert.equal(h.host.querySelector("[data-datapack-error]").textContent, "Download failed");
  h.close();
  assert.equal(h.requests.filter(row => row.url.endsWith("/discard")).length, 1);
});

test("unsupported scope exposes no enabled mutation action", async () => {
  const h = harness(); await h.loaded(state({supported: false, reason: "Unsupported provider"}));
  assert.match(h.host.innerHTML, /data-datapack-action="remove"[^>]*disabled/);
  await h.click("disable");
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
  assert.equal(h.requests.length, 1);
});

test("world file presence does not claim the pack is selected inside Minecraft", async () => {
  const h = harness(); await h.loaded();
  assert.match(h.host.innerHTML, /<small>Установлен/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-action="disable"|Если пакет был отключён в самой игре|<small>Включён/);
});


test("Delete belongs to its exact world and pack even when another world is selected", async () => {
  const h = harness(); const pack = state().packs[0];
  await h.loadOverview(overview(state(), {worlds: [
    {name: target.world, packs: [pack], supported: true},
    {name: "Второй мир", packs: [{...pack, name: "example.zip", sha256: "b".repeat(64)}, {...pack, name: "keep.zip"}], supported: true},
  ]}));
  await h.click("select-world", "0", "0");
  await h.click("remove", "0", "1");
  assert.match(h.host.innerHTML, /Мир «Второй мир»/);
  assert.match(h.host.innerHTML, /example.zip/);
  assert.doesNotMatch(h.host.innerHTML, /keep.zip/);
  await h.click("select-world", "0", "0");
  await h.check("[data-datapack-risk]", true);
  h.click("confirm-change");
  assert.deepEqual(JSON.parse(h.requests[1].options.body), {id: target.id, scope: "world", world: "Второй мир", name: "example.zip", operation: "remove", expectedSha256: "b".repeat(64), backup: true, acknowledgeRisk: true});
});

test("world selection cannot change a staged preview destination", async () => {
  const h = harness(); await h.loaded(); await h.preview();
  await h.click("select-world", "0", "1");
  h.click("install");
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {token: "preview-one", backup: true, acknowledgeRisk: false});
  const pending = h.requests[2];
  pending.resolve({id: "wrong-world", kind: "datapack-install", profile: target.id, datapackScope: "world", datapackWorld: "Второй мир", datapackToken: "preview-one", busy: true});
  await flush();
  assert.equal(h.lastJob, "");
});

test("world inventory rejects duplicate names and escapes untrusted world names", async () => {
  const h = harness();
  await h.loadOverview(overview(state(), {worlds: [{name: '<img src=x onerror="evil">', packs: [], supported: true}]}));
  assert.doesNotMatch(h.host.innerHTML, /<img/);
  assert.match(h.host.innerHTML, /&lt;img/);
  const reload = h.click("reload");
  h.requests[1].resolve(overview(state(), {worlds: [{name: "Same", packs: []}, {name: "Same", packs: []}]})); await reload;
  assert.match(h.host.querySelector("[data-datapack-error]").textContent, /другой сборке/);
});

test("world rows expose no duplicate Datapacks entry beside backups", () => {
  const worlds = fs.readFileSync(path.join(__dirname, "..", "ui", "build-care.js"), "utf8");
  assert.match(worlds, /data-build-datapacks/);
  assert.doesNotMatch(worlds, /data-world-datapacks/);
});


test("an overview requested before a deletion review cannot replace its destination or confirmation", async () => {
  const h = harness(); await h.loaded();
  const reload = h.click("reload");
  await h.click("remove");
  h.requests[1].resolve(overview(state(), {worlds: [{name: "Второй мир", packs: [state().packs[0]], supported: true}]})); await reload;
  assert.match(h.host.innerHTML, /Удалить датапак\?/);
  assert.match(h.host.innerHTML, /Мир «Мой мир»/);
  assert.doesNotMatch(h.host.innerHTML, /Мир «Второй мир»/);
  await h.check("[data-datapack-risk]", true);
  h.click("confirm-change");
  assert.equal(JSON.parse(h.requests[2].options.body).world, target.world);
});

test("removing an existing global pack does not require an installed or supported provider", async () => {
  const pack = {...state().packs[0], source: "build", name: "existing.zip"};
  const h = harness(); await h.loaded(state({packs: [{...pack, readOnly: true}]}));
  const remove = h.click("remove-shared");
  h.requests[1].resolve(state({scope: "build", world: "", supported: false, reason: "Provider unsupported", packs: [pack], targetLabel: "Все миры сборки «Первая сборка»"})); await remove;
  assert.match(h.host.innerHTML, /Удалить датапак из всех миров/);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  await h.check("[data-datapack-risk]", true);
  h.click("confirm-change");
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {id: target.id, scope: "build", world: "", name: "existing.zip", operation: "remove", expectedSha256: pack.sha256, backup: true, acknowledgeRisk: true});
});

test("cancelling global verification prevents a late response replacing the world list", async () => {
  const pack = {...state().packs[0], source: "build", name: "existing.zip"};
  const h = harness(); await h.loaded(state({packs: [{...pack, readOnly: true}]}));
  const remove = h.click("remove-shared");
  const back = h.click("back");
  h.requests[2].resolve(overview()); await back;
  h.requests[1].resolve(state({scope: "build", world: "", packs: [pack]})); await remove;
  assert.match(h.host.innerHTML, /datapack-world-list/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
  assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
});


test("a disabled shared pack can be enabled with automatic dependencies after exact global review", async () => {
  const pack = {...state().packs[0], source: "build", name: "existing.zip.disabled", enabled: false, worldgen: true};
  const h = harness(); await h.loaded(state({packs: [{...pack, readOnly: true}]}));
  assert.match(h.host.innerHTML, /Включить для всех миров/);
  const enabling = h.click("enable-shared");
  h.requests[1].resolve(state({scope: "build", world: "", supported: true, paxi: {status: "missing", required: [{name: "Paxi"}]}, packs: [pack], targetLabel: "Все миры сборки «Первая сборка»"})); await enabling;
  assert.match(h.host.innerHTML, /Включить датапак для всех миров/);
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-consent|Paxi/);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, true);
  await h.check("[data-datapack-risk]", true);
  h.click("confirm-change");
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {id: target.id, scope: "build", world: "", name: "existing.zip.disabled", operation: "enable", expectedSha256: pack.sha256, backup: true, acknowledgeRisk: true});
});

test("an incompatible provider blocks shared enable without losing its removal path", async () => {
  const pack = {...state().packs[0], source: "build", name: "existing.zip.disabled", enabled: false};
  const h = harness(); await h.loaded(state({packs: [{...pack, readOnly: true}]}));
  const enabling = h.click("enable-shared");
  h.requests[1].resolve(state({scope: "build", world: "", supported: false, reason: "Provider unsupported", packs: [pack]})); await enabling;
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
  assert.equal(h.host.querySelector("[data-datapack-error]").textContent, "Provider unsupported");
  assert.match(h.host.innerHTML, /data-datapack-action="remove-shared"/);
  assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
});


test("Cancel retires an enabled deletion confirmation before a delayed overview response", async () => {
  const h = harness(); await h.loaded();
  await h.click("remove");
  await h.check("[data-datapack-risk]", true);
  assert.equal(h.host.querySelector("[data-datapack-confirm]").disabled, false);
  const back = h.click("back");
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
  assert.match(h.host.innerHTML, /Читаем миры сборки/);
  await h.click("confirm-change");
  assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
  assert.equal(h.requests.length, 2);
  h.requests[1].resolve(overview()); await back;
  assert.match(h.host.innerHTML, /datapack-world-list/);
  await h.click("confirm-change");
  assert.equal(h.requests.filter(row => row.url.endsWith("/change")).length, 0);
});

test("Cancel retires an install confirmation and staged token while overview loading is delayed", async () => {
  const h = harness(); await h.loaded(); await h.preview();
  const back = h.click("back");
  assert.equal(h.requests[2].url, "/api/datapacks/discard");
  assert.doesNotMatch(h.host.innerHTML, /data-datapack-confirm/);
  await h.click("install");
  assert.equal(h.requests.filter(row => row.url.endsWith("/install")).length, 0);
  h.requests[2].resolve({ok: true});
  h.requests[3].resolve(overview()); await back;
  assert.match(h.host.innerHTML, /datapack-world-list/);
});

test("a stale overview cannot repaint an accepted mutation job or change its target", async () => {
  const h = harness(); await h.loaded();
  const oldOverview = h.click("reload");
  await h.click("remove");
  await h.check("[data-datapack-risk]", true);
  const removing = h.click("confirm-change");
  assert.equal(h.requests[2].url, "/api/datapacks/change");
  h.requests[2].resolve({id: "remove-owned", kind: "datapack-change", profile: target.id, datapackScope: "world", datapackWorld: target.world, datapackName: "example.zip", datapackOperation: "remove", busy: true});
  await removing;
  h.requests[1].resolve(overview(state(), {targetLabel: "Stale overview"})); await oldOverview;
  assert.match(h.host.innerHTML, /datapack-progress/);
  assert.doesNotMatch(h.host.innerHTML, /Stale overview|datapack-world-list/);
  assert.equal(h.lastJob, "remove-owned");
  assert.equal(h.timers.size, 1);
  assert.deepEqual(JSON.parse(h.requests[2].options.body), {...target, name: "example.zip", operation: "remove", expectedSha256: "a".repeat(64), backup: true, acknowledgeRisk: true});
});
