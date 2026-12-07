// Exercise the production Development UI. This is not a two-PC join test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const i18n = require("../ui/i18n.js");
const source = fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const ids = ["a".repeat(32), "b".repeat(32), "c".repeat(32)];
const profiles = ["d".repeat(32), "e".repeat(32)];
const hashes = ["1".repeat(64), "2".repeat(64), "3".repeat(64)];

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
  return {promise, resolve, reject};
}
function row(index, changes = {}) {
  return {runId: ids[index], profile: profiles[index % 2], slot: index,
    capture: "captured-before-start", reason: null, snapshotId: hashes[index],
    runtime: {minecraft: "1.20.1", loader: "fabric", loaderVersion: "0.16.10", installedId: "fabric-loader-0.16.10-1.20.1"},
    fileCount: 3, byteCount: 120, compatibility: "unconfirmed", shareable: false, ...changes};
}
function result(changes = {}) {
  return {requiredSnapshotId: hashes[0], candidateSnapshotId: hashes[1], compositionMatch: "exact",
    compatibility: "unconfirmed", shareable: false, missing: [], extra: [], changed: [], runtimeDifferences: [], reasons: [], ...changes};
}
function outputNode() {
  let text = "", html = "";
  return {hidden: true, get textContent() {return text;}, set textContent(value) {text = String(value); html = "";},
    get innerHTML() {return html;}, set innerHTML(value) {html = String(value); text = "";}};
}
function harness() {
  const requests = [], notices = [], modals = [], nodes = new Map();
  let form = null, refreshes = 0;
  const dialog = {open: false, addEventListener() {}, removeEventListener() {}};
  const dummy = {addEventListener() {}, classList: {toggle() {}}, setAttribute() {}, querySelector() {return this;}};
  const context = {
    BlockHarborI18n: i18n,
    document: {hidden: false, querySelectorAll: () => [], querySelector: selector => nodes.get(selector) || dummy,
      addEventListener() {}, body: {}},
    window: {addEventListener() {}, scrollTo() {}},
    location: {hash: "#test-token", pathname: "/"}, sessionStorage: {setItem() {}, getItem: () => "test-token"},
    history: {replaceState() {}}, setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    fetch: () => new Promise(() => {}),
    recordNotice: (...args) => notices.push(args),
    recordRefresh: async () => {refreshes++; if (context.refreshWait) await context.refreshWait;},
    recordApi(url, options) {
      const pending = deferred();
      requests.push({url, data: JSON.parse(options.body), ...pending});
      return pending.promise;
    },
    recordModal(title, html, options) {
      if (form) form.isConnected = false;
      const selected = name => {
        const body = html.match(new RegExp('<select name="' + name + '"[^>]*>([\\s\\S]*?)</select>'))[1];
        const entries = [...body.matchAll(/<option value="([^"]+)"( selected)?>/g)];
        return {value: (entries.find(entry => entry[2]) || entries[0])[1]};
      };
      const first = selected("requiredRunId"), second = selected("candidateRunId"), output = outputNode();
      const submit = {disabled: false, attributes: {}, setAttribute(key, value) {this.attributes[key] = value;},
        removeAttribute(key) {delete this.attributes[key];}};
      form = {isConnected: true, listeners: {}, first, second, output, submit,
        addEventListener(type, listener) {this.listeners[type] = listener;},
        querySelector(selector) {return ({'[name="requiredRunId"]': first, '[name="candidateRunId"]': second,
          '[type="submit"]': submit, '[data-run-snapshot-result]': output})[selector];}};
      nodes.set("#runSnapshotCompareForm", form);
      dialog.open = true;
      modals.push({title, html, options, form});
    },
  };
  nodes.set("#dialog", dialog);
  vm.createContext(context);
  vm.runInContext(source, context);
  const run = code => vm.runInContext(code, context);
  const state = {buildProfile: "development", active: profiles[0], profiles: [
    {id: profiles[0], name: "Build A", version: "1.20.1", loader: "fabric"},
    {id: profiles[1], name: "Build B", version: "1.20.1", loader: "fabric"}],
    steam: {supported: true, installed: true}, job: {busy: false}, preparingProfiles: [],
    runSnapshots: {phase: "M1a", compatibility: "unconfirmed", shareable: false, runs: [row(0), row(1)]}};
  context.fixture = state;
  run("state = fixture; api = recordApi; modal = recordModal; notice = recordNotice; refresh = recordRefresh;");
  return {run, state, context, requests, notices, modals, dialog, get form() {return form;}, get refreshes() {return refreshes;},
    open() {run("showRunSnapshotCompare()"); return form;},
    submit() {return form.listeners.submit({preventDefault() {}});},
    change(first, second) {if (first !== undefined) form.first.value = first; if (second !== undefined) form.second.value = second; form.listeners.change();},
    replace() {form.isConnected = false; nodes.delete("#runSnapshotCompareForm"); dialog.open = true;},
  };
}

test("panel and dialog require both the Development product and the M1a state", () => {
  const h = harness();
  for (const profile of ["stable", undefined]) {
    h.state.buildProfile = profile;
    assert.equal(h.run("runSnapshotsPanel()"), "");
    h.open();
    assert.equal(h.modals.length, 0);
    assert.doesNotMatch(h.run("friendsView()"), /run-snapshots|runSnapshotsTitle/);
  }
  h.state.buildProfile = "development";
  h.state.runSnapshots.phase = "future";
  assert.equal(h.run("runSnapshotsPanel()"), "");
  h.state.runSnapshots.phase = "M1a";
  const html = h.run("friendsView()");
  assert.ok(html.indexOf('class="panel run-snapshots"') < html.indexOf('class="friends-panels"'));
  assert.match(html, /Проверка состава запуска/);
  assert.match(html, /Development/);
  assert.match(html, /Пригласить друга/);
});

test("cards show all capture states and exact runtime while excluding local identities and paths", () => {
  const h = harness();
  h.state.profiles[0].name = 'Name<img src=x onerror="bad">';
  h.state.runSnapshots.runs = [row(0, {runtime: {minecraft: '1.20.1<script>bad</script>', loader: "fabric", loaderVersion: '0.16.10<img>'},
    fileCount: 0, process: {pid: 987654, birth: "secret-birth"}, path: "C:/private/profile"}),
    row(1, {capture: "preparing", runtime: null, fileCount: null}),
    row(2, {capture: "unavailable", reason: "C:/private/reason", runtime: null, fileCount: null})];
  const html = h.run("runSnapshotsPanel()");
  assert.match(html, /Name&lt;img/);
  assert.match(html, /1\.20\.1&lt;script&gt;/);
  assert.match(html, /0\.16\.10&lt;img&gt;/);
  assert.match(html, /Зафиксировано перед запуском/);
  assert.match(html, /Подготовка…/);
  assert.match(html, /Снимок недоступен/);
  assert.match(html, /Выбранных файлов:<\/span> 0|Выбранных файлов: 0/);
  assert.match(html, /data-act="compareRunSnapshotsUI" disabled/);
  assert.doesNotMatch(html, /<img|<script|987654|secret-birth|C:\/private|a{32}|1{64}/);
  h.state.runSnapshots.runs = [];
  assert.match(h.run("runSnapshotsPanel()"), /Запусти Minecraft в Development/);
});

test("exact, different and unknown stay unconfirmed and render counts without filenames", () => {
  const h = harness();
  for (const [value, title] of [[result(), "Выбранные файлы совпадают"],
    [result({compositionMatch: "different", missing: [{path: "C:/private/secret.jar"}], extra: [{}], changed: [{}],
      runtimeDifferences: [{field: "loaderVersion", required: '<img src=x>', candidate: '0.17.0<script>'}]}), "Состав запусков отличается"],
    [result({compositionMatch: "unknown", reasons: ["candidate:loader-version-unknown"]}), "Сравнение неполное"]]) {
    h.context.reply = value;
    const html = h.run("runSnapshotComparisonMarkup(reply)");
    assert.ok(html.includes(title));
    assert.match(html, /не подтверждает совместимость/);
    assert.doesNotMatch(html, /C:\/private|secret\.jar|loader-version-unknown|<img|<script|готов.*подключ|data-act/);
    if (value.compositionMatch === "different") assert.match(html, /&lt;img src=x&gt;/);
  }
  for (const value of [result({shareable: true}), result({compatibility: "confirmed"}), result({missing: [{}]}),
    result({compositionMatch: "different", runtimeDifferences: [{field: "path", required: "secret", candidate: "other"}]})]) {
    h.context.reply = value;
    assert.throws(() => h.run("runSnapshotComparisonMarkup(reply)"), /Не удалось прочитать/);
  }
});

test("all new UI phrases are translated in every supported locale", () => {
  const h = harness();
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      h.context.reply = result({compositionMatch: "unknown", reasons: ["required:unsupported-policy"]});
      h.open();
      const html = h.run("runSnapshotsPanel() + runSnapshotComparisonMarkup(reply)") + h.modals.at(-1).html;
      if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    }
    const block = source.slice(source.indexOf("function hasRunSnapshots()"), source.indexOf("function friendsView()"));
    const phrases = [...block.matchAll(/bhAppText\("([^"\n]+)"\)/g)].map(match => match[1]);
    for (const {code} of i18n.languages.filter(row => row.code !== "ru")) {
      i18n.setLanguage(code);
      for (const phrase of phrases) assert.notEqual(i18n.text(phrase), phrase, code + ": " + phrase);
    }
  } finally {i18n.setLanguage("ru");}
});

test("refresh dispatch awaits a full refresh and stays inert in stable", async () => {
  const h = harness(), wait = deferred();
  h.context.refreshWait = wait.promise;
  let completed = false;
  const task = h.run('dispatch("refreshRunSnapshots")').then(() => {completed = true;});
  await flush();
  assert.equal(h.refreshes, 1);
  assert.equal(completed, false);
  wait.resolve();
  await task;
  assert.equal(completed, true);
  h.state.buildProfile = "stable";
  await h.run('dispatch("refreshRunSnapshots")');
  assert.equal(h.refreshes, 1);
});

test("compare dialog sends only two distinct current run IDs and binds the returned snapshots", async () => {
  const h = harness();
  await h.run('dispatch("compareRunSnapshotsUI")');
  assert.equal(h.form.first.value, ids[0]);
  assert.equal(h.form.second.value, ids[1]);
  const task = h.submit();
  assert.equal(h.requests.length, 1);
  assert.equal(h.requests[0].url, "/api/action");
  assert.deepEqual(h.requests[0].data, {action: "compareRunSnapshots", requiredRunId: ids[0], candidateRunId: ids[1]});
  assert.equal(h.form.submit.disabled, true);
  h.requests[0].resolve(result());
  await task;
  assert.equal(h.form.submit.disabled, false);
  assert.equal(h.form.output.hidden, false);
  assert.match(h.form.output.innerHTML, /Выбранные файлы совпадают/);
  h.change(ids[0], ids[0]);
  await h.submit();
  assert.equal(h.requests.length, 1);
  assert.equal(h.form.output.textContent, "Выбери два разных запуска.");
  h.change(ids[0], ids[1]);
  const mismatch = h.submit();
  h.requests[1].resolve(result({requiredSnapshotId: hashes[2]}));
  await mismatch;
  assert.match(h.form.output.textContent, /Не удалось прочитать/);
});

test("ended runs and backend errors appear as text in the current dialog", async () => {
  const h = harness();
  h.open();
  h.state.runSnapshots.runs = [row(0)];
  await h.submit();
  assert.equal(h.requests.length, 0);
  assert.match(h.form.output.textContent, /завершился/);
  h.state.runSnapshots.runs = [row(0), row(1)];
  const task = h.submit();
  h.requests[0].reject(new Error('Запуск завершился <script>bad</script>'));
  await task;
  assert.equal(h.form.output.textContent, 'Запуск завершился <script>bad</script>');
  assert.equal(h.form.output.innerHTML, "");
  assert.equal(h.form.submit.disabled, false);
});

test("changed selections, closed dialogs and replacement modals ignore stale asynchronous results", async () => {
  for (const change of ["selection", "closed", "replaced", "stable"]) {
    const h = harness();
    const form = h.open(), task = h.submit();
    if (change === "selection") h.change(ids[1], ids[0]);
    if (change === "closed") h.dialog.open = false;
    if (change === "replaced") h.replace();
    if (change === "stable") h.state.buildProfile = "stable";
    h.requests[0].resolve(result());
    await task;
    assert.equal(form.output.innerHTML, "", change);
    assert.equal(form.output.textContent, "", change);
    assert.equal(form.output.hidden, true, change);
    assert.equal(h.notices.length, 0, change);
  }
  const h = harness(), original = h.open(), task = h.submit();
  h.replace();
  h.requests[0].reject(new Error("stale failure"));
  await task;
  assert.equal(original.output.textContent, "");
  assert.equal(h.notices.length, 0);
});

test("a refreshed state ending or replacing a selected capture invalidates an in-flight result", async () => {
  for (const change of ["ended", "unavailable", "replaced"]) {
    const h = harness();
    h.open();
    const task = h.submit();
    if (change === "ended") h.state.runSnapshots.runs = [row(0)];
    if (change === "unavailable") h.state.runSnapshots.runs = [row(0), row(1, {capture: "unavailable"})];
    if (change === "replaced") h.state.runSnapshots.runs = [row(0), row(1, {snapshotId: hashes[2]})];
    h.requests[0].resolve(result());
    await task;
    assert.match(h.form.output.textContent, /завершился/, change);
    assert.equal(h.form.output.innerHTML, "", change);
    assert.equal(h.form.output.hidden, false, change);
    assert.equal(h.form.submit.disabled, false, change);
  }
});
