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
    fileCount: 3, byteCount: 120, compatibility: "unconfirmed", shareable: false,
    copy: {available: true, reason: null}, ...changes};
}
function result(changes = {}) {
  return {requiredSnapshotId: hashes[0], candidateSnapshotId: hashes[1], compositionMatch: "exact",
    compatibility: "unconfirmed", shareable: false, missing: [], extra: [], changed: [], runtimeDifferences: [], reasons: [], ...changes};
}
function currentComparison(changes = {}) {
  const components = {execution: 'exact', sharedConfigs: 'exact', scripts: 'exact', serverConfig: 'exact', worldResources: 'exact', ...changes};
  const states = Object.values(components);
  const compositionMatch = states.includes('different') ? 'different' : states.every(value => value === 'exact') ? 'exact'
    : states.every(value => value === 'unavailable') ? 'unavailable' : 'unknown';
  return {format: 'BlockHarborCurrentComparison/1', policy: 'minecraft-1.21.1-neoforge-21.1.267-current-content-v1',
    compositionMatch, components, reasons: Object.entries(components).filter(([, value]) => value !== 'exact')
      .map(([name, value]) => name + '-' + value).sort(), compatibility: 'unconfirmed', shareable: false};
}
function outputNode() {
  let text = "", html = "";
  return {hidden: true, get textContent() {return text;}, set textContent(value) {text = String(value); html = "";},
    get innerHTML() {return html;}, set innerHTML(value) {html = String(value); text = "";}};
}
function harness() {
  const requests = [], notices = [], modals = [], nodes = new Map(), navigations = [], remembered = [], observed = [];
  const documentListeners = new Map(), windowListeners = new Map();
  let form = null, refreshes = 0;
  const dialog = {open: false, close() {this.open = false;}, addEventListener() {}, removeEventListener() {}};
  const dummy = {addEventListener() {}, classList: {toggle() {}}, setAttribute() {}, replaceChildren() {},
    focus() {}, querySelector() {return this;}};
  const context = {
    BlockHarborI18n: i18n,
    document: {hidden: false, querySelectorAll: () => [], querySelector: selector => nodes.get(selector) || dummy,
      addEventListener(type, listener) {
        if (!documentListeners.has(type)) documentListeners.set(type, []);
        documentListeners.get(type).push(listener);
      }, body: {}},
    window: {addEventListener(type, listener) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(listener);
    }, scrollTo() {}, DownloadProgressUI: {
      remember(id, action) {remembered.push({id, action});}, relocate() {}, observe(job) {observed.push(job);}, isActive() {return false;},
    }},
    location: {hash: "#test-token", pathname: "/"}, sessionStorage: {setItem() {}, getItem: () => "test-token"},
    history: {replaceState() {}}, setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    CSS: {escape: value => String(value)},
    fetch: () => new Promise(() => {}),
    showStagedReview() {},
    recordNotice: (...args) => notices.push(args),
    recordNavigation: value => navigations.push(value),
    recordRefresh: async () => {
      refreshes++;
      if (context.refreshWait) await context.refreshWait;
      if (context.refreshFailure) throw context.refreshFailure;
      context.refreshEffect?.();
    },
    recordApi(url, options = {}) {
      const pending = deferred();
      requests.push({url, data: options.body ? JSON.parse(options.body) : null, ...pending});
      return pending.promise;
    },
    recordModal(title, html, options) {
      if (form) form.isConnected = false;
      const submit = {disabled: false, attributes: {}, setAttribute(key, value) {this.attributes[key] = value;},
        removeAttribute(key) {delete this.attributes[key];}};
      if (html.includes('id="runSharedInputsForm"')) {
        const output = outputNode(), count = outputNode();
        const reload = {disabled: false, listeners: {}, addEventListener(type, listener) {this.listeners[type] = listener;}};
        let markup = "", choices = [];
        const list = {get innerHTML() {return markup;}, set innerHTML(value) {
          markup = String(value);
          choices = [...markup.matchAll(/<input type="checkbox" data-shared-input-path value="([^"]*)"( checked)?>/g)].map(match => ({
            value: match[1].replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&"),
            checked: Boolean(match[2]), disabled: false,
          }));
        }};
        form = {isConnected: true, listeners: {}, output, count, reload, list, submit,
          addEventListener(type, listener) {this.listeners[type] = listener;},
          querySelectorAll(selector) {return selector === '[data-shared-input-path]' ? choices : [];},
          querySelector(selector) {return ({'[type="submit"]': submit, '[data-shared-input-list]': list,
            '[data-shared-input-status]': output, '[data-shared-input-count]': count, '[data-shared-input-reload]': reload})[selector];},
          get choices() {return choices;},
        };
        nodes.set("#runSharedInputsForm", form);
        dialog.open = true;
        modals.push({title, html, options, form});
        return;
      }
      if (html.includes('id="runSnapshotCandidatesForm"')) {
        const output = outputNode(), status = outputNode();
        form = {isConnected: true, listeners: {}, output, status, submit,
          addEventListener(type, listener) {this.listeners[type] = listener;},
          querySelector(selector) {return ({'[type="submit"]': submit,
            '[data-run-candidates-status]': status, '[data-run-candidates-results]': output})[selector];}};
        nodes.set("#runSnapshotCandidatesForm", form);
        dialog.open = true;
        modals.push({title, html, options, form});
        return;
      }
      if (html.includes('id="runSnapshotCopyForm"') || html.includes('id="runSnapshotSearchCopyForm"') || html.includes('id="runGuestCopyForm"')) {
        const searchCopy = html.includes('id="runSnapshotSearchCopyForm"');
        const guestCopy = html.includes('id="runGuestCopyForm"');
        const input = {value: html.match(/name="copyName"[^>]*value="([^"]*)"/)[1], disabled: false};
        const catalog = html.includes('name="allowCatalog"') ? {checked: false, disabled: false} : null;
        const output = outputNode();
        form = {isConnected: true, listeners: {}, input, output, submit, catalog,
          addEventListener(type, listener) {this.listeners[type] = listener;},
          querySelector(selector) {return ({'[name="copyName"]': input, '[name="allowCatalog"]': catalog, '[type="submit"]': submit,
            '[data-run-snapshot-copy-status]': output, '[data-run-search-copy-status]': output, '[data-run-guest-status]': output})[selector];}};
        nodes.set(guestCopy ? "#runGuestCopyForm" : searchCopy ? "#runSnapshotSearchCopyForm" : "#runSnapshotCopyForm", form);
        dialog.open = true;
        modals.push({title, html, options, form});
        return;
      }
      const selected = name => {
        const body = html.match(new RegExp('<select name="' + name + '"[^>]*>([\\s\\S]*?)</select>'))[1];
        const entries = [...body.matchAll(/<option value="([^"]+)"( selected)?>/g)];
        return {value: (entries.find(entry => entry[2]) || entries[0])[1]};
      };
      const first = selected("requiredRunId"), second = selected("candidateRunId"), output = outputNode();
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
  run("state = fixture; api = recordApi; modal = recordModal; notice = recordNotice; refresh = recordRefresh; globalThis.productionTick = tick;");
  return {run, state, context, requests, notices, modals, dialog, navigations, remembered, observed,
    async emit(type, event) {for (const listener of documentListeners.get(type) || []) await listener(event);},
    async emitWindow(type, event) {for (const listener of windowListeners.get(type) || []) await listener(event);},
    get form() {return form;}, get refreshes() {return refreshes;},
    open() {run("showRunSnapshotCompare()"); return form;},
    submit() {return form.listeners.submit({preventDefault() {}});},
    change(first, second) {if (first !== undefined) form.first.value = first; if (second !== undefined) form.second.value = second; form.listeners.change();},
    replace() {form.isConnected = false; nodes.delete("#runSnapshotCompareForm"); nodes.delete("#runSnapshotCopyForm"); nodes.delete("#runSnapshotSearchCopyForm"); nodes.delete("#runSnapshotCandidatesForm"); dialog.open = true;},
  };
}

function copyHarness() {
  const h = harness();
  h.state.runSnapshots.preparation = "local-copy-v1";
  h.run('view = "friends"; tick = async () => {}; navigate = recordNavigation;');
  h.openCopy = (id = ids[0], hash = hashes[0]) => {
    h.context.copyId = id; h.context.copyHash = hash;
    h.run("showRunSnapshotCopy(copyId, copyHash)");
    return h.form;
  };
  h.completeCopy = (changes = {}) => {
    h.context.completedCopy = {id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-copy",
      sourceSnapshotId: hashes[0], createdProfile: profiles[1], ...changes};
    h.run("state.job = completedCopy; finishRunSnapshotCopy(completedCopy)");
  };
  return h;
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

test("execution status distinguishes confirmed classpaths without claiming a frozen game", () => {
  const h = harness();
  const execution = {status: "isolated", scope: "classpath", revisionId: "f".repeat(64), fileCount: 4, byteCount: 8192};
  h.state.runSnapshots.runs = [row(0, {execution}), row(1, {execution, capture: "unavailable"}),
    row(2, {execution, capture: "preparing"})];
  const html = h.run("runSnapshotsPanel()");
  assert.equal((html.match(/data-run-execution="isolated"/g) || []).length, 2);
  assert.match(html, /Отдельные библиотеки запуска/);
  assert.match(html, /Настройки и мир игры пока не закреплены/);
  assert.doesNotMatch(html, /f{64}|classpath|8192|Изоляция библиотек не подтверждена/);
  h.state.runSnapshots.runs = [row(0)];
  const legacy = h.run("runSnapshotsPanel()");
  assert.match(legacy, /data-run-execution="unconfirmed"/);
  assert.match(legacy, /Изоляция библиотек не подтверждена/);
});

test("a confirmed runtime scope shows private Java without widening the mod capture", () => {
  const h = harness();
  const execution = {status: "isolated", scope: "classpath-java", revisionId: "e".repeat(64), fileCount: 406, byteCount: 100497036};
  h.state.runSnapshots.runs = [row(0, {execution})];
  const html = h.run("runSnapshotsPanel()");
  assert.match(html, /data-run-execution="isolated"/);
  assert.match(html, /Отдельные Java и библиотеки/);
  assert.match(html, /Настройки и мир игры пока не закреплены/);
  assert.doesNotMatch(html, /classpath-java|e{64}|100497036/);
  h.state.runSnapshots.runs[0].execution = {...execution, scope: "java-only"};
  assert.doesNotMatch(h.run("runSnapshotsPanel()"), /Отдельные Java и библиотеки/);
});

test("the confirmed mod route changes only its own run receipt", () => {
  const h = harness();
  const execution = {status: "isolated", scope: "classpath-java-mods", revisionId: "d".repeat(64), fileCount: 410, byteCount: 123456789};
  h.state.runSnapshots.runs = [row(0, {execution}), row(1, {execution: {...execution, scope: "classpath-java"}})];
  const html = h.run("runSnapshotsPanel()");
  assert.equal((html.match(/Отдельные Java, библиотеки и моды/g) || []).length, 1);
  assert.equal((html.match(/Отдельные Java и библиотеки/g) || []).length, 1);
  assert.match(html, /Настройки и мир игры пока не закреплены/);
  assert.doesNotMatch(html, /classpath-java-mods|d{64}|123456789|Совместимость подтверждена/);
});

test("a confirmed initial common config adds one subline while preserving the limited base scope", () => {
  const h = harness();
  const execution = {status: "isolated", scope: "classpath-java-mods", revisionId: "c".repeat(64),
    fileCount: 412, byteCount: 123457890};
  h.state.runSnapshots.runs = [row(0, {execution: {...execution, initialConfig: "neoforge-common-v1"}}),
    row(1, {execution})];
  const html = h.run("runSnapshotsPanel()");
  assert.equal((html.match(/data-run-execution="isolated"/g) || []).length, 2);
  assert.equal((html.match(/Отдельные Java, библиотеки и моды/g) || []).length, 2);
  assert.equal((html.match(/data-run-initial-config="neoforge-common-v1"/g) || []).length, 1);
  assert.equal((html.match(/Начальные общие настройки NeoForge сохранены/g) || []).length, 1);
  assert.match(html, /Настройки и мир игры пока не закреплены/);
  assert.doesNotMatch(html, /neoforge-common\.toml|classpath-java-mods|c{64}|123457890|Совместимость подтверждена/);
  h.state.runSnapshots.runs = [row(0, {execution: {...execution, initialConfig: "neoforge-common-v1"}, capture: "preparing"})];
  assert.doesNotMatch(h.run("runSnapshotsPanel()"), /data-run-initial-config|Начальные общие настройки|data-run-execution/);
});

test("untrusted initial config metadata cannot widen a legacy receipt or expose config data", () => {
  const h = harness();
  const execution = {status: "isolated", scope: "classpath-java-mods", revisionId: "c".repeat(64),
    fileCount: 412, byteCount: 123457890, initialConfig: "neoforge-common-v1"};
  const invalid = [
    ...[null, true, "", "all-settings", "../config/private-token", {path: "secret"}]
      .map(initialConfig => ({...execution, initialConfig})),
    ...["classpath", "classpath-java", "all-inputs"].map(scope => ({...execution, scope})),
    {...execution, source: "C:/private/neoforge-common.toml"},
    {...execution, status: "prepared"}, {...execution, revisionId: "invalid"}
  ];
  for (const value of invalid) {
    h.state.runSnapshots.runs = [row(0, {execution: value})];
    const html = h.run("runSnapshotsPanel()");
    assert.match(html, /data-run-execution="unconfirmed"/);
    assert.doesNotMatch(html, /data-run-initial-config|Начальные общие настройки|data-run-execution="isolated"|private-token|neoforge-common\.toml|all-settings/);
  }
});

test("malformed execution metadata cannot claim isolated libraries or leak its values", () => {
  const h = harness();
  const execution = {status: "isolated", scope: "classpath", revisionId: "f".repeat(64), fileCount: 4, byteCount: 8192};
  const invalid = [undefined, null, [], "isolated", {}, {status: "isolated"},
    {...execution, path: 'C:/private/<script>bad</script>'}, {...execution, status: "complete"},
    {...execution, scope: "whole-game"}, {...execution, revisionId: "F".repeat(64)},
    {...execution, revisionId: "../private"}, ...[true, 0, -1, 4097, "4"].map(fileCount => ({...execution, fileCount})),
    ...[true, -1, 8 * 1024 ** 3 + 1, "8192"].map(byteCount => ({...execution, byteCount}))];
  for (const value of invalid) {
    h.state.runSnapshots.runs = [row(0, {execution: value})];
    const html = h.run("runSnapshotsPanel()");
    assert.match(html, /data-run-execution="unconfirmed"/);
    assert.doesNotMatch(html, /data-run-execution="isolated"|C:\/private|<script>|f{64}|whole-game/);
  }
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
  const recovery = recoveryHarness([pendingCopy(0, {message: ""}),
    pendingCopy(1, {message: "", state: "cancelling", canResume: false}),
    pendingCopy(2, {message: "", state: "blocked", canResume: false})]);
  const preparation = preparationHarness(preparationItem({message: ""}));
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      h.context.reply = result({compositionMatch: "unknown", reasons: ["required:unsupported-policy"]});
      h.open();
      const html = h.run("runSnapshotsPanel() + runSnapshotComparisonMarkup(reply)") + h.modals.at(-1).html +
        recovery.run("runSnapshotRecoveryMarkup()") + preparation.run("runSnapshotPreparationMarkup()");
      if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    }
    const block = source.slice(source.indexOf("function hasRunSnapshots()"), source.indexOf("function friendsView()"));
    const phrases = [...block.matchAll(/bhAppText\("([^"\n]+)"\)/g)].map(match => match[1]);
    phrases.push("Сохранены разные варианты общих настроек NeoForge. Резервные копии находятся в папке сборки: .blockharbor-config-backups.",
      "Настройки завершённого запуска проверены.",
      "Не удалось безопасно сохранить настройки завершённого запуска. Его файлы сохранены.",
      "Сборка создана и выбрана. Запусти её кнопкой «Играть».", "Сборка создана. Текущий выбор сборки сохранён.",
      "В поиске есть совпадающие сборки. Выбери подходящую или повтори поиск.",
      "Сохранённые файлы для копии недоступны. Повтори поиск.");
    for (const {code} of i18n.languages.filter(row => row.code !== "ru")) {
      i18n.setLanguage(code);
      for (const phrase of phrases) assert.notEqual(i18n.text(phrase), phrase, code + ": " + phrase);
    }
  } finally {i18n.setLanguage("ru");}
});

test('current comparison is a separate strict result and cannot promote selected inputs or sharing', () => {
  const h = harness();
  const cases = [currentComparison(), currentComparison({sharedConfigs: 'different'}),
    currentComparison({worldResources: 'unknown'}), currentComparison({execution: 'unavailable'}),
    currentComparison({execution: 'unavailable', sharedConfigs: 'unavailable', scripts: 'unavailable', serverConfig: 'unavailable', worldResources: 'unavailable'}),
    currentComparison({scripts: 'different', worldResources: 'unknown', serverConfig: 'unavailable'})];
  for (const value of cases) {
    h.context.reply = result({currentComposition: value});
    const html = h.run('runSnapshotComparisonMarkup(reply)');
    assert.match(html, /data-composition="exact"/);
    assert.match(html, new RegExp('data-current-composition="' + value.compositionMatch + '"'));
    assert.match(html, /Разовая проверка открытых миров/);
    assert.match(html, /Совместимость игры и перенос файлов не подтверждены/);
    assert.doesNotMatch(html, /data-act|current-content-v1|worldResources|generation|digest/);
  }
  h.context.reply = result({compositionMatch: 'different', changed: [{}], currentComposition: currentComparison()});
  const independent = h.run('runSnapshotComparisonMarkup(reply)');
  assert.match(independent, /data-composition="different"/);
  assert.match(independent, /data-current-composition="exact"/);
});

test('missing or malformed current evidence is unavailable while selected inputs remain readable', () => {
  const h = harness(), good = currentComparison(), unknown = currentComparison({scripts: 'unknown'});
  const noScripts = {...good.components}; delete noScripts.scripts;
  const invalid = [undefined, null, [], {}, true, 'exact', {...good, format: 'BlockHarborCurrentComparison/2'},
    {...good, policy: 'future'}, {...good, shareable: true}, {...good, shareable: 0}, {...good, compatibility: 'confirmed'},
    {...good, runId: ids[0]}, {...good, complete: true}, {...good, path: '<script>private</script>'},
    {...good, reasons: ['<script>private</script>']}, {...good, reasons: ['scripts-unknown']},
    {...unknown, compositionMatch: 'exact'}, {...unknown, reasons: []}, {...unknown, reasons: ['scripts-unknown', 'scripts-unknown']},
    {...good, components: noScripts}, {...good, components: {...good.components, worlds: 'exact'}},
    ...[true, null, 'observed', 'partial', 'not-required', '<script>private</script>'].map(worldResources => ({...good, components: {...good.components, worldResources}}))];
  const reversed = currentComparison({scripts: 'unknown', execution: 'unavailable'});
  invalid.push({...reversed, reasons: [...reversed.reasons].reverse()});
  for (const value of invalid) {
    h.context.currentReply = value;
    assert.equal(h.run('decodeRunCurrentComparison(currentReply)'), null);
    h.context.reply = result({currentComposition: value});
    const html = h.run('runSnapshotComparisonMarkup(reply)');
    assert.match(html, /Выбранные файлы совпадают/);
    assert.match(html, /data-current-composition="unavailable"/);
    assert.doesNotMatch(html, /data-current-composition="exact"|private|<script>|a{32}/);
  }
  h.context.currentReply = good;
  const decoded = h.run('decodeRunCurrentComparison(currentReply)');
  assert.notEqual(decoded, good);
  assert.notEqual(decoded.components, good.components);
  assert.notEqual(decoded.reasons, good.reasons);
});

test('browser smoke targets selected-input results when both comparison sections render', () => {
  const smoke = fs.readFileSync(path.join(__dirname, '..', 'tools', 'smoke_run_snapshots_ui.py'), 'utf8');
  const calls = [...smoke.matchAll(/(?:page\.locator|document\.querySelector)\('([^']+)'\)(?:\.(?:scroll_into_view_if_needed|inner_text)\(\)|\?\.dataset\.composition)/g)]
    .map(match => match[1]).filter(selector => selector.includes('.run-snapshot-result'));
  assert.equal(calls.length, 3, 'all result wait, scroll and text-read targets are covered');
  const h = harness();
  for (const compositionMatch of ['exact', 'different', 'unknown']) {
    for (const currentComposition of [undefined, currentComparison(), currentComparison({scripts: 'different'})]) {
      h.context.reply = result({compositionMatch, currentComposition});
      const html = h.run('runSnapshotComparisonMarkup(reply)');
      const sections = [...html.matchAll(/<(?:div|section)\b([^>]*)>/g)].map(match =>
        Object.fromEntries([...match[1].matchAll(/([\w-]+)="([^"]*)"/g)].map(attribute => [attribute[1], attribute[2]])))
        .filter(attributes => (attributes.class || '').split(/\s+/).includes('run-snapshot-result'));
      assert.equal(sections.length, 2, 'production renders selected inputs and current observation separately');
      for (const selector of calls) {
        const parts = selector.match(/^\.([\w-]+)((?:\[[\w-]+\])*)$/);
        assert.ok(parts, 'finite result selector: ' + selector);
        const attributes = [...parts[2].matchAll(/\[([\w-]+)\]/g)].map(match => match[1]);
        const matches = sections.filter(section => section.class.split(/\s+/).includes(parts[1]) &&
          attributes.every(attribute => Object.hasOwn(section, attribute)));
        assert.equal(matches.length, 1, 'single-target browser operation must be unambiguous: ' + selector);
        assert.equal(matches[0]['data-composition'], compositionMatch);
        assert.equal(Object.hasOwn(matches[0], 'data-current-composition'), false);
      }
    }
  }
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

test("copy controls require the explicit capability and render safe unavailable reasons", () => {
  const h = copyHarness();
  for (const change of ["stable", "missing", "future"]) {
    h.state.buildProfile = change === "stable" ? "stable" : "development";
    h.state.runSnapshots.preparation = change === "future" ? "future" : change === "missing" ? undefined : "local-copy-v1";
    assert.doesNotMatch(h.run("runSnapshotsPanel()"), /data-run-snapshot-copy/);
    h.openCopy();
    assert.equal(h.modals.length, 0);
  }
  h.state.runSnapshots.preparation = "local-copy-v1";
  h.state.runSnapshots.runs = [row(0, {copy: {available: false, reason: "unsupported-runtime"}}),
    row(1, {copy: {available: false, reason: "incomplete-inputs"}}),
    row(2, {copy: {available: false, reason: '<img src=x onerror="bad">'}})];
  const html = h.run("runSnapshotsPanel()");
  assert.equal((html.match(/data-run-snapshot-copy=/g) || []).length, 3);
  assert.equal((html.match(/aria-describedby="runSnapshotCopyReason-[a-f0-9]+" disabled/g) || []).length, 3);
  assert.match(html, /Для этой версии игры создание копии пока недоступно/);
  assert.match(html, /Состав снимка неполный/);
  assert.doesNotMatch(html, /<img|onerror|unsupported-runtime|incomplete-inputs/);
  h.openCopy();
  assert.equal(h.modals.length, 0);
});

test("copy modal escapes its source and explains its scope in all supported languages", () => {
  const h = copyHarness();
  h.state.profiles[0].name = '<img src=x onerror="bad">';
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      h.openCopy();
      const html = h.modals.at(-1).html;
      assert.match(html, /&lt;img src=x onerror=&quot;bad&quot;&gt;/);
      assert.doesNotMatch(html, /<img|<script/);
      assert.match(html, /maxlength="48" required/);
      if (code === "ru") assert.match(html, /Миры не переносятся.*совместимость игры не подтверждена/);
      else assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    }
  } finally {i18n.setLanguage("ru");}
});

test("copy acceptance sends only the selected capture and name, closes its own form and prevents duplicate requests", async () => {
  const h = copyHarness(), form = h.openCopy();
  form.input.value = "  My independent build  ";
  const task = h.submit();
  await h.submit();
  h.openCopy(ids[1], hashes[1]);
  assert.equal(h.modals.length, 1);
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.requests[0].data, {action: "createRunSnapshotCopy", runId: ids[0], snapshotId: hashes[0], name: "My independent build"});
  assert.equal(form.input.disabled, true);
  assert.equal(form.submit.disabled, true);
  h.requests[0].resolve({job: "abc1234567"});
  await task;
  assert.equal(h.dialog.open, false);
  assert.deepEqual(h.remembered, [{id: "abc1234567", action: "createRunSnapshotCopy"}]);
  h.openCopy(ids[1], hashes[1]);
  assert.equal(h.modals.length, 1, "Acceptance must stay busy before the first job poll arrives");
  h.completeCopy();
  assert.deepEqual(h.navigations, ["builds"]);
  h.completeCopy();
  assert.deepEqual(h.navigations, ["builds"], "Completion is handled once");
  assert.equal(h.requests.some(request => request.data?.action === "play"), false);
});

test("copy names and stale or unsupported captures are rejected before a mutation request", async () => {
  for (const name of ["", "   ", "x".repeat(49), "bad\u0000name", "bad\nname"]) {
    const h = copyHarness(), form = h.openCopy();
    form.input.value = name;
    await h.submit();
    assert.equal(h.requests.length, 0);
    assert.match(form.output.textContent, /от 1 до 48/);
    assert.equal(form.submit.disabled, false);
  }
  for (const change of ["ended", "hash", "unavailable", "pin", "loader", "busy"]) {
    const h = copyHarness(), form = h.openCopy();
    if (change === "ended") h.state.runSnapshots.runs = [];
    if (change === "hash") h.state.runSnapshots.runs[0].snapshotId = hashes[2];
    if (change === "unavailable") h.state.runSnapshots.runs[0].copy.available = false;
    if (change === "pin") h.state.runSnapshots.runs[0].runtime.loaderVersion = null;
    if (change === "loader") h.state.runSnapshots.runs[0].runtime.loader = "cleanroom";
    if (change === "busy") h.state.job.busy = true;
    await h.submit();
    assert.equal(h.requests.length, 0, change);
    assert.match(form.output.textContent, change === "busy" ? /Дождись/ : /изменился/, change);
  }
});

test("copy rejection and malformed acceptance remain text errors and permit an explicit retry", async () => {
  const h = copyHarness(), form = h.openCopy();
  let task = h.submit();
  h.requests[0].reject(Error('<script>failed</script>'));
  await task;
  assert.equal(form.output.textContent, '<script>failed</script>');
  assert.equal(form.output.innerHTML, "");
  assert.equal(form.submit.disabled, false);
  assert.equal(form.input.disabled, false);
  assert.equal(h.dialog.open, true);
  task = h.submit();
  h.requests[1].resolve({job: "not-a-job"});
  await task;
  assert.match(form.output.textContent, /Не удалось начать/);
  assert.equal(h.dialog.open, true);
  assert.equal(h.run("lastJob"), "");
  assert.equal(h.remembered.length, 0);
});

test("late copy acceptance cannot close a replacement modal or hijack changed navigation", async () => {
  for (const change of ["closed", "replaced", "navigation", "stable", "hash", "ended", "name"]) {
    const h = copyHarness(), form = h.openCopy(), task = h.submit();
    if (change === "closed") h.dialog.open = false;
    if (change === "replaced") h.replace();
    if (change === "navigation") h.run("navigationRequest++;");
    if (change === "stable") h.state.buildProfile = "stable";
    if (change === "hash") h.state.runSnapshots.runs[0].snapshotId = hashes[2];
    if (change === "ended") h.state.runSnapshots.runs = [];
    if (change === "name") form.input.value = "A changed choice";
    const wasOpen = h.dialog.open;
    h.requests[0].resolve({job: "abc1234567"});
    await task;
    if (change !== "navigation") assert.equal(h.dialog.open, wasOpen, change);
    h.completeCopy();
    assert.deepEqual(h.navigations, [], change);
    assert.equal(form.output.textContent, "", change);
  }
  const h = copyHarness(), original = h.openCopy(), task = h.submit();
  h.replace();
  h.requests[0].reject(Error("obsolete failure"));
  await task;
  assert.equal(original.output.textContent, "");
  assert.equal(h.notices.length, 0);
});

test("completed copy keeps later dialogs and navigation, and rejects failure or mismatched result identity", async () => {
  for (const change of ["dialog", "navigation", "failed", "cancelled", "snapshot", "profile", "kind"]) {
    const h = copyHarness();
    h.openCopy();
    const task = h.submit();
    h.requests[0].resolve({job: "abc1234567"});
    await task;
    if (change === "dialog") h.dialog.open = true;
    if (change === "navigation") h.run("navigationRequest++;");
    h.completeCopy(change === "failed" ? {ok: false} : change === "cancelled" ? {cancelled: true} :
      change === "snapshot" ? {sourceSnapshotId: hashes[2]} : change === "profile" ? {createdProfile: "f".repeat(32)} :
        change === "kind" ? {kind: "other-job"} : {});
    assert.deepEqual(h.navigations, [], change);
  }
});

test("the ordinary job poll refreshes a completed copy before opening the build list", async () => {
  const h = copyHarness();
  h.run("tick = productionTick;");
  h.openCopy();
  const task = h.submit();
  h.requests[0].resolve({job: "abc1234567"});
  await flush();
  assert.equal(h.requests[1].url, "/api/job");
  h.requests[1].resolve({id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-copy",
    sourceSnapshotId: hashes[0], createdProfile: profiles[1], message: "Created"});
  await task;
  assert.equal(h.refreshes, 1);
  assert.deepEqual(h.navigations, ["builds"]);
});

test("a failed completion refresh retries on the next job poll without wedging copy controls", async () => {
  const h = copyHarness(), createdProfile = "f".repeat(32);
  const completed = {id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-copy",
    sourceSnapshotId: hashes[0], createdProfile, message: "Created"};
  h.run("tick = productionTick;");
  h.context.refreshFailure = Error("Temporary state failure");
  h.openCopy();
  const task = h.submit();
  h.requests[0].resolve({job: completed.id});
  await flush();
  h.requests[1].resolve(completed);
  await task;
  assert.equal(h.refreshes, 1);
  assert.deepEqual(h.navigations, []);
  assert.equal(h.state.profiles.some(profile => profile.id === createdProfile), false);
  h.openCopy();
  assert.equal(h.modals.length, 1, "The accepted job remains owned until its result is refreshed");
  h.context.refreshFailure = null;
  h.context.refreshEffect = () => h.state.profiles.push({...h.state.profiles[0], id: createdProfile});
  const retry = h.run("tick()");
  assert.equal(h.requests[2].url, "/api/job");
  h.requests[2].resolve(completed);
  await retry;
  assert.equal(h.refreshes, 2);
  assert.deepEqual(h.navigations, ["builds"]);
  assert.equal(h.notices.filter(([text]) => text === "Created").length, 1);
  h.openCopy();
  assert.equal(h.modals.length, 2, "A successful retry releases copy controls");
});

function pendingCopy(index = 0, changes = {}) {
  return {id: String(index + 4).repeat(32), name: "Unfinished copy " + (index + 1), snapshotId: hashes[0],
    state: "interrupted", fileCount: 3, byteCount: 120, canResume: true, canCancel: true,
    message: "Сохранённые файлы доступны для продолжения.", ...changes};
}
function recoveryHarness(items = [pendingCopy()]) {
  const h = copyHarness();
  h.state.runSnapshotCopies = {format: "BlockHarborPendingCopies/1", busy: false, items};
  h.recover = (id = items[0]?.id, discard = false) => {
    h.context.recoveryId = id;
    h.context.discardCopy = discard;
    return h.run("recoverRunSnapshotCopy(recoveryId, discardCopy)");
  };
  return h;
}

test("pending copies survive an empty run list without automatically resuming or navigating", () => {
  const h = recoveryHarness([pendingCopy(0, {name: '<img src=x onerror="bad()">', message: "<script>bad()</script>"}),
    pendingCopy(1, {state: "cancelling", canResume: false}),
    pendingCopy(2, {state: "blocked", canResume: false, canCancel: false})]);
  h.state.runSnapshots.runs = [];
  const html = h.run("runSnapshotsPanel()");
  assert.match(html, /Незавершённое создание сборок/);
  assert.match(html, /Завершить отмену/);
  assert.match(html, /Нужна проверка данных/);
  assert.doesNotMatch(html, /<img|<script|[123]{64}/);
  assert.match(html, /&lt;img/);
  assert.match(html, /&lt;script/);
  assert.equal((html.match(/data-run-copy-resume="[a-f0-9]+" disabled/g) || []).length, 2);
  assert.equal((html.match(/data-run-copy-discard="[a-f0-9]+" disabled/g) || []).length, 1);
  h.run("updateRunSnapshotRecoveryState(state.job)");
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.navigations, []);
  assert.equal(h.dialog.open, false);
  h.state.buildProfile = "stable";
  assert.equal(h.run("runSnapshotRecoveryMarkup()"), "");
});

test("pending copy state rejects malformed identity, permissions and size without hiding a partial list", () => {
  const h = recoveryHarness();
  const good = () => ({format: "BlockHarborPendingCopies/1", busy: false, items: [pendingCopy()]});
  const invalid = [
    {...good(), format: "Future/2"}, {...good(), busy: "false"}, {...good(), items: Array(33).fill(pendingCopy())},
    {...good(), items: [pendingCopy(), pendingCopy()]}, {...good(), message: "x".repeat(301)},
    ...[{id: "../copy"}, {snapshotId: "bad"}, {name: "x".repeat(49)}, {message: "bad\nmessage"},
      {fileCount: 4001}, {byteCount: 8 * 1024 ** 3 + 1}, {canResume: "true"}, {state: "cancelling", canResume: true},
      {privatePath: "do-not-display"}].map(changes => ({...good(), items: [pendingCopy(0, changes)]})),
  ];
  for (const value of invalid) {
    h.state.runSnapshotCopies = value;
    const html = h.run("runSnapshotRecoveryMarkup()");
    assert.match(html, /Не удалось прочитать список незавершённых копий/);
    assert.doesNotMatch(html, /data-run-copy-resume|data-run-copy-discard|do-not-display/);
  }
  h.state.runSnapshotCopies = {...good(), busy: true};
  const busy = h.run("runSnapshotRecoveryMarkup()");
  assert.equal((busy.match(/ disabled/g) || []).length, 2);
  assert.match(busy, /Дождись завершения текущей операции/);
  assert.doesNotMatch(busy, /Создание прервано|Сохранённые файлы доступны для продолжения/);
  h.state.runSnapshotCopies = {format: "BlockHarborPendingCopies/1", busy: false, items: [], message: "<script>bad</script>"};
  assert.doesNotMatch(h.run("runSnapshotRecoveryMarkup()"), /<script/);
});

test("resume sends only the persisted copy ID after the original game is gone", async () => {
  const h = recoveryHarness();
  h.state.runSnapshots.runs = [];
  const task = h.recover();
  h.recover();
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.requests[0].data, {action: "resumeRunSnapshotCopy", copyId: pendingCopy().id});
  h.requests[0].resolve({job: "abc1234567"});
  await task;
  assert.equal(h.run("pendingRunSnapshotCopy.follow"), false);
  h.completeCopy();
  assert.deepEqual(h.navigations, []);
  assert.equal(h.modals.length, 0);
});

test("recovery respects busy and capabilities, and uses a distinct discard action", async () => {
  const h = recoveryHarness([pendingCopy(0, {state: "cancelling", canResume: false})]);
  await h.recover();
  h.state.runSnapshotCopies.busy = true;
  await h.recover(pendingCopy().id, true);
  h.state.runSnapshotCopies.busy = false;
  await h.recover("missing", true);
  assert.equal(h.requests.length, 0);
  const task = h.recover(pendingCopy().id, true);
  assert.deepEqual(h.requests[0].data, {action: "discardRunSnapshotCopy", copyId: pendingCopy().id});
  h.requests[0].resolve({job: "abc1234567"});
  await task;
  assert.equal(h.run("pendingRunSnapshotCopy.follow"), false);
  assert.deepEqual(h.remembered, [{id: "abc1234567", action: "discardRunSnapshotCopy"}]);
});

test("late recovery acceptance preserves a newer dialog and navigation", async () => {
  for (const discard of [false, true]) {
    const h = recoveryHarness();
    const task = h.recover(pendingCopy().id, discard);
    h.dialog.open = true;
    h.run('view = "settings"; navigationRequest++;');
    h.requests[0].resolve({job: "abc1234567"});
    await task;
    assert.equal(h.dialog.open, true);
    h.completeCopy();
    assert.equal(h.dialog.open, true);
    assert.deepEqual(h.navigations, []);
  }
});

test("recovery rejection stays a text notice and permits an explicit retry", async () => {
  const h = recoveryHarness();
  const first = h.recover();
  h.requests[0].reject(Error("<script>recovery unavailable</script>"));
  await first;
  assert.equal(h.run("runSnapshotCopySubmission"), false);
  assert.equal(h.run("pendingRunSnapshotCopy"), null);
  assert.match(h.notices.at(-1)[0], /recovery unavailable/);
  const next = h.recover();
  h.requests[1].resolve({job: "bad"});
  await next;
  assert.equal(h.run("runSnapshotCopySubmission"), false);
  assert.equal(h.run("pendingRunSnapshotCopy"), null);
});

test("an immediately completed recovery refreshes profiles, retries state failure and never navigates", async () => {
  const h = recoveryHarness(), createdProfile = "f".repeat(32);
  const completed = {id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-copy", copyId: pendingCopy().id,
    sourceSnapshotId: hashes[0], createdProfile, message: "Recovered",
    runSnapshotCopies: {format: "BlockHarborPendingCopies/1", busy: false, items: []}};
  h.run("tick = productionTick;");
  h.context.refreshFailure = Error("Temporary state failure");
  const task = h.recover();
  h.requests[0].resolve({job: completed.id});
  await flush();
  h.requests[1].resolve(completed);
  await task;
  assert.equal(h.refreshes, 1);
  assert.equal(h.run("pendingRunSnapshotCopy.id"), completed.id);
  h.context.refreshFailure = null;
  h.context.refreshEffect = () => h.state.profiles.push({...h.state.profiles[0], id: createdProfile});
  const retry = h.run("tick()");
  h.requests[2].resolve(completed);
  await retry;
  assert.equal(h.refreshes, 2);
  assert.equal(h.run("pendingRunSnapshotCopy"), null);
  assert.deepEqual(h.navigations, []);
  assert.equal(h.run("runSnapshotPendingCopies().items.length"), 0, JSON.stringify(h.notices));
  assert.equal(h.notices.filter(([text]) => text === "Recovered").length, 1);
});

function preparationItem(changes = {}) {
  return {profileId: profiles[0], name: "Saved copy", snapshotId: hashes[0],
    runtime: {minecraft: "1.21.1", loader: "neoforge", loaderVersion: "21.1.267"},
    canPrepare: true, message: "Prepare the game without starting it.", ...changes};
}
function preparationHarness(item = preparationItem()) {
  const h = copyHarness();
  h.state.runSnapshots.runs = [];
  h.state.runSnapshotPreparation = {format: "BlockHarborSnapshotPreparation/1", item};
  h.preparationHost = outputNode();
  const query = h.context.document.querySelector;
  h.context.document.querySelector = selector => selector === '[data-run-snapshot-preparation-root]' ? h.preparationHost : query(selector);
  h.prepare = (profileId = profiles[0], snapshotId = hashes[0]) => {
    h.context.preparationProfileId = profileId;
    h.context.preparationSnapshotId = snapshotId;
    return h.run("prepareRunSnapshotCopy(preparationProfileId, preparationSnapshotId)");
  };
  return h;
}

test("Minecraft preparation belongs to the selected saved copy and needs no live game", () => {
  const h = preparationHarness(preparationItem({name: '<img src=x onerror="bad()">', message: "<script>bad</script>"}));
  const html = h.run("runSnapshotsPanel()");
  assert.match(html, /Подготовка выбранной копии/);
  assert.match(html, /Подготовить Minecraft/);
  assert.match(html, /Minecraft 1.21.1 · NeoForge 21.1.267/);
  assert.match(html, /&lt;img/);
  assert.match(html, /&lt;script/);
  assert.doesNotMatch(html, /<img|<script|data-run-snapshot-prepare="[^"]+"[^>]* disabled/);
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.navigations, []);
  h.state.active = profiles[1];
  assert.equal(h.run("runSnapshotPreparationMarkup()"), "", "A stale poll must not put the old action on another profile");
  h.state.active = profiles[0];
  h.state.runSnapshotPreparation.item = null;
  assert.equal(h.run("runSnapshotPreparationMarkup()"), "");
  h.state.runSnapshotPreparation.item = preparationItem();
  h.state.buildProfile = "stable";
  assert.equal(h.run("runSnapshotPreparationMarkup()"), "");
});

test("Minecraft preparation rejects malformed readiness and renders unsupported recipes as disabled text", () => {
  const h = preparationHarness(), good = () => ({format: "BlockHarborSnapshotPreparation/1", item: preparationItem()});
  const invalid = [null, {...good(), format: "Future/2"}, {...good(), extra: true},
    ...[{profileId: "../copy"}, {snapshotId: "bad"}, {name: "x".repeat(49)}, {name: "bad\u007fname"},
      {message: "x".repeat(301)}, {canPrepare: "yes"}, {path: "private-path"},
      {runtime: {minecraft: "1.21.1", loader: "neoforge", loaderVersion: null}},
      {runtime: {minecraft: "x".repeat(151), loader: "neoforge", loaderVersion: "21.1.267"}},
      {runtime: {minecraft: "1.21.1", loader: "future", loaderVersion: "pin"}},
    ].map(changes => ({...good(), item: preparationItem(changes)}))];
  for (const value of invalid) {
    h.state.runSnapshotPreparation = value;
    const html = h.run("runSnapshotPreparationMarkup()");
    assert.match(html, /Не удалось прочитать состояние подготовки Minecraft/);
    assert.doesNotMatch(html, /data-run-snapshot-prepare|private-path/);
  }
  h.state.runSnapshotPreparation = {format: "BlockHarborSnapshotPreparation/1", item: preparationItem({canPrepare: false,
    runtime: {minecraft: "1.21.1", loader: "vanilla", loaderVersion: null}, message: "Unsupported <script>recipe</script>"})};
  const html = h.run("runSnapshotPreparationMarkup()");
  assert.match(html, / disabled/);
  assert.match(html, /Unsupported &lt;script/);
  assert.doesNotMatch(html, /<script/);
});

test("Minecraft preparation sends only the chosen profile and snapshot and prevents duplicate submission", async () => {
  const h = preparationHarness();
  const task = h.prepare();
  await h.prepare();
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.requests[0].data, {action: "prepareRunSnapshotCopy", profileId: profiles[0], snapshotId: hashes[0]});
  assert.equal(h.run("runSnapshotPreparationSubmission"), true);
  h.requests[0].resolve({job: "abc1234567"});
  await task;
  assert.equal(h.run("pendingRunSnapshotPreparation.profileId"), profiles[0]);
  assert.equal(h.run("pendingRunSnapshotPreparation.snapshotId"), hashes[0]);
  assert.equal(h.state.active, profiles[0]);
  assert.deepEqual(h.navigations, []);
  assert.equal(h.dialog.open, false);
  await h.prepare();
  assert.equal(h.requests.length, 1);
});

test("Minecraft preparation refuses stale selection, unavailable capability and other active snapshot work", async () => {
  const h = preparationHarness();
  await h.prepare(profiles[1]);
  await h.prepare(profiles[0], hashes[1]);
  h.state.runSnapshotPreparation.item.canPrepare = false;
  await h.prepare();
  h.state.runSnapshotPreparation.item.canPrepare = true;
  h.state.job.busy = true;
  await h.prepare();
  h.state.job.busy = false;
  for (const flag of ["runSnapshotCopySubmission", "runSnapshotCandidatesSubmission"]) {
    h.run(flag + " = true;");
    await h.prepare();
    h.run(flag + " = false;");
  }
  h.state.buildProfile = "stable";
  await h.prepare();
  assert.equal(h.requests.length, 0);
});

test("a late preparation acceptance preserves a newer selection, view and modal", async () => {
  const h = preparationHarness(), task = h.prepare();
  h.state.active = profiles[1];
  h.dialog.open = true;
  h.run('view = "settings"; navigationRequest++;');
  h.requests[0].resolve({job: "abc1234567"});
  await task;
  assert.equal(h.state.active, profiles[1]);
  assert.equal(h.run("view"), "settings");
  assert.equal(h.dialog.open, true);
  assert.equal(h.run("pendingRunSnapshotPreparation.profileId"), profiles[0]);
  assert.deepEqual(h.navigations, []);
});

test("preparation rejection and malformed acceptance stay text notices and permit explicit retry", async () => {
  for (const reply of [null, {job: "wrong"}, Error("Preparation unavailable <script>bad</script>")]) {
    const h = preparationHarness(), task = h.prepare();
    if (reply instanceof Error) h.requests[0].reject(reply); else h.requests[0].resolve(reply);
    await task;
    assert.equal(h.run("runSnapshotPreparationSubmission"), false);
    assert.equal(h.run("pendingRunSnapshotPreparation"), null);
    assert.equal(h.notices.length, 1);
    assert.equal(h.notices[0][1], true);
    assert.equal(h.state.active, profiles[0]);
    const retry = h.prepare();
    assert.equal(h.requests.length, 2);
    h.requests[1].resolve({job: "abc1234567"});
    await retry;
  }
});

test("an immediately completed preparation retries its full refresh without selecting or launching the old copy", async () => {
  const h = preparationHarness();
  const completed = {id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-prepare", preparedProfile: profiles[0],
    sourceSnapshotId: hashes[0], installedId: "neoforge-21.1.267", message: "Prepared",
    runSnapshotPreparation: {format: "BlockHarborSnapshotPreparation/1", item: null}};
  h.run("tick = productionTick;");
  h.context.refreshFailure = Error("Temporary state failure");
  const task = h.prepare();
  h.state.active = profiles[1];
  h.dialog.open = true;
  h.run('view = "settings"; navigationRequest++;');
  h.requests[0].resolve({job: completed.id});
  await flush();
  h.requests[1].resolve(completed);
  await task;
  assert.equal(h.refreshes, 1);
  assert.equal(h.run("pendingRunSnapshotPreparation.id"), completed.id);
  h.context.refreshFailure = null;
  const retry = h.run("tick()");
  h.requests[2].resolve(completed);
  await retry;
  assert.equal(h.refreshes, 2);
  assert.equal(h.run("pendingRunSnapshotPreparation"), null);
  assert.equal(h.state.active, profiles[1]);
  assert.equal(h.run("view"), "settings");
  assert.equal(h.dialog.open, true);
  assert.deepEqual(h.navigations, []);
  assert.equal(h.requests.filter(row => row.data?.action === "play").length, 0);
  assert.equal(h.notices.filter(([message]) => message === "Prepared").length, 1);
});

test("preparation polling updates only the current copy and never navigates or starts a job", () => {
  const h = preparationHarness();
  h.run("updateRunSnapshotPreparationState(state.job)");
  assert.match(h.preparationHost.innerHTML, /Подготовить Minecraft/);
  h.context.updatedPreparation = {runSnapshotPreparation: {format: "BlockHarborSnapshotPreparation/1",
    item: preparationItem({canPrepare: false, message: "Busy elsewhere"})}};
  h.run("updateRunSnapshotPreparationState(updatedPreparation)");
  assert.match(h.preparationHost.innerHTML, /Busy elsewhere/);
  assert.match(h.preparationHost.innerHTML, / disabled/);
  h.state.active = profiles[1];
  h.run("updateRunSnapshotPreparationState(updatedPreparation)");
  assert.equal(h.preparationHost.innerHTML, "");
  assert.equal(h.requests.length, 0);
  assert.deepEqual(h.navigations, []);
});

function candidateRow(index = 0, changes = {}) {
  return {profileId: profiles[index], name: "Local build " + (index + 1), runtime: row(0).runtime,
    compositionMatch: "exact", counts: {missing: 0, extra: 0, changed: 0},
    differences: {missing: [], extra: [], changed: []}, detailsTruncated: false, runtimeDifferences: [], reasons: [], ...changes};
}
function candidateReport(rows = [candidateRow()]) {
  return {format: "BlockHarborLocalCandidates/1", sourceSnapshotId: hashes[0], inspection: "current-profile",
    scope: "selected-inputs", compatibility: "unconfirmed", shareable: false, complete: false, profileCount: rows.length, rows};
}
function candidatesHarness() {
  const h = copyHarness();
  h.state.runSnapshots.candidates = "local-profiles-v1";
  h.openCandidates = (id = ids[0], hash = hashes[0]) => {
    h.context.searchId = id; h.context.searchHash = hash;
    return h.run("showRunSnapshotCandidates(searchId, searchHash)");
  };
  h.completeCandidates = (changes = {}) => {
    h.context.completedCandidates = {id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-candidates",
      sourceSnapshotId: hashes[0], candidateSearch: candidateReport(), ...changes};
    h.run("state.job = completedCandidates; finishRunSnapshotCandidates(completedCandidates)");
  };
  h.render = report => {h.context.report = report; return h.run("runSnapshotCandidatesMarkup(report, '" + hashes[0] + "')");};
  return h;
}

test("candidate search requires the explicit development capability and an available capture", () => {
  const h = candidatesHarness();
  assert.match(h.run("runSnapshotsPanel()"), /Найти среди моих сборок/);
  for (const value of [undefined, "future"]) {
    h.state.runSnapshots.candidates = value;
    assert.doesNotMatch(h.run("runSnapshotsPanel()"), /data-run-candidates/);
    h.openCandidates();
    assert.equal(h.requests.length, 0);
  }
  h.state.runSnapshots.candidates = "local-profiles-v1";
  h.state.runSnapshots.runs[0].copy.available = false;
  assert.match(h.run("runSnapshotsPanel()"), new RegExp('data-run-candidates="' + ids[0] + '"[^>]+disabled'));
  h.openCandidates();
  assert.equal(h.requests.length, 0);
  h.state.buildProfile = "stable";
  assert.equal(h.run("runSnapshotsPanel()"), "");
});

test("candidate report shows all matches, differences, busy and unknown states without exposing protocol fields", () => {
  const h = candidatesHarness();
  const report = candidateReport([
    candidateRow(), candidateRow(1),
    candidateRow(0, {profileId: "f".repeat(32), name: '<img src=x onerror="bad">', compositionMatch: "different",
      counts: {missing: 2, extra: 1, changed: 1}, differences: {missing: ["mods/missing.jar"], extra: ["mods/extra.jar"], changed: ["config/neoforge-common.toml"]},
      detailsTruncated: true, runtimeDifferences: ["loaderVersion"], reasons: ["files-missing", "files-extra", "files-changed"]}),
    candidateRow(0, {profileId: "1".repeat(32), compositionMatch: "unknown", runtime: {...row(0).runtime, installedId: null}, reasons: ["installation-unconfirmed"]}),
    candidateRow(0, {profileId: "2".repeat(32), compositionMatch: "unavailable", runtime: null, counts: null, reasons: ["profile-busy"]}),
  ]);
  const html = h.render(report);
  assert.equal((html.match(/class="run-candidate"/g) || []).length, 5);
  assert.equal((html.match(/data-composition="exact"/g) || []).length, 2);
  assert.match(html, /Совпадений выбранных файлов: <strong>2/);
  assert.match(html, /mods\/missing.jar/);
  assert.match(html, /Показана часть имён/);
  assert.match(html, /Точная установленная версия ещё не подтверждена/);
  assert.match(html, /Сборка занята игрой/);
  assert.match(html, /&lt;img/);
  assert.doesNotMatch(html, /<img|<script|installation-unconfirmed|profile-busy|BlockHarborLocalCandidates|fabric-loader|1{64}/);
  assert.match(h.render(candidateReport([])), /Местных сборок пока нет/);
});

test("candidate reports fail closed for forged completeness, identities, paths or exact claims", () => {
  const h = candidatesHarness();
  const changes = [
    r => r.complete = true,
    r => r.shareable = true,
    r => r.compatibility = "compatible",
    r => r.inspection = "captured-before-start",
    r => r.sourceSnapshotId = hashes[1],
    r => r.profileCount = 513,
    r => r.profileCount = 2,
    r => r.rows.push({...r.rows[0]}),
    r => r.rows[0].runtime.installedId = null,
    r => r.rows[0].reasons.push("unknown"),
    r => r.rows[0].counts.extra = 1,
    r => r.rows[0].runtimeDifferences.push("loaderVersion"),
    r => r.rows[0].unknown = "value",
    r => r.rows[0].differences.extra = ["../private/token"],
    r => r.rows[0].differences.extra = ["C:/private/file"],
    r => r.rows[0].differences.extra = ["mods/../../private"],
    r => r.rows[0].differences.extra = ["mods/a\\b.jar"],
    r => r.rows[0].profileId = "invalid",
    r => r.rows[0].name = "x".repeat(49),
    r => r.rows[0].compositionMatch = "compatible",
  ];
  for (const change of changes) {
    const report = candidateReport();
    change(report);
    assert.throws(() => h.render(report), /Не удалось прочитать результат поиска сборок/);
  }
});

test("candidate search starts once from its card with only run and snapshot identifiers", async () => {
  const h = candidatesHarness(), task = h.openCandidates(), form = h.form;
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.requests[0].data, {action: "findRunSnapshotCandidates", runId: ids[0], snapshotId: hashes[0]});
  assert.equal(form.submit.disabled, true);
  await h.submit(); h.openCandidates(); h.openCopy();
  assert.equal(h.requests.length, 1);
  h.requests[0].resolve({job: "abc1234567"});
  await task;
  assert.equal(h.dialog.open, true);
  assert.equal(form.submit.disabled, true);
  assert.deepEqual(h.remembered, [{id: "abc1234567", action: "findRunSnapshotCandidates"}]);
  h.completeCandidates();
  assert.equal(form.submit.disabled, false);
  assert.equal(form.output.hidden, false);
  assert.match(form.output.innerHTML, /Выбранные файлы совпадают/);
  assert.equal(form.status.textContent, "Поиск сборок завершён.");
  assert.deepEqual(h.navigations, []);
});

test("search acceptance and completion never overwrite a closed or newer dialog", async () => {
  for (const change of ["closed", "replaced", "navigation", "stable"]) {
    const h = candidatesHarness(), task = h.openCandidates(), form = h.form;
    if (change === "closed") h.dialog.open = false;
    if (change === "replaced") h.replace();
    if (change === "navigation") h.run("navigationRequest++");
    if (change === "stable") h.state.buildProfile = "stable";
    h.requests[0].resolve({job: "abc1234567"}); await task;
    h.completeCandidates();
    assert.equal(form.output.innerHTML, "", change);
    assert.deepEqual(h.navigations, [], change);
  }
  for (const change of ["closed", "replaced", "navigation", "stable"]) {
    const h = candidatesHarness(), task = h.openCandidates(), form = h.form;
    h.requests[0].resolve({job: "abc1234567"}); await task;
    if (change === "closed") h.dialog.open = false;
    if (change === "replaced") h.replace();
    if (change === "navigation") h.run("navigationRequest++");
    if (change === "stable") h.state.buildProfile = "stable";
    h.completeCandidates();
    assert.equal(form.output.innerHTML, "", change);
  }
});

test("a selected snapshot remains usable after its source exits, but a repeat requires a current source", async () => {
  for (const timing of ["before-ack", "after-ack", "new-snapshot-before-ack"]) {
    const h = candidatesHarness(), task = h.openCandidates(), form = h.form;
    if (timing === "before-ack") h.state.runSnapshots.runs = [];
    if (timing === "new-snapshot-before-ack") h.state.runSnapshots.runs[0].snapshotId = hashes[1];
    h.requests[0].resolve({job: "abc1234567"}); await task;
    if (timing === "after-ack") h.state.runSnapshots.runs = [];
    h.completeCandidates();
    assert.match(form.output.innerHTML, /Выбранные файлы совпадают/, timing);
    await h.submit();
    assert.equal(h.requests.length, 1);
    assert.equal(form.output.hidden, true);
    assert.match(form.status.textContent, /Запуск или его снимок изменился/);
  }
});

test("failed and cancelled candidate jobs show only a text status and permit an explicit retry", async () => {
  for (const completion of [{ok: false, message: '<script>Failure</script>'}, {ok: false, cancelled: true, message: "Поиск сборок отменён."},
    {sourceSnapshotId: hashes[1]}, {kind: "different-job"}, {candidateSearch: {...candidateReport(), complete: true}}]) {
    const h = candidatesHarness(), task = h.openCandidates(), form = h.form;
    h.requests[0].resolve({job: "abc1234567"}); await task;
    h.completeCandidates(completion);
    assert.equal(form.output.hidden, true);
    assert.equal(form.output.innerHTML, "");
    assert.equal(form.submit.disabled, false);
    assert.notEqual(form.status.textContent, "");
    const retry = h.submit();
    assert.equal(h.requests.length, 2);
    h.requests[1].reject(Error("Retry refused")); await retry;
    assert.equal(form.status.textContent, "Retry refused");
    assert.equal(form.submit.disabled, false);
  }
});

test("rejected or malformed search acceptance resets the current modal without creating a pending job", async () => {
  for (const response of [null, {}, {job: "wrong-id"}, {error: true}]) {
    const h = candidatesHarness(), task = h.openCandidates(), form = h.form;
    if (response?.error) h.requests[0].reject(Error('<script>Unavailable</script>'));
    else h.requests[0].resolve(response);
    await task;
    assert.equal(form.submit.disabled, false);
    assert.equal(form.output.innerHTML, "");
    assert.equal(form.status.innerHTML, "");
    assert.notEqual(form.status.textContent, "");
    assert.equal(h.run("pendingRunSnapshotCandidates"), null);
  }
});

test("the ordinary poll delivers search results after a full refresh and retries a failed refresh", async () => {
  const h = candidatesHarness(); h.run("tick = productionTick");
  const task = h.openCandidates(), form = h.form;
  h.requests[0].resolve({job: "abc1234567"}); await flush();
  const completed = {id: "abc1234567", busy: false, ok: true, kind: "run-snapshot-candidates", sourceSnapshotId: hashes[0],
    candidateSearch: candidateReport(), message: "Поиск сборок завершён."};
  h.context.refreshFailure = Error("Temporary state failure");
  h.requests[1].resolve(completed); await task;
  assert.equal(form.output.innerHTML, "");
  assert.equal(h.run("pendingRunSnapshotCandidates.id"), completed.id);
  h.context.refreshFailure = null;
  const retry = h.run("tick()"); h.requests[2].resolve(completed); await retry;
  assert.match(form.output.innerHTML, /Выбранные файлы совпадают/);
  assert.equal(form.submit.disabled, false);
  assert.equal(h.refreshes, 2);
  assert.equal(h.notices.filter(([text]) => text === completed.message).length, 1);
});

function recheckResult(changes = {}) {
  return {format: "BlockHarborCandidateRecheck/1", sourceSnapshotId: hashes[0], profileId: profiles[1],
    name: "Local build 2", runtime: {...row(0).runtime}, compositionMatch: "exact", scope: "selected-inputs",
    compatibility: "unconfirmed", shareable: false, complete: false, ...changes};
}
function recheckJob(changes = {}) {
  return {id: "def1234567", busy: false, ok: true, kind: "run-snapshot-candidate-recheck", profileId: profiles[1],
    sourceSnapshotId: hashes[0], searchJob: "abc1234567", candidateRecheck: recheckResult(),
    message: "Выбранные файлы сборки повторно проверены.", ...changes};
}
async function recheckHarness() {
  const h = candidatesHarness();
  h.state.runSnapshots.candidateSelection = "rechecked-local-v1";
  const search = h.openCandidates(); h.requests[0].resolve({job: "abc1234567"}); await search;
  h.completeCandidates({candidateSearch: candidateReport([candidateRow(), candidateRow(1)])});
  h.choose = (overrides = {}) => h.form.listeners.click({preventDefault() {}, target: {closest: () => ({disabled: false,
    dataset: {runCandidateSelect: profiles[1], snapshotId: hashes[0], searchJob: "abc1234567", ...overrides}})}});
  h.completeRecheck = (changes = {}) => {
    h.context.completedRecheck = recheckJob(changes);
    return h.run("state.job = completedRecheck; finishRunSnapshotCandidateRecheck(completedRecheck)");
  };
  h.selectHome = id => h.emit("change", {target: {id: "homeBuild", value: id, disabled: false, closest() {return null;}}});
  h.selectCard = id => h.emit("click", {target: {closest: () => ({dataset: {pick: id}, disabled: false})}});
  return h;
}

test("candidate selection requires its capability, a successful search token and an exact row", async () => {
  const h = await recheckHarness();
  assert.equal((h.form.output.innerHTML.match(/data-run-candidate-select=/g) || []).length, 2);
  assert.match(h.form.output.innerHTML, /Проверить и выбрать/);
  assert.match(h.form.output.innerHTML, /data-search-job="abc1234567"/);
  const report = candidateReport([candidateRow(), candidateRow(1, {compositionMatch: "different",
    counts: {missing: 0, extra: 1, changed: 0}, differences: {missing: [], extra: ["mods/extra.jar"], changed: []}})]);
  h.context.selectableReport = report;
  const html = h.run("runSnapshotCandidatesMarkup(selectableReport, '" + hashes[0] + "', 'abc1234567')");
  assert.equal((html.match(/data-run-candidate-select=/g) || []).length, 1);
  assert.doesNotMatch(h.render(report), /data-run-candidate-select=/, "An unbound report has no actions");
  for (const capability of [undefined, "future"]) {
    h.state.runSnapshots.candidateSelection = capability;
    assert.doesNotMatch(h.run("runSnapshotCandidatesMarkup(selectableReport, '" + hashes[0] + "', 'abc1234567')"), /data-run-candidate-select=/);
    await h.choose(); assert.equal(h.requests.length, 1);
  }
});

test("recheck accepts only the exact displayed identities and remains usable after the source closes", async () => {
  const h = await recheckHarness();
  for (const changed of [{runCandidateSelect: "f".repeat(32)}, {snapshotId: hashes[1]}, {searchJob: "def1234567"}]) await h.choose(changed);
  assert.equal(h.requests.length, 1);
  h.state.runSnapshots.runs = [];
  const task = h.choose();
  assert.deepEqual(h.requests[1].data, {action: "recheckRunSnapshotCandidate", searchJob: "abc1234567", snapshotId: hashes[0], profileId: profiles[1]});
  await h.choose(); await h.submit(); h.openCopy();
  assert.equal(h.requests.length, 2);
  h.requests[1].resolve({job: "def1234567"}); await task;
  assert.equal(h.run("pendingRunSnapshotCandidateRecheck.follow"), true);
  assert.equal(h.form.submit.disabled, true);
});

test("successful candidate recheck selects once through the ordinary action without navigating or launching", async () => {
  const h = await recheckHarness(), form = h.form, task = h.choose();
  h.requests[1].resolve({job: "def1234567"}); await task;
  const completion = h.completeRecheck();
  assert.deepEqual(h.requests[2].data, {action: "select", id: profiles[1]});
  assert.equal(h.observed.at(-1).id, "def1234567");
  assert.equal(h.observed.at(-1).busy, false, "Hide verification cancellation before committing the ordinary choice");
  assert.equal(h.run("selectingBuild"), true);
  await h.completeRecheck();
  assert.equal(h.requests.length, 3);
  h.context.refreshEffect = () => {h.state.active = profiles[1];};
  h.requests[2].resolve({ok: true}); await completion;
  assert.equal(h.run("pendingRunSnapshotCandidateRecheck"), null);
  assert.equal(h.run("selectingBuild"), false);
  assert.equal(h.form, form); assert.equal(h.dialog.open, true); assert.equal(h.run("view"), "friends");
  assert.equal(form.submit.disabled, false);
  assert.match(form.status.textContent, /Сборка выбрана/);
  assert.deepEqual(h.navigations, []);
  assert.deepEqual(h.requests.map(request => request.data?.action), ["findRunSnapshotCandidates", "recheckRunSnapshotCandidate", "select"]);
});

test("candidate recheck result fails closed for mismatched jobs, incomplete runtime and forged claims", async () => {
  const cases = [
    job => job.kind = "run-snapshot-prepare", job => job.searchJob = "1234567890", job => job.profileId = profiles[0],
    job => job.sourceSnapshotId = hashes[1], job => job.busy = true,
    job => job.candidateRecheck.format = "future", job => job.candidateRecheck.profileId = profiles[0],
    job => job.candidateRecheck.sourceSnapshotId = hashes[1], job => job.candidateRecheck.extra = "unknown",
    job => job.candidateRecheck.complete = true, job => job.candidateRecheck.shareable = true,
    job => job.candidateRecheck.compatibility = "confirmed", job => job.candidateRecheck.scope = "all-inputs",
    job => job.candidateRecheck.compositionMatch = "unknown", job => job.candidateRecheck.name = "x".repeat(49),
    job => job.candidateRecheck.name = " ", job => job.candidateRecheck.runtime.installedId = null,
    job => job.candidateRecheck.runtime.loaderVersion = null, job => job.candidateRecheck.runtime.loader = "bta",
    job => job.candidateRecheck.runtime.minecraft = "x\nprivate", job => job.candidateRecheck.runtime.path = "C:/private",
  ];
  for (const change of cases) {
    const h = await recheckHarness(), task = h.choose();
    h.requests[1].resolve({job: "def1234567"}); await task;
    const job = recheckJob(); change(job);
    await h.completeRecheck(job);
    assert.equal(h.requests.length, 2);
    if (!job.busy) assert.match(h.form.status.textContent, /устарел|Не удалось прочитать/);
  }
});

test("failed, cancelled and cancel-requested rechecks never select and render errors only as text", async () => {
  for (const change of [{ok: false}, {ok: false, cancelled: true}, {cancelled: true}, {cancelRequested: true}]) {
    const h = await recheckHarness(), task = h.choose();
    h.requests[1].resolve({job: "def1234567"}); await task;
    await h.completeRecheck({...change, message: '<script>Cannot select</script>'});
    assert.equal(h.requests.length, 2);
    assert.equal(h.state.active, profiles[0]);
    assert.equal(h.form.status.textContent, '<script>Cannot select</script>');
    assert.equal(h.form.status.innerHTML, "");
    assert.equal(h.form.submit.disabled, false);
    assert.equal(h.run("pendingRunSnapshotCandidateRecheck"), null);
  }
});

test("recheck acknowledgement and completion preserve newer navigation, dialog, active profile and intent", async () => {
  for (const timing of ["before-ack", "after-ack"]) for (const change of ["closed", "replaced", "navigation", "active", "aba", "capability"]) {
    const h = await recheckHarness(), task = h.choose();
    const alter = () => {
      if (change === "closed") h.dialog.open = false;
      if (change === "replaced") h.replace();
      if (change === "navigation") h.run("navigationRequest++; view = 'settings'");
      if (change === "active") h.state.active = profiles[1];
      if (change === "aba") h.run("buildSelectionIntent += 2");
      if (change === "capability") h.state.runSnapshots.candidateSelection = "future";
    };
    if (timing === "before-ack") alter();
    h.requests[1].resolve({job: "def1234567"}); await task;
    if (timing === "after-ack") alter();
    await h.completeRecheck();
    assert.equal(h.requests.length, 2, timing + " / " + change);
    assert.deepEqual(h.navigations, []);
  }
});

test("both ordinary selection handlers record intent before their requests and prevent an ABA follow-up", async () => {
  for (const method of ["selectHome", "selectCard"]) {
    const h = await recheckHarness(), task = h.choose();
    h.requests[1].resolve({job: "def1234567"}); await task;
    const intent = h.run("buildSelectionIntent");
    const away = h[method](profiles[1]); await flush();
    assert.equal(h.run("buildSelectionIntent"), intent + 1, method);
    assert.equal(h.state.active, profiles[0], "The request is still pending");
    h.context.refreshEffect = () => {h.state.active = profiles[1];};
    h.requests[2].resolve({ok: true}); await away;
    const back = h[method](profiles[0]); await flush();
    h.context.refreshEffect = () => {h.state.active = profiles[0];};
    h.requests[3].resolve({ok: true}); await back;
    assert.equal(h.run("buildSelectionIntent"), intent + 2);
    await h.completeRecheck();
    assert.equal(h.requests.length, 4, "Only the two explicit choices are sent");
    assert.equal(h.state.active, profiles[0]);
  }
});

test("a normal choice already awaiting its reply suppresses the rechecked selection", async () => {
  const h = await recheckHarness(), task = h.choose();
  h.requests[1].resolve({job: "def1234567"}); await task;
  const selection = h.selectHome(profiles[1]); await flush();
  await h.completeRecheck();
  assert.equal(h.requests.length, 3);
  h.context.refreshEffect = () => {h.state.active = profiles[1];};
  h.requests[2].resolve({ok: true}); await selection;
  assert.equal(h.run("selectingBuild"), false);
});

test("cancel intent before or after acknowledgement prevents a late successful recheck from selecting", async () => {
  for (const timing of ["before-ack", "after-ack"]) {
    const h = await recheckHarness(), task = h.choose();
    if (timing === "before-ack") h.run("cancelRunSnapshotCandidateRecheckIntent('def1234567')");
    h.requests[1].resolve({job: "def1234567"}); await task;
    if (timing === "after-ack") h.run("cancelRunSnapshotCandidateRecheckIntent('def1234567')");
    await h.completeRecheck();
    assert.equal(h.requests.length, 2);
    assert.equal(h.state.active, profiles[0]);
  }
});

test("a superseded late recheck acknowledgement cannot replace the new job or schedule a select", async () => {
  const h = await recheckHarness(), task = h.choose();
  h.run("acceptedJobGeneration++; lastJob = 'fed1234567'; state.job = {id: 'fed1234567', busy: true, kind: 'other'}");
  h.requests[1].resolve({job: "def1234567"}); await task;
  assert.equal(h.run("lastJob"), "fed1234567");
  assert.equal(h.run("pendingRunSnapshotCandidateRecheck"), null);
  await h.completeRecheck();
  assert.equal(h.requests.length, 2);
  assert.match(h.form.status.textContent, /Результат проверки устарел/);
  assert.equal(h.form.submit.disabled, false);
});

test("a different observed job releases the original recheck form without selecting or touching a new dialog", async () => {
  for (const replace of [false, true]) {
    const h = await recheckHarness(), task = h.choose(), form = h.form;
    h.requests[1].resolve({job: "def1234567"}); await task;
    if (replace) h.replace();
    h.run("state.job = {id: 'fed1234567', busy: true, kind: 'other'}; observeProgress(state.job)");
    await flush();
    assert.equal(h.run("pendingRunSnapshotCandidateRecheck"), null);
    assert.equal(h.requests.length, 2);
    if (!replace) {
      assert.equal(form.submit.disabled, false);
      assert.match(form.status.textContent, /Результат проверки устарел/);
    }
  }
});

test("recheck rejection and malformed acceptance keep the report and permit an explicit retry", async () => {
  for (const reply of [null, {}, {job: "wrong"}, Error('<script>Rejected</script>')]) {
    const h = await recheckHarness(), task = h.choose();
    if (reply instanceof Error) h.requests[1].reject(reply); else h.requests[1].resolve(reply);
    await task;
    assert.equal(h.run("pendingRunSnapshotCandidateRecheck"), null);
    assert.equal(h.run("runSnapshotCandidateRecheckSubmission"), false);
    assert.equal(h.form.submit.disabled, false);
    assert.match(h.form.output.innerHTML, /data-run-candidate-select=/);
    assert.equal(h.form.status.innerHTML, "");
    const retry = h.choose(); h.requests[2].reject(Error("Retry rejected")); await retry;
    assert.equal(h.requests.length, 3);
  }
});

test("instant recheck completion retries full state reads and never resends an accepted selection", async () => {
  const h = await recheckHarness(); h.run("tick = productionTick");
  const task = h.choose(); h.requests[1].resolve({job: "def1234567"}); await flush();
  h.context.refreshFailure = Error("First read failed");
  h.requests[2].resolve(recheckJob()); await task;
  assert.equal(h.requests.length, 3);
  assert.equal(h.run("pendingRunSnapshotCandidateRecheck.id"), "def1234567");
  h.context.refreshFailure = null;
  const retry = h.run("tick()"); h.requests[3].resolve(recheckJob()); await flush();
  assert.deepEqual(h.requests[4].data, {action: "select", id: profiles[1]});
  h.context.refreshFailure = Error("Read after accepted select failed");
  h.requests[4].resolve({ok: true}); await retry;
  assert.equal(h.run("pendingRunSnapshotCandidateRecheck.selected"), true);
  assert.equal(h.run("selectingBuild"), false);
  h.context.refreshFailure = null;
  h.context.refreshEffect = () => {h.state.active = profiles[1];};
  const finalRead = h.run("tick()"); h.requests[5].resolve(recheckJob()); await finalRead;
  assert.equal(h.run("pendingRunSnapshotCandidateRecheck"), null);
  assert.equal(h.requests.filter(request => request.data?.action === "select").length, 1);
  assert.match(h.form.status.textContent, /Сборка выбрана/);
});

test("select request failure is not retried automatically and a new dialog survives the commit", async () => {
  for (const outcome of ["failed", "new-dialog"]) {
    const h = await recheckHarness(), task = h.choose();
    h.requests[1].resolve({job: "def1234567"}); await task;
    const completion = h.completeRecheck();
    if (outcome === "failed") h.requests[2].reject(Error('<script>Select failed</script>'));
    else {
      h.replace();
      h.context.refreshEffect = () => {h.state.active = profiles[1];};
      h.requests[2].resolve({ok: true});
    }
    await completion; await h.completeRecheck();
    assert.equal(h.requests.length, 3);
    assert.equal(h.dialog.open, true);
    assert.equal(h.run("selectingBuild"), false);
    if (outcome === "failed") {
      assert.equal(h.form.status.textContent, '<script>Select failed</script>');
      assert.equal(h.form.status.innerHTML, "");
    }
  }
});

const searchCopyId = "f".repeat(32);
function searchCopyJob(changes = {}) {
  return {id: "def1234567", busy: false, ok: true, kind: "run-snapshot-copy", copyOperation: "search",
    sourceSnapshotId: hashes[0], searchJob: "abc1234567", copyId: searchCopyId, createdProfile: searchCopyId,
    fileCount: 3, byteCount: 120, message: "Отдельная сборка создана из сохранённых файлов.", ...changes};
}
async function searchCopyHarness(rows = []) {
  const h = candidatesHarness();
  h.state.runSnapshots.candidateCopy = "search-bound-local-v1";
  const search = h.openCandidates(); h.requests[0].resolve({job: "abc1234567"}); await search;
  h.completeCandidates({candidateSearch: candidateReport(rows)});
  h.openSearchCopy = (overrides = {}) => h.form.listeners.click({preventDefault() {}, target: {closest: () => ({disabled: false,
    dataset: {runSearchCopy: "1", snapshotId: hashes[0], searchJob: "abc1234567", ...overrides}})}});
  h.ack = (changes = {}) => h.requests.at(-1).resolve({job: "def1234567", copyId: searchCopyId, replayed: false, ...changes});
  h.completeSearchCopy = (changes = {}, publish = true) => {
    if (publish && !h.state.profiles.some(p => p.id === searchCopyId))
      h.state.profiles.push({id: searchCopyId, name: "Created independent copy", version: "1.20.1", loader: "fabric"});
    h.context.completedSearchCopy = searchCopyJob(changes);
    return h.run("state.job = completedSearchCopy; finishRunSnapshotCopy(completedSearchCopy)");
  };
  h.selectHome = id => h.emit("change", {target: {id: "homeBuild", value: id, disabled: false, closest() {return null;}}});
  return h;
}

test("copy input counts describe only a validated completed attempt without paths", () => {
  const h = copyHarness();
  h.context.counted = searchCopyJob({inputSources: {format: "BlockHarborCopyInputs/1", cacheFiles: 1, localFiles: 1, existingFiles: 1}});
  const text = h.run("runSnapshotCopySourcesText(counted)");
  assert.match(text, /из кэша — 1/);
  assert.match(text, /из местных сборок — 1/);
  assert.match(text, /уже готовые — 1/);
  const original = h.context.counted.inputSources;
  for (const inputSources of [undefined, null, [], {}, {...original, format: "future"},
    {...original, cacheFiles: "1"}, {...original, localFiles: -1}, {...original, localFiles: 1.5},
    {...original, existingFiles: true}, {...original, cacheFiles: 4001}, {...original, cacheFiles: 2},
    {...original, localFiles: '<img src=x>'}, {...original, path: "C:/private/donor"}]) {
    h.context.counted.inputSources = inputSources;
    assert.equal(h.run("runSnapshotCopySourcesText(counted)"), "");
    assert.equal(h.run("runSnapshotCopyMessage(counted, 'Created')"), "Created");
  }
});

test("copy counters are hidden for incomplete or unsuccessful jobs and stable builds", () => {
  const h = copyHarness();
  const inputSources = {format: "BlockHarborCopyInputs/1", cacheFiles: 1, localFiles: 2, existingFiles: 0};
  for (const changes of [{busy: true}, {ok: false}, {cancelled: true}, {kind: "play"}, {createdProfile: "../outside"},
    {fileCount: 2}, {fileCount: true}, {fileCount: 4001}]) {
    h.context.counted = searchCopyJob({inputSources, ...changes});
    assert.equal(h.run("runSnapshotCopySourcesText(counted)"), "");
  }
  h.context.counted = searchCopyJob({inputSources});
  h.state.buildProfile = "stable";
  assert.equal(h.run("runSnapshotCopySourcesText(counted)"), "");
});

test("a completed search copy presents local reuse counts without changing its selection contract", async () => {
  const h = await searchCopyHarness();
  await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
  const completion = h.completeSearchCopy({inputSources: {format: "BlockHarborCopyInputs/1", cacheFiles: 1, localFiles: 2, existingFiles: 0}});
  h.context.refreshEffect = () => {h.state.active = searchCopyId;};
  h.requests[2].resolve({ok: true}); await completion;
  assert.match(h.form.output.textContent, /Сборка создана и выбрана/);
  assert.match(h.form.output.textContent, /из местных сборок — 2/);
  assert.match(h.form.output.textContent, /из кэша — 1/);
  assert.equal(h.form.output.innerHTML, "");
  assert.equal(h.state.active, searchCopyId);
  assert.deepEqual(h.requests.map(r => r.data?.action), ["findRunSnapshotCandidates", "createRunSnapshotSearchCopy", "select"]);
});

test("search copy requires its explicit capability, a successful binding and zero exact matches", async () => {
  const h = await searchCopyHarness();
  assert.match(h.form.output.innerHTML, /data-run-search-copy="1"/);
  assert.match(h.form.output.innerHTML, /data-search-job="abc1234567"/);
  assert.match(h.form.output.innerHTML, /Создать отдельную сборку/);
  assert.doesNotMatch(h.render(candidateReport([])), /data-run-search-copy/, "Unbound reports have no copy action");
  for (const capability of [undefined, "future"]) {
    h.state.runSnapshots.candidateCopy = capability;
    h.context.noMatches = candidateReport([]);
    assert.doesNotMatch(h.run("runSnapshotCandidatesMarkup(noMatches, '" + hashes[0] + "', 'abc1234567')"), /data-run-search-copy/);
    await h.openSearchCopy(); assert.equal(h.modals.length, 1);
  }
  const exact = await searchCopyHarness([candidateRow()]);
  assert.doesNotMatch(exact.form.output.innerHTML, /data-run-search-copy/);
  await exact.openSearchCopy(); assert.equal(exact.modals.length, 1);
  const differing = await searchCopyHarness([candidateRow(0, {compositionMatch: "different", counts: {missing: 1, extra: 0, changed: 0},
    differences: {missing: ["mods/missing.jar"], extra: [], changed: []}})]);
  assert.match(differing.form.output.innerHTML, /data-run-search-copy/);
  for (const invalid of [{searchJob: "1234567890"}, {snapshotId: hashes[1]}]) await differing.openSearchCopy(invalid);
  assert.equal(differing.modals.length, 1);
  differing.state.buildProfile = "stable";
  await differing.openSearchCopy(); assert.equal(differing.modals.length, 1);
});

test("search copy confirms a safe editable name and remains available after its source game closes", async () => {
  const h = await searchCopyHarness();
  h.state.profiles[0].name = '<img src=x onerror="bad">';
  h.state.runSnapshots.runs = [];
  await h.openSearchCopy();
  assert.equal(h.modals.at(-1).title, "Создать отдельную сборку");
  assert.match(h.modals.at(-1).html, /id="runSnapshotSearchCopyForm"/);
  assert.match(h.modals.at(-1).html, /&lt;img/);
  assert.doesNotMatch(h.modals.at(-1).html, /<img/);
  assert.equal(h.requests.length, 1, "Opening confirmation does not create anything");
  h.form.input.value = "  My independent copy  ";
  const task = h.submit();
  assert.deepEqual(h.requests[1].data, {action: "createRunSnapshotSearchCopy", searchJob: "abc1234567", snapshotId: hashes[0], name: "My independent copy"});
  await h.submit(); h.openCopy();
  assert.equal(h.requests.length, 2);
  h.ack(); await task;
  assert.equal(h.run("pendingRunSnapshotCopy.operation"), "search");
  assert.equal(h.run("pendingRunSnapshotCopy.follow"), true);
  assert.equal(h.dialog.open, true);
  assert.equal(h.form.input.disabled, true); assert.equal(h.form.submit.disabled, true);
  await h.submit(); assert.equal(h.requests.length, 2, "One accepted operation consumes this name confirmation");
});

test("search copy rejects invalid names before submitting a job", async () => {
  const h = await searchCopyHarness(); await h.openSearchCopy();
  for (const name of ["", " ", "x".repeat(49), "unsafe\nname", "unsafe\x7fname"]) {
    h.form.input.value = name; await h.submit();
    assert.equal(h.requests.length, 1);
    assert.equal(h.form.submit.disabled, false);
    assert.match(h.form.output.textContent, /от 1 до 48/);
  }
  h.form.input.value = "😀".repeat(48);
  const task = h.submit(); assert.equal(h.requests[1].data.name, "😀".repeat(48));
  h.ack(); await task;
});

test("search-copy acknowledgement is strict and an HTTP error remains safe text", async () => {
  for (const ack of [null, [], {}, {job: "def1234567"}, {job: "def1234567", copyId: searchCopyId, replayed: "false"},
    {job: "wrong", copyId: searchCopyId, replayed: false}, {job: "def1234567", copyId: "wrong", replayed: false},
    {job: "def1234567", copyId: searchCopyId, replayed: false, extra: true}]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit();
    h.requests[1].resolve(ack); await task;
    assert.equal(h.run("pendingRunSnapshotCopy"), null);
    assert.equal(h.form.submit.disabled, false);
    assert.match(h.form.output.textContent, /Не удалось начать создание/);
  }
  const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit();
  h.requests[1].reject(Error('<script>copy unavailable</script>')); await task;
  assert.equal(h.form.output.textContent, '<script>copy unavailable</script>');
  assert.equal(h.form.output.innerHTML, ""); assert.equal(h.form.submit.disabled, false);
});

test("fresh search-copy success selects the created profile once and keeps its confirmation and Friends", async () => {
  const h = await searchCopyHarness(); await h.openSearchCopy(); const form = h.form, task = h.submit();
  h.ack(); await task;
  const completion = h.completeSearchCopy();
  assert.deepEqual(h.requests[2].data, {action: "select", id: searchCopyId});
  assert.equal(h.observed.at(-1).id, "def1234567"); assert.equal(h.observed.at(-1).busy, false);
  assert.equal(h.run("selectingBuild"), true);
  await h.completeSearchCopy(); assert.equal(h.requests.length, 3);
  h.context.refreshEffect = () => {h.state.active = searchCopyId;};
  h.requests[2].resolve({ok: true}); await completion;
  assert.equal(h.run("pendingRunSnapshotCopy"), null);
  assert.equal(h.run("selectingBuild"), false);
  assert.equal(h.state.active, searchCopyId); assert.equal(h.state.profiles.length, 3);
  assert.equal(h.form, form); assert.equal(h.dialog.open, true); assert.equal(h.run("view"), "friends");
  assert.match(form.output.textContent, /Сборка создана и выбрана/);
  assert.equal(form.submit.disabled, true);
  assert.deepEqual(h.navigations, []);
  assert.deepEqual(h.requests.map(r => r.data?.action), ["findRunSnapshotCandidates", "createRunSnapshotSearchCopy", "select"]);
});

test("search-copy result cannot select a foreign profile or trust malformed job counts and bindings", async () => {
  const changes = [{kind: "run-snapshot-prepare"}, {copyOperation: "resume"}, {searchJob: "1234567890"}, {sourceSnapshotId: hashes[1]},
    {copyId: profiles[1]}, {createdProfile: profiles[1]}, {fileCount: -1}, {fileCount: 4001}, {byteCount: -1}, {byteCount: 8 * 1024 ** 3 + 1},
    {fileCount: 1.5}, {byteCount: null}];
  for (const change of changes) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
    await h.completeSearchCopy(change);
    assert.equal(h.requests.length, 2);
    assert.equal(h.state.active, profiles[0]);
    assert.match(h.form.output.textContent, /уже запрошено|Не удалось прочитать/);
  }
  const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
  await h.completeSearchCopy({}, false);
  assert.equal(h.requests.length, 2, "A deleted or absent created profile is not selected");
});

test("failed and cancelled search copies leave the selection and display only text", async () => {
  for (const change of [{ok: false}, {ok: false, cancelled: true}, {cancelled: true}]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
    await h.completeSearchCopy({...change, message: '<img src=x onerror="bad">'}, false);
    assert.equal(h.requests.length, 2); assert.equal(h.state.active, profiles[0]);
    assert.equal(h.form.output.innerHTML, ""); assert.equal(h.form.output.textContent, '<img src=x onerror="bad">');
    assert.equal(h.form.submit.disabled, true, "An accepted search cannot allocate another copy after failure");
  }
});

test("search-copy cancellation before its acknowledgement or after publication prevents selection", async () => {
  for (const timing of ["before-ack", "after-ack", "terminal-cancel-requested"]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit();
    if (timing === "before-ack") h.run("cancelRunSnapshotSearchCopyIntent('def1234567')");
    h.ack(); await task;
    if (timing === "after-ack") h.run("cancelRunSnapshotSearchCopyIntent('def1234567')");
    await h.completeSearchCopy(timing === "terminal-cancel-requested" ? {cancelRequested: true} : {});
    assert.equal(h.requests.length, 2); assert.equal(h.state.active, profiles[0]);
    assert.match(h.form.output.textContent, /Текущий выбор сборки сохранён/);
  }
  const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
  const intent = h.run("buildSelectionIntent"); h.run("cancelRunSnapshotSearchCopyIntent('1234567890')");
  assert.equal(h.run("buildSelectionIntent"), intent, "Cancelling a different copy cannot invalidate this selection");
});

test("search-copy completion preserves newer dialog, navigation, profile and selection intent", async () => {
  for (const timing of ["before-ack", "after-ack"]) for (const change of ["closed", "replaced", "navigation", "active", "aba", "capability"]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit();
    const alter = () => {
      if (change === "closed") h.dialog.open = false;
      if (change === "replaced") h.replace();
      if (change === "navigation") h.run("navigationRequest++; view = 'settings'");
      if (change === "active") h.state.active = profiles[1];
      if (change === "aba") h.run("buildSelectionIntent += 2");
      if (change === "capability") h.state.runSnapshots.candidateCopy = "future";
    };
    if (timing === "before-ack") alter(); h.ack(); await task;
    if (timing === "after-ack") alter(); await h.completeSearchCopy();
    assert.equal(h.requests.length, 2, timing + " / " + change);
    assert.deepEqual(h.navigations, []);
  }
});

test("a newer ordinary selection still awaiting its reply prevents selection of the search copy", async () => {
  const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
  const selection = h.selectHome(profiles[1]); await flush();
  await h.completeSearchCopy();
  assert.equal(h.requests.length, 3);
  h.context.refreshEffect = () => {h.state.active = profiles[1];}; h.requests[2].resolve({ok: true}); await selection;
  assert.equal(h.state.active, profiles[1]); assert.equal(h.run("selectingBuild"), false);
});

test("a lost acknowledgement can replay the same copy without selecting, navigating or replacing a job", async () => {
  const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit();
  h.requests[1].reject(Error("Lost acknowledgement")); await task;
  assert.equal(h.form.submit.disabled, false);
  h.state.profiles.push({id: searchCopyId, name: "Already created", version: "1.20.1", loader: "fabric"});
  const generation = h.run("acceptedJobGeneration"), previousJob = h.run("lastJob");
  const retry = h.submit(); h.ack({replayed: true}); await retry;
  assert.equal(h.run("acceptedJobGeneration"), generation); assert.equal(h.run("lastJob"), previousJob);
  assert.equal(h.run("pendingRunSnapshotCopy"), null);
  assert.equal(h.requests.length, 3); assert.equal(h.state.profiles.length, 3);
  assert.deepEqual(h.requests[1].data, h.requests[2].data);
  assert.equal(h.state.active, profiles[0]); assert.deepEqual(h.navigations, []);
  assert.equal(h.form.submit.disabled, true); assert.match(h.form.output.textContent, /уже запрошено/);
});

test("a superseded fresh or replayed copy acknowledgement cannot reclaim a newer job", async () => {
  for (const replayed of [false, true]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit();
    h.run("acceptedJobGeneration++; lastJob = 'fed1234567'; state.job = {id: 'fed1234567', busy: true, kind: 'other'}");
    const generation = h.run("acceptedJobGeneration"); h.ack({replayed}); await task;
    assert.equal(h.run("acceptedJobGeneration"), generation); assert.equal(h.run("lastJob"), "fed1234567");
    assert.equal(h.run("pendingRunSnapshotCopy"), null);
    assert.equal(h.requests.length, 2); assert.equal(h.form.submit.disabled, true);
    assert.match(h.form.output.textContent, /уже запрошено/);
  }
});

test("observing a different job releases a search-copy follow-up without changing another dialog", async () => {
  for (const replace of [false, true]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const form = h.form, task = h.submit(); h.ack(); await task;
    if (replace) h.replace();
    h.run("observeProgress({id: 'fed1234567', busy: true, kind: 'other'})"); await flush();
    assert.equal(h.run("pendingRunSnapshotCopy"), null); assert.equal(h.requests.length, 2);
    if (!replace) assert.match(form.output.textContent, /уже запрошено/);
    assert.deepEqual(h.navigations, []);
  }
});

test("search-copy selection refresh retries never resend the accepted ordinary select", async () => {
  const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
  const completion = h.completeSearchCopy();
  h.context.refreshFailure = Error("State unavailable"); h.requests[2].resolve({ok: true});
  await assert.rejects(completion, /State unavailable/);
  assert.equal(h.run("pendingRunSnapshotCopy.selected"), true);
  assert.equal(h.run("pendingRunSnapshotCopy.finishing"), false);
  h.context.refreshFailure = null; h.context.refreshEffect = () => {h.state.active = searchCopyId;};
  await h.completeSearchCopy();
  assert.equal(h.requests.length, 3); assert.equal(h.state.active, searchCopyId);
  assert.equal(h.run("pendingRunSnapshotCopy"), null); assert.equal(h.refreshes, 2);
});

test("search-copy select failure is not retried and a replacement dialog survives an accepted choice", async () => {
  for (const fails of [false, true]) {
    const h = await searchCopyHarness(); await h.openSearchCopy(); const task = h.submit(); h.ack(); await task;
    const completion = h.completeSearchCopy();
    if (fails) h.requests[2].reject(Error("Select failed"));
    else { h.replace(); h.context.refreshEffect = () => {h.state.active = searchCopyId;}; h.requests[2].resolve({ok: true}); }
    await completion; await h.completeSearchCopy();
    assert.equal(h.requests.length, 3); assert.equal(h.run("selectingBuild"), false);
    assert.equal(h.run("pendingRunSnapshotCopy"), null); assert.deepEqual(h.navigations, []);
    if (fails) assert.equal(h.form.output.textContent, "Select failed"); else assert.equal(h.dialog.open, true);
  }
});

test("an instantly completed search copy survives the real poll refresh retry and selects only once", async () => {
  const h = await searchCopyHarness(); await h.openSearchCopy();
  h.run("tick = productionTick"); h.context.refreshFailure = Error("Full state unavailable");
  const submission = h.submit(); h.ack(); await flush();
  assert.equal(h.requests[2].url, "/api/job");
  h.requests[2].resolve(searchCopyJob()); await submission;
  assert.equal(h.run("pendingRunSnapshotCopy.copyId"), searchCopyId);
  assert.equal(h.form.submit.disabled, true);
  assert.equal(h.requests.length, 3);
  h.context.refreshFailure = null;
  h.context.refreshEffect = () => {
    if (!h.state.profiles.some(p => p.id === searchCopyId))
      h.state.profiles.push({id: searchCopyId, name: "Created copy", version: "1.20.1", loader: "fabric"});
  };
  const retry = h.run("tick()"); h.requests[3].resolve(searchCopyJob()); await flush();
  assert.deepEqual(h.requests[4].data, {action: "select", id: searchCopyId});
  h.context.refreshEffect = () => {h.state.active = searchCopyId;}; h.requests[4].resolve({ok: true}); await retry;
  assert.equal(h.run("pendingRunSnapshotCopy"), null); assert.equal(h.state.active, searchCopyId);
  assert.match(h.form.output.textContent, /Сборка создана и выбрана/);
  const again = h.run("tick()"); h.requests[5].resolve(searchCopyJob()); await again;
  assert.equal(h.requests.filter(r => r.data?.action === "select").length, 1);
  assert.equal(h.form.submit.disabled, true); assert.equal(h.dialog.open, true);
});

// M2g consent is a per-operation choice, never an implicit global setting.
test("catalog choice is capability gated and unchecked in both copy forms", async () => {
  for (const search of [false, true]) for (const capability of [undefined, "future", "modrinth-selected-inputs-v1"]) {
    const h = search ? await searchCopyHarness() : copyHarness();
    h.state.runSnapshots.catalogCopy = capability;
    if (search) await h.openSearchCopy(); else h.openCopy();
    assert.equal(Boolean(h.form.catalog), capability === "modrinth-selected-inputs-v1");
    if (h.form.catalog) {
      assert.equal(h.form.catalog.checked, false);
      assert.match(h.modals.at(-1).html, /Скачать недостающие моды с Modrinth/);
      assert.match(h.modals.at(-1).html, /только контрольные суммы недостающих модов/);
      assert.doesNotMatch(h.modals.at(-1).html, /type="checkbox" checked/);
    }
    h.state.buildProfile = "stable";
    assert.equal(h.run("runSnapshotCatalogChoice()"), "");
  }
});

test("copy requests include true catalog consent only after a checked choice", async () => {
  for (const search of [false, true]) for (const checked of [false, true]) {
    const h = search ? await searchCopyHarness() : copyHarness();
    h.state.runSnapshots.catalogCopy = "modrinth-selected-inputs-v1";
    if (search) await h.openSearchCopy(); else h.openCopy();
    h.form.catalog.checked = checked;
    const task = h.submit(), request = h.requests.at(-1);
    assert.equal(h.form.catalog.disabled, true);
    assert.equal(Object.hasOwn(request.data, "allowCatalog"), checked);
    if (checked) assert.equal(request.data.allowCatalog, true);
    request.reject(Error("Temporarily unavailable")); await task;
    assert.equal(h.form.catalog.disabled, false);
    assert.equal(h.form.catalog.checked, checked);
    assert.equal(h.form.output.textContent, "Temporarily unavailable");
  }
});

test("a revoked catalog capability rejects checked intent before any copy request", async () => {
  for (const search of [false, true]) {
    const h = search ? await searchCopyHarness() : copyHarness();
    h.state.runSnapshots.catalogCopy = "modrinth-selected-inputs-v1";
    if (search) await h.openSearchCopy(); else h.openCopy();
    h.form.catalog.checked = true;
    h.state.runSnapshots.catalogCopy = "future";
    const before = h.requests.length; await h.submit();
    assert.equal(h.requests.length, before);
    assert.match(h.form.output.textContent, /Modrinth недоступна/);
  }
});

test("accepted catalog search freezes consent and presents all four verified source counts", async () => {
  const h = await searchCopyHarness(); h.state.runSnapshots.catalogCopy = "modrinth-selected-inputs-v1";
  await h.openSearchCopy(); h.form.catalog.checked = true;
  const task = h.submit(); h.ack(); await task;
  assert.equal(h.form.catalog.disabled, true);
  const completion = h.completeSearchCopy({fileCount: 4, inputSources: {
    format: "BlockHarborCopyInputs/2", cacheFiles: 1, localFiles: 1, catalogFiles: 1, existingFiles: 1}});
  h.context.refreshEffect = () => {h.state.active = searchCopyId;};
  h.requests[2].resolve({ok: true}); await completion;
  assert.match(h.form.output.textContent, /из Modrinth — 1/);
  assert.match(h.form.output.textContent, /уже готовые — 1/);
  assert.equal(h.form.output.innerHTML, "");
  assert.equal(h.form.catalog.disabled, true);
  assert.deepEqual(h.requests.map(r => r.data?.action), ["findRunSnapshotCandidates", "createRunSnapshotSearchCopy", "select"]);
});

test("late catalog consent or capability changes cannot select a search copy", async () => {
  for (const timing of ["before-ack", "after-ack"]) for (const change of ["consent", "capability"]) {
    const h = await searchCopyHarness(); h.state.runSnapshots.catalogCopy = "modrinth-selected-inputs-v1";
    await h.openSearchCopy(); h.form.catalog.checked = true;
    const task = h.submit();
    const alter = () => {
      if (change === "consent") h.form.catalog.checked = false;
      else h.state.runSnapshots.catalogCopy = "future";
    };
    if (timing === "before-ack") alter(); h.ack(); await task;
    if (timing === "after-ack") alter(); await h.completeSearchCopy();
    assert.equal(h.requests.length, 2, timing + "/" + change);
    assert.equal(h.state.active, profiles[0]); assert.deepEqual(h.navigations, []);
  }
});

test("catalog counts require strict v2 schema, capability and matching total", () => {
  const h = copyHarness(); h.state.runSnapshots.catalogCopy = "modrinth-selected-inputs-v1";
  const original = {format: "BlockHarborCopyInputs/2", cacheFiles: 1, localFiles: 1, catalogFiles: 1, existingFiles: 0};
  h.context.counted = searchCopyJob({inputSources: original});
  assert.match(h.run("runSnapshotCopySourcesText(counted)"), /из Modrinth — 1/);
  for (const change of [{catalogFiles: "1"}, {catalogFiles: true}, {catalogFiles: -1}, {catalogFiles: 0.5},
    {catalogFiles: 4001}, {catalogFiles: 0}, {url: "https://private.invalid"}, {format: "BlockHarborCopyInputs/1"}]) {
    h.context.counted.inputSources = {...original, ...change};
    assert.equal(h.run("runSnapshotCopySourcesText(counted)"), "");
  }
  h.context.counted.inputSources = {...original}; delete h.context.counted.inputSources.catalogFiles;
  assert.equal(h.run("runSnapshotCopySourcesText(counted)"), "");
  h.context.counted.inputSources = original; h.state.runSnapshots.catalogCopy = "future";
  assert.equal(h.run("runSnapshotCopySourcesText(counted)"), "");
});

test("lost catalog acknowledgement retries the identical explicit mode", async () => {
  const h = await searchCopyHarness(); h.state.runSnapshots.catalogCopy = "modrinth-selected-inputs-v1";
  await h.openSearchCopy(); h.form.catalog.checked = true;
  const task = h.submit(); h.requests[1].reject(Error("Lost acknowledgement")); await task;
  assert.equal(h.form.catalog.checked, true); assert.equal(h.form.catalog.disabled, false);
  const retry = h.submit(); h.ack({replayed: true}); await retry;
  assert.deepEqual(h.requests[1].data, h.requests[2].data);
  assert.equal(h.form.catalog.disabled, true); assert.equal(h.state.active, profiles[0]);
  assert.deepEqual(h.navigations, []);
});
function sharedValue(changes = {}) {
  return {format: "BlockHarborSharedInputs/1", profileId: profiles[0], name: "Build A", revision: hashes[0],
    selected: [], files: [{path: "config/example.toml", kind: "config", size: 37},
      {path: "kubejs/server_scripts/recipes.js", kind: "script", size: 84}], truncated: false, ...changes};
}
async function sharedHarness(value = sharedValue(), {datapacks = value.format === "BlockHarborSharedInputs/2"} = {}) {
  const h = copyHarness();
  h.state.runSnapshots.sharedInputs = "explicit-shared-inputs-v1";
  if (datapacks) h.state.runSnapshots.sharedDatapacks = "explicit-global-datapack-zips-v1";
  const opening = h.run("showRunSharedInputs()");
  assert.deepEqual(h.requests[0].data, {action: "getRunSharedInputs", profileId: profiles[0]});
  h.requests[0].resolve(value);
  await opening;
  return h;
}
function sharedChoose(h, paths) {
  for (const input of h.form.choices) input.checked = paths.includes(input.value);
  h.form.listeners.change();
}

test("shared input editor is Development-only, capability gated and never scans during rendering", () => {
  const h = copyHarness();
  assert.doesNotMatch(h.run("runSnapshotsPanel()"), /runSharedInputsUI/);
  h.state.runSnapshots.sharedInputs = "explicit-shared-inputs-v1";
  assert.match(h.run("runSnapshotsPanel()"), /runSharedInputsUI/);
  assert.equal(h.requests.length, 0);
  h.state.buildProfile = "stable";
  assert.equal(h.run("runSnapshotsPanel()"), "");
  h.run("showRunSharedInputs()");
  assert.equal(h.requests.length, 0);
});

test("shared input save binds exact profile, revision and explicit paths without navigation or game", async () => {
  const h = await sharedHarness(), form = h.form;
  assert.equal(form.choices.every(input => !input.checked), true);
  assert.match(h.modals[0].html, /со следующего запуска; текущие снимки не меняются/);
  sharedChoose(h, ["kubejs/server_scripts/recipes.js"]);
  const saving = h.submit();
  await h.submit();
  assert.equal(h.requests.length, 2);
  assert.deepEqual(h.requests[1].data, {action: "saveRunSharedInputs", profileId: profiles[0],
    revision: hashes[0], paths: ["kubejs/server_scripts/recipes.js"]});
  assert.equal(form.choices.every(input => input.disabled), true);
  assert.equal(form.reload.disabled, true);
  h.requests[1].resolve(sharedValue({selected: ["kubejs/server_scripts/recipes.js"], revision: hashes[1]}));
  await saving;
  assert.match(form.output.textContent, /Выбор сохранён/);
  assert.equal(form.choices.find(input => input.checked).value, "kubejs/server_scripts/recipes.js");
  assert.equal(form.submit.disabled, false);
  assert.equal(h.state.active, profiles[0]);
  assert.equal(h.refreshes, 0);
  assert.deepEqual(h.navigations, []);
  assert.deepEqual(h.remembered, []);
  assert.equal(h.dialog.open, true);
});

test("missing selected file stays visible and selected until explicitly removed", async () => {
  const missing = "scripts/missing.zs", h = await sharedHarness(sharedValue({selected: [missing], truncated: true}));
  assert.match(h.form.list.innerHTML, /Файл сейчас недоступен/);
  assert.match(h.form.list.innerHTML, /доступная часть списка/);
  assert.equal(h.form.choices.find(input => input.value === missing).checked, true);
  assert.equal(h.form.submit.disabled, true);
  await h.submit(); assert.equal(h.requests.length, 1);
  sharedChoose(h, []);
  assert.equal(h.form.submit.disabled, false);
  const saving = h.submit();
  assert.deepEqual(h.requests[1].data.paths, []);
  h.requests[1].resolve(sharedValue({revision: hashes[1]})); await saving;
});

test("stale selection save leaves local choices and requires an explicit reload", async () => {
  const h = await sharedHarness();
  sharedChoose(h, ["config/example.toml"]);
  const saving = h.submit();
  h.requests[1].reject(Error("Список изменился. Обнови список.")); await saving;
  assert.equal(h.form.choices.find(input => input.checked).value, "config/example.toml");
  assert.match(h.form.output.textContent, /Список изменился/);
  assert.equal(h.requests.length, 2);
  const reloading = h.form.reload.listeners.click();
  assert.deepEqual(h.requests[2].data, {action: "getRunSharedInputs", profileId: profiles[0]});
  h.requests[2].resolve(sharedValue({selected: ["kubejs/server_scripts/recipes.js"], revision: hashes[2]}));
  await reloading;
  assert.equal(h.form.choices.find(input => input.checked).value, "kubejs/server_scripts/recipes.js");
});

test("closing the shared file editor without saving never writes a selection", async () => {
  const h = await sharedHarness();
  sharedChoose(h, ["config/example.toml"]);
  h.dialog.close();
  await h.submit();
  assert.equal(h.requests.length, 1);
  assert.equal(h.state.active, profiles[0]);
});

test("late inventory never populates a replaced dialog or a changed profile", async () => {
  for (const change of ["replace", "profile", "navigation", "capability", "selection"]) {
    const h = copyHarness(); h.state.runSnapshots.sharedInputs = "explicit-shared-inputs-v1";
    const opening = h.run("showRunSharedInputs()"), form = h.form;
    if (change === "replace") h.replace();
    if (change === "profile") h.state.active = profiles[1];
    if (change === "navigation") h.run("navigationRequest++");
    if (change === "selection") h.run("buildSelectionIntent++");
    if (change === "capability") h.state.runSnapshots.sharedInputs = "future";
    h.requests[0].resolve(sharedValue()); await opening;
    assert.equal(form.list.innerHTML, "", change);
    assert.equal(h.requests.length, 1);
  }
});

test("late successful save preserves newer dialogs, selection and navigation", async () => {
  for (const change of ["replace", "profile", "navigation", "close", "selection"]) {
    const h = await sharedHarness(), form = h.form;
    sharedChoose(h, ["config/example.toml"]);
    const saving = h.submit();
    if (change === "replace") h.replace();
    if (change === "profile") h.state.active = profiles[1];
    if (change === "navigation") h.run("navigationRequest++");
    if (change === "selection") h.run("buildSelectionIntent++");
    if (change === "close") h.dialog.close();
    h.requests[1].resolve(sharedValue({selected: ["config/example.toml"], revision: hashes[1]}));
    await saving;
    assert.doesNotMatch(form.output.textContent, /Выбор сохранён/, change);
    assert.equal(h.refreshes, 0);
    assert.deepEqual(h.navigations, []);
    assert.equal(h.run("runSharedInputsSubmission"), false);
  }
});

test("malformed inventory and mismatched acknowledgement grant no positive state", async () => {
  for (const changes of [
    {profileId: profiles[1]}, {revision: "x"}, {files: [{path: "config/../secret", kind: "config", size: 1}]},
    {files: [{path: "config/x", kind: "script", size: 1}]}, {files: [{path: "config/x", kind: "config", size: 4194305}]},
    {files: [{path: "config/x", kind: "config", size: 1, url: "https://invalid"}]},
    {selected: ["config/x", "config/x"]}, {selected: ["saves/world/level.dat"]}, {truncated: 1}, {unexpected: true},
  ]) {
    const h = await sharedHarness(sharedValue(changes));
    assert.match(h.form.output.textContent, /Не удалось прочитать список/);
    assert.equal(h.form.submit.disabled, true);
  }
  const h = await sharedHarness();
  sharedChoose(h, ["config/example.toml"]);
  const saving = h.submit();
  h.requests[1].resolve(sharedValue({selected: ["kubejs/server_scripts/recipes.js"], revision: hashes[1]})); await saving;
  assert.match(h.form.output.textContent, /Не удалось подтвердить/);
  assert.equal(h.form.choices.find(input => input.checked).value, "config/example.toml");
});

test("shared input form escapes file labels and rejects selection count and byte overflow", async () => {
  const malicious = "config/<img src=x onerror=bad>.toml";
  const h = await sharedHarness(sharedValue({files: [{path: malicious, kind: "config", size: 0}]}));
  assert.match(h.form.list.innerHTML, /&lt;img/);
  assert.doesNotMatch(h.form.list.innerHTML, /<img|<script/);
  const files = Array.from({length: 129}, (_, index) => ({path: "scripts/file" + index + ".js", kind: "script", size: 1}));
  const many = await sharedHarness(sharedValue({files}));
  sharedChoose(many, files.map(file => file.path));
  assert.equal(many.form.submit.disabled, true);
  await many.submit(); assert.equal(many.requests.length, 1);
  const large = files.slice(0, 9).map(file => ({...file, size: 4 * 1024 ** 2}));
  const huge = await sharedHarness(sharedValue({files: large}));
  sharedChoose(huge, large.map(file => file.path));
  assert.equal(huge.form.submit.disabled, true);
  await huge.submit(); assert.equal(huge.requests.length, 1);
});

test("shared choice save stops when another operation becomes busy", async () => {
  const h = await sharedHarness();
  sharedChoose(h, ["config/example.toml"]);
  h.state.job.busy = true;
  await h.submit();
  assert.equal(h.requests.length, 1);
});

test("shared input dialog and selection outcome are translated in all supported locales", async () => {
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const h = await sharedHarness(sharedValue({truncated: true}));
      const content = h.modals[0].html + h.form.list.innerHTML + h.form.count.textContent;
      if (code !== "ru") assert.doesNotMatch(content, /[А-Яа-яЁё]/, code);
      sharedChoose(h, ["config/example.toml"]);
      const saving = h.submit();
      h.requests[1].resolve(sharedValue({selected: ["config/example.toml"], revision: hashes[1]}));
      await saving;
      if (code !== "ru") assert.doesNotMatch(h.form.output.textContent, /[А-Яа-яЁё]/, code);
    }
  } finally { i18n.setLanguage("ru"); }
});


function sharedDatapackValue(changes = {}) {
  return sharedValue({format: "BlockHarborSharedInputs/2", files: [
    {path: "config/example.toml", kind: "config", size: 37},
    {path: "scripts/start.zs", kind: "script", size: 84},
    {path: "config/paxi/datapacks/recipes & loot.zip", kind: "datapack", size: 64 * 1024 ** 2},
    {path: "datapacks/terrain.zip", kind: "datapack", size: 8 * 1024 ** 2},
  ], ...changes});
}

test("global datapack inventory requires its exact capability and keeps legacy config snapshots readable", async () => {
  for (const capability of [undefined, "future"]) {
    const h = await sharedHarness(sharedDatapackValue(), {datapacks: false});
    h.state.runSnapshots.sharedDatapacks = capability;
    h.context.receipt = sharedDatapackValue();
    assert.equal(h.run("runSharedInputsValue(receipt, state.active)"), null);
    assert.equal(h.form.submit.disabled, true);
  }
  const h = await sharedHarness(sharedDatapackValue());
  assert.equal(h.form.choices.length, 4);
  assert.match(h.form.list.innerHTML, /Датапак ZIP/);
  assert.match(h.form.list.innerHTML, /recipes &amp; loot\.zip/);
  assert.match(h.modals[0].html, /Архивы сохраняются целиком/);
  assert.match(h.modals[0].html, /Выбор ZIP не устанавливает Paxi/);
  assert.match(h.modals[0].html, /со следующего запуска/);
  const legacy = sharedValue({files: [{path: "config/paxi/datapacks/old.zip", kind: "config", size: 4 * 1024 ** 2}]});
  const old = await sharedHarness(legacy, {datapacks: true});
  assert.match(old.form.list.innerHTML, /Настройки/);
  assert.doesNotMatch(old.form.list.innerHTML, /Датапак ZIP/);
  assert.equal(old.form.submit.disabled, false);
  assert.deepEqual(h.requests.map(request => request.data.action), ["getRunSharedInputs"]);
});

test("global datapack rows reject unsupported paths, wrong kinds and extra private fields", async () => {
  const invalid = [
    {path: "datapacks/pack.ZIP", kind: "datapack", size: 1},
    {path: "datapacks/pack.zip.disabled", kind: "datapack", size: 1},
    {path: "datapacks/sub/pack.zip", kind: "datapack", size: 1},
    {path: "datapacks/../pack.zip", kind: "datapack", size: 1},
    {path: "datapacks/.hidden.zip", kind: "datapack", size: 1},
    {path: "datapacks/NUL.zip", kind: "datapack", size: 1},
    {path: "datapacks/pack:stream.zip", kind: "datapack", size: 1},
    {path: "saves/Home/datapacks/pack.zip", kind: "datapack", size: 1},
    {path: "config/paxi/datapacks/pack.zip", kind: "config", size: 1},
    {path: "config/paxi/datapacks/pack.ZIP", kind: "config", size: 1},
    {path: "config/paxi/datapacks/pack.zip.disabled", kind: "config", size: 1},
    {path: "config/paxi/datapacks/loose/pack.mcmeta", kind: "config", size: 1},
    {path: "config/paxi/datapacks/pack.zip.disabled", kind: null, size: 1},
    {path: "config/example.toml", kind: "datapack", size: 1},
    {path: "datapacks/pack.zip", kind: "datapack", size: 1, nonce: "private"},
    {path: "datapacks/pack.zip", kind: "future", size: 1},
  ];
  for (const file of invalid) {
    const h = await sharedHarness(sharedDatapackValue({files: [file]}));
    assert.match(h.form.output.textContent, /Не удалось прочитать список/, JSON.stringify(file));
    assert.equal(h.form.submit.disabled, true);
  }
  for (const change of [{sourcePath: "C:/private"}, {format: "BlockHarborSharedInputs/3"},
    {selected: ["datapacks/nested/pack.zip"]}, {selected: ["datapacks/pack.zip.disabled"]}]) {
    const h = await sharedHarness(sharedDatapackValue(change));
    assert.equal(h.form.submit.disabled, true, JSON.stringify(change));
  }
});

test("datapack inventory enforces separate single-file limits without widening raw or legacy files", async () => {
  const variants = [
    sharedDatapackValue({files: [{path: "datapacks/pack.zip", kind: "datapack", size: 64 * 1024 ** 2 + 1}]}),
    sharedDatapackValue({files: [{path: "config/raw.toml", kind: "config", size: 4 * 1024 ** 2 + 1}]}),
    sharedDatapackValue({files: [{path: "scripts/start.js", kind: "script", size: 4 * 1024 ** 2 + 1}]}),
    sharedValue({files: [{path: "config/paxi/datapacks/pack.zip", kind: "config", size: 4 * 1024 ** 2 + 1}]}),
    sharedDatapackValue({files: [{path: "datapacks/pack.zip", kind: "datapack", size: true}]}),
  ];
  for (const value of variants) {
    const h = await sharedHarness(value);
    assert.equal(h.form.submit.disabled, true);
    assert.equal(h.form.choices.length, 0);
  }
});

test("raw and datapack selection budgets remain independent at their exact limits", async () => {
  const raw = Array.from({length: 8}, (_, i) => ({path: "config/raw" + i + ".toml", kind: "config", size: 4 * 1024 ** 2}));
  const packs = Array.from({length: 4}, (_, i) => ({path: "datapacks/pack" + i + ".zip", kind: "datapack", size: 64 * 1024 ** 2}));
  const extraRaw = {path: "scripts/one.js", kind: "script", size: 1};
  const extraPack = {path: "datapacks/one.zip", kind: "datapack", size: 1};
  const value = sharedDatapackValue({files: [...raw, ...packs, extraRaw, extraPack]});
  const h = await sharedHarness(value), exact = [...raw, ...packs].map(file => file.path);
  sharedChoose(h, exact);
  assert.equal(h.form.submit.disabled, false);
  assert.match(h.form.count.textContent, /Настройки и скрипты:.*32 МиБ/);
  assert.match(h.form.count.textContent, /Датапаки: 4 из 32/);
  for (const extra of [extraRaw, extraPack]) {
    sharedChoose(h, [...exact, extra.path]);
    assert.equal(h.form.submit.disabled, true, extra.path);
    await h.submit();
    assert.equal(h.requests.length, 1);
  }
  sharedChoose(h, packs.map(file => file.path));
  assert.equal(h.form.submit.disabled, false, "The raw 32 MiB limit must not reject 256 MiB of explicitly selected ZIPs");
});

test("datapack count and combined file count each block over-selection", async () => {
  const packs = Array.from({length: 33}, (_, i) => ({path: "datapacks/pack" + i + ".zip", kind: "datapack", size: 1}));
  const raw = Array.from({length: 97}, (_, i) => ({path: "config/raw" + i + ".toml", kind: "config", size: 1}));
  const h = await sharedHarness(sharedDatapackValue({files: [...packs, ...raw]}));
  sharedChoose(h, [...packs.slice(0, 32), ...raw.slice(0, 96)].map(file => file.path));
  assert.equal(h.form.submit.disabled, false);
  for (const rows of [packs, [...packs.slice(0, 32), ...raw]]) {
    sharedChoose(h, rows.map(file => file.path));
    assert.equal(h.form.submit.disabled, true);
    await h.submit();
    assert.equal(h.requests.length, 1);
  }
});

test("missing ZIP and legacy loose or disabled pack selections remain removable rather than disappearing", async () => {
  const missing = ["datapacks/missing.zip", "config/paxi/datapacks/old.zip.disabled",
    "config/paxi/datapacks/loose/data/example/functions/test.mcfunction"];
  const value = sharedDatapackValue({selected: missing, truncated: true}), h = await sharedHarness(value);
  for (const path of missing) assert.equal(h.form.choices.find(input => input.value === path).checked, true);
  assert.equal(h.form.submit.disabled, true);
  assert.equal((h.form.list.innerHTML.match(/Файл сейчас недоступен/g) || []).length, 3);
  sharedChoose(h, ["datapacks/terrain.zip"]);
  assert.equal(h.form.submit.disabled, false);
  const saving = h.submit();
  h.requests[1].resolve(sharedDatapackValue({selected: ["datapacks/terrain.zip"], revision: hashes[1]}));
  await saving;
  assert.match(h.form.output.textContent, /Выбор сохранён/);
  assert.deepEqual(h.requests[1].data.paths, ["datapacks/terrain.zip"]);
});

test("saving whole ZIP choices sends only explicit paths and keeps the selected profile and game untouched", async () => {
  const value = sharedDatapackValue(), h = await sharedHarness(value);
  const paths = ["config/paxi/datapacks/recipes & loot.zip", "datapacks/terrain.zip", "scripts/start.zs"];
  sharedChoose(h, paths);
  const saving = h.submit();
  await h.submit();
  assert.equal(h.requests.length, 2);
  assert.deepEqual(h.requests[1].data, {action: "saveRunSharedInputs", profileId: profiles[0],
    revision: hashes[0], paths});
  h.requests[1].resolve(sharedDatapackValue({selected: paths, revision: hashes[1]}));
  await saving;
  assert.match(h.form.output.textContent, /Выбор сохранён/);
  assert.equal(h.state.active, profiles[0]);
  assert.deepEqual(h.navigations, []);
  assert.equal(h.refreshes, 0);
  assert.deepEqual(h.requests.map(request => request.data.action), ["getRunSharedInputs", "saveRunSharedInputs"]);
});

test("a downgraded ZIP save acknowledgement cannot claim that the new selection was saved", async () => {
  const path = "config/paxi/datapacks/legacy.zip";
  const h = await sharedHarness(sharedDatapackValue({files: [{path, kind: "datapack", size: 1}]}));
  sharedChoose(h, [path]);
  const saving = h.submit();
  h.requests[1].resolve(sharedValue({files: [{path, kind: "config", size: 1}], selected: [path], revision: hashes[1]}));
  await saving;
  assert.match(h.form.output.textContent, /Не удалось подтвердить/);
  assert.equal(h.form.choices.find(input => input.value === path).checked, true);
  assert.doesNotMatch(h.form.output.textContent, /Выбор сохранён/);
});

test("losing the datapack capability invalidates an in-flight inventory or save", async () => {
  const loading = copyHarness();
  loading.state.runSnapshots.sharedInputs = "explicit-shared-inputs-v1";
  loading.state.runSnapshots.sharedDatapacks = "explicit-global-datapack-zips-v1";
  const opening = loading.run("showRunSharedInputs()");
  delete loading.state.runSnapshots.sharedDatapacks;
  loading.requests[0].resolve(sharedDatapackValue());
  await opening;
  assert.equal(loading.form.list.innerHTML, "");
  const saving = await sharedHarness(sharedDatapackValue());
  sharedChoose(saving, ["datapacks/terrain.zip"]);
  const pending = saving.submit();
  saving.state.runSnapshots.sharedDatapacks = "future";
  saving.requests[1].resolve(sharedDatapackValue({selected: ["datapacks/terrain.zip"], revision: hashes[1]}));
  await pending;
  assert.doesNotMatch(saving.form.output.textContent, /Выбор сохранён/);
  assert.equal(saving.run("runSharedInputsSubmission"), false);
});

test("candidate differences accept only a strict root ZIP path when datapack support is advertised", () => {
  const h = candidatesHarness();
  const report = path => candidateReport([candidateRow(0, {compositionMatch: "different",
    counts: {missing: 1, extra: 0, changed: 0}, differences: {missing: [path], extra: [], changed: []},
    reasons: ["files-missing"]})]);
  assert.throws(() => h.render(report("datapacks/recipes & loot.zip")));
  h.state.runSnapshots.sharedInputs = "explicit-shared-inputs-v1";
  h.state.runSnapshots.sharedDatapacks = "explicit-global-datapack-zips-v1";
  assert.match(h.render(report("datapacks/recipes & loot.zip")), /datapacks\/recipes &amp; loot\.zip/);
  for (const path of ["datapacks/pack.ZIP", "datapacks/pack.zip.disabled", "datapacks/loose/pack.zip",
    "datapacks/../pack.zip", "datapacks/NUL.zip", "saves/Home/datapacks/pack.zip", "datapacks/a:stream.zip"]) {
    assert.throws(() => h.render(report(path)), path);
  }
  assert.deepEqual(h.requests, []);
});

test("all datapack explanations, labels and budget counters are translated in every supported locale", async () => {
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const h = await sharedHarness(sharedDatapackValue());
      sharedChoose(h, ["datapacks/terrain.zip", "config/example.toml"]);
      const content = h.modals[0].html + h.form.list.innerHTML + h.form.count.textContent;
      assert.doesNotMatch(content, /\{(?:count|rawSize|packs|packSize)\}/, code);
      if (code !== "ru") assert.doesNotMatch(content, /[А-Яа-яЁё]/, code);
      h.context.emptyPackInventory = sharedDatapackValue({files: []});
      const empty = h.run("runSharedInputsMarkup(emptyPackInventory)");
      if (code !== "ru") assert.doesNotMatch(empty, /[А-Яа-яЁё]/, code);
    }
  } finally { i18n.setLanguage("ru"); }
});


const guestId = '7'.repeat(32);
function guestItem(changes = {}) {
  return {operationId: guestId, profileId: profiles[1], name: 'Guest instance', sourceSnapshotId: hashes[0],
    runtime: {minecraft: '1.21.1', loader: 'neoforge', loaderVersion: '21.1.267', installedId: 'neoforge-21.1.267'},
    mode: 'copy', stage: 'preparing', status: 'pending', canResume: true, canCancel: true, canLaunch: false,
    allowCatalog: false, message: '', ...changes};
}
function guestHarness(items = [guestItem()]) {
  const h = copyHarness();
  h.state.runSnapshots.guestPreparation = 'durable-local-v1';
  h.state.runSnapshots.candidates = 'local-profiles-v1';
  h.state.runSnapshots.candidateCopy = 'search-bound-local-v1';
  h.state.runSnapshots.candidateSelection = 'rechecked-local-v1';
  h.state.runGuestPreparations = {format: 'BlockHarborGuestPreparations/1', busy: false, items};
  h.guestHost = outputNode();
  const query = h.context.document.querySelector;
  h.context.document.querySelector = selector => selector === '[data-run-guest-preparations-root]' ? h.guestHost : query(selector);
  h.context.fixtureGuestId = guestId;
  h.resume = () => h.run('resumeRunGuestPreparation(fixtureGuestId)');
  h.cancel = () => h.run('cancelRunGuestPreparation(fixtureGuestId)');
  h.use = play => h.run('useRunGuestPreparation(fixtureGuestId, ' + Boolean(play) + ')');
  h.openGuestCopy = () => h.run("showRunGuestCopy('abc1234567', '" + hashes[0] + "', state.runSnapshots.runs[0])");
  return h;
}
function readyGuest(changes = {}) {return guestItem({stage: 'ready', status: 'ready', canResume: false, canCancel: false, canLaunch: true, ...changes});}

test('guest preparation cards survive reload, an absent source and another active profile without work', () => {
  for (let reload = 0; reload < 2; reload++) {
    const h = guestHarness(); h.state.runSnapshots.runs = [];
    const html = h.run('runSnapshotsPanel()');
    assert.match(html, /Подготовка гостевых сборок/); assert.match(html, /Подготавливаем Minecraft/);
    assert.match(html, /data-run-guest-resume/); assert.doesNotMatch(html, /data-run-guest-play/);
    assert.equal(h.state.active, profiles[0]); assert.equal(h.requests.length, 0);
    h.run('updateRunGuestPreparationsState()'); assert.match(h.guestHost.innerHTML, /Guest instance/);
    h.state.buildProfile = 'stable'; assert.equal(h.run('runGuestPreparationsMarkup()'), '');
  }
});

test('guest state rejects malformed identities, permission claims, runtime and oversized lists', () => {
  const h = guestHarness(), good = () => ({format: 'BlockHarborGuestPreparations/1', busy: false, items: [guestItem()]});
  const bad = [null, {...good(), extra: true}, {...good(), busy: 'false'}, {...good(), items: Array(33).fill(guestItem())},
    {...good(), items: [guestItem(), guestItem()]}, ...[{operationId: '../x'}, {profileId: 'bad'}, {sourceSnapshotId: 'bad'},
      {name: 'x'.repeat(49)}, {message: 'x'.repeat(301)}, {status: 'done'}, {stage: 'done'}, {allowCatalog: 1},
      {mode: 'existing', allowCatalog: true}, {canLaunch: true}, {canCancel: 'yes'}, {path: '/private'},
      {runtime: {...guestItem().runtime, installedId: null}}, {runtime: {...guestItem().runtime, path: '/private'}},
    ].map(change => ({...good(), items: [guestItem(change)]}))];
  for (const value of bad) {
    h.state.runGuestPreparations = value;
    const html = h.run('runGuestPreparationsMarkup()');
    assert.match(html, /Не удалось прочитать состояние/); assert.doesNotMatch(html, /data-run-guest-(resume|cancel|play|select)|private/);
  }
});

test('guest cards escape user text and show the saved catalog mode only from strict state', () => {
  const h = guestHarness([guestItem({name: '<script>bad</script>', message: '<img src=x>', allowCatalog: true})]);
  const html = h.run('runGuestPreparationsMarkup()');
  assert.match(html, /&lt;script/); assert.match(html, /&lt;img/); assert.doesNotMatch(html, /<script|<img/);
  assert.match(html, /Продолжение может получить недостающие моды с Modrinth/);
  h.state.runGuestPreparations.items[0].allowCatalog = false;
  assert.match(h.run('runGuestPreparationsMarkup()'), /местные файлы модов/);
});

test('eligible search uses unified actions while unavailable recipes retain legacy actions', () => {
  const h = guestHarness(); h.context.report = candidateReport([]);
  h.context.cap = {available: true, message: ''};
  let html = h.run("runSnapshotCandidatesMarkup(report, '" + hashes[0] + "', 'abc1234567', cap)");
  assert.match(html, /data-run-guest-copy/); assert.doesNotMatch(html, /data-run-search-copy/);
  h.context.report = candidateReport([candidateRow(1)]);
  html = h.run("runSnapshotCandidatesMarkup(report, '" + hashes[0] + "', 'abc1234567', cap)");
  assert.match(html, /data-run-guest-existing/); assert.doesNotMatch(html, /data-run-candidate-select/);
  h.context.cap = {available: false, message: 'Unsupported <script>recipe</script>'};
  html = h.run("runSnapshotCandidatesMarkup(report, '" + hashes[0] + "', 'abc1234567', cap)");
  assert.match(html, /data-run-candidate-select/); assert.match(html, /&lt;script/);
  h.context.cap = {available: true, message: '', extra: true};
  assert.doesNotMatch(h.run("runSnapshotCandidatesMarkup(report, '" + hashes[0] + "', 'abc1234567', cap)"), /data-run-guest-existing/);
});

test('guest copy confirms exact name and strict false consent, freezes accepted intent and does not chain stages', async () => {
  const h = guestHarness(); h.openGuestCopy(); h.form.input.value = '  Guest  ';
  const task = h.submit(); await h.submit();
  assert.equal(h.requests.length, 1);
  assert.deepEqual(h.requests[0].data, {action: 'startRunGuestPreparation', searchJob: 'abc1234567', snapshotId: hashes[0], mode: 'copy', name: 'Guest', allowCatalog: false});
  h.requests[0].resolve({operationId: guestId, job: 'abc1234567', replayed: false}); await task;
  assert.equal(h.form.submit.disabled, true); assert.equal(h.dialog.open, true);
  assert.equal(h.state.active, profiles[0]); assert.equal(h.run('pendingRunGuestPreparation.operationId'), guestId);
  assert.equal(h.requests.length, 1); assert.deepEqual(h.navigations, []);
});

test('guest copy sends only explicitly checked catalog consent and rejects revoked capability', async () => {
  const h = guestHarness(); h.state.runSnapshots.catalogCopy = 'modrinth-selected-inputs-v1'; h.openGuestCopy();
  h.form.catalog.checked = true;
  delete h.state.runSnapshots.catalogCopy;
  await h.submit(); assert.equal(h.requests.length, 0); assert.match(h.form.output.textContent, /Modrinth/);
  h.state.runSnapshots.catalogCopy = 'modrinth-selected-inputs-v1';
  const task = h.submit(); assert.equal(h.requests[0].data.allowCatalog, true);
  h.requests[0].resolve({operationId: guestId, job: null, replayed: false}); await task;
  assert.equal(h.form.catalog.disabled, true); assert.equal(h.run('pendingRunGuestPreparation'), null);
});

test('guest durable acceptance with null job and replay only refreshes cards without claiming another job', async () => {
  for (const replayed of [false, true]) {
    const h = guestHarness(); h.openGuestCopy(); const task = h.submit();
    h.requests[0].resolve({operationId: guestId, job: null, replayed}); await task;
    assert.equal(h.form.submit.disabled, true); assert.equal(h.refreshes, 1);
    assert.equal(h.run('pendingRunGuestPreparation'), null); assert.equal(h.run('lastJob'), '');
    assert.equal(h.requests.length, 1); assert.deepEqual(h.navigations, []);
  }
});

test('guest start rejects malformed acknowledgements and safely retries the identical lost request', async () => {
  for (const ack of [null, {}, {operationId: guestId, job: 'bad', replayed: false}, {operationId: guestId, job: null, replayed: false, extra: true}]) {
    const h = guestHarness(); h.openGuestCopy(); const task = h.submit(); h.requests[0].resolve(ack); await task;
    assert.equal(h.form.submit.disabled, false); assert.match(h.form.output.textContent, /Не удалось начать/);
  }
  const h = guestHarness(); h.openGuestCopy(); const task = h.submit();
  h.requests[0].reject(Error('<script>lost ACK</script>')); await task;
  assert.equal(h.form.output.textContent, '<script>lost ACK</script>'); assert.equal(h.form.output.innerHTML, '');
  const retry = h.submit(); assert.deepEqual(h.requests[1].data, h.requests[0].data);
  h.requests[1].resolve({operationId: guestId, job: null, replayed: true}); await retry;
  assert.equal(h.form.submit.disabled, true); assert.equal(h.requests.length, 2);
});

test('guest late acceptance preserves changed navigation and dialog and never reclaims a newer job', async () => {
  const h = guestHarness(); h.openGuestCopy(); const form = h.form, task = h.submit();
  h.replace(); h.run("view='settings'; navigationRequest++; acceptedJobGeneration++; lastJob='fed1234567';");
  h.requests[0].resolve({operationId: guestId, job: 'abc1234567', replayed: false}); await task;
  assert.equal(h.run('lastJob'), 'fed1234567'); assert.equal(h.run('pendingRunGuestPreparation'), null);
  assert.equal(h.run('view'), 'settings'); assert.equal(h.dialog.open, true); assert.equal(form.output.textContent, '');
  assert.equal(h.requests.length, 1);
});

test('guest resume sends only the durable operation and refuses a mismatched ACK', async () => {
  const h = guestHarness(); h.state.runSnapshots.runs = [];
  const task = h.resume(); await h.resume();
  assert.deepEqual(h.requests[0].data, {action: 'resumeRunGuestPreparation', operationId: guestId});
  h.requests[0].resolve({operationId: '8'.repeat(32), job: 'abc1234567', replayed: false}); await task;
  assert.equal(h.run('pendingRunGuestPreparation'), null); assert.equal(h.notices.length, 1);
  const retry = h.resume(); h.requests[1].resolve({operationId: guestId, job: 'abc1234567', replayed: false}); await retry;
  assert.equal(h.run('pendingRunGuestPreparation.operationId'), guestId);
});

test('guest cancellation owns only its operation and accepts active and cleanup ACK shapes', async () => {
  for (const withJob of [false, true]) {
    const h = guestHarness(); h.state.job = {id: 'abc1234567', busy: true, kind: 'run-guest-preparation', operationId: guestId};
    const task = h.cancel(); await h.cancel();
    assert.deepEqual(h.requests[0].data, {action: 'cancelRunGuestPreparation', operationId: guestId});
    h.requests[0].resolve({operationId: guestId, cancelRequested: true, ...(withJob ? {job: 'def1234567'} : {})}); await task;
    assert.equal(h.refreshes, 1); assert.equal(h.requests.length, 1);
    assert.equal(h.run('pendingRunGuestPreparation?.id'), withJob ? 'def1234567' : undefined);
  }
  const h = guestHarness(); h.state.job = {id: 'abc1234567', busy: true, operationId: '8'.repeat(32)};
  await h.cancel(); assert.equal(h.requests.length, 0);
});

test('guest terminal poll retries a failed full refresh without copying, installing, selecting or playing', async () => {
  const h = guestHarness(); h.run('tick = productionTick'); h.context.refreshFailure = Error('state unavailable');
  const task = h.resume(); h.requests[0].resolve({operationId: guestId, job: 'abc1234567', replayed: false}); await flush();
  const completed = {id: 'abc1234567', kind: 'run-guest-preparation', operationId: guestId, busy: false, ok: true, message: 'Ready'};
  h.requests[1].resolve(completed); await task;
  assert.equal(h.run('pendingRunGuestPreparation.id'), completed.id);
  h.context.refreshFailure = null; const retry = h.run('tick()'); h.requests[2].resolve(completed); await retry;
  assert.equal(h.refreshes, 2); assert.equal(h.run('pendingRunGuestPreparation'), null);
  assert.equal(h.requests.filter(x => x.data).length, 1); assert.deepEqual(h.navigations, []);
});

test('guest ready card offers explicit select and guarded Play, but no action on deleted targets', async () => {
  const h = guestHarness([readyGuest()]);
  assert.match(h.run('runGuestPreparationsMarkup()'), /Запустить с проверкой/);
  assert.equal(h.requests.length, 0);
  const choose = h.use(false); assert.deepEqual(h.requests[0].data, {action: 'select', id: profiles[1]});
  h.requests[0].resolve({ok: true}); await choose;
  assert.equal(h.requests.length, 1); assert.deepEqual(h.navigations, []);
  h.state.profiles = h.state.profiles.filter(row => row.id !== profiles[1]);
  assert.doesNotMatch(h.run('runGuestPreparationsMarkup()'), /data-run-guest-play|data-run-guest-select/);
  await h.use(true); assert.equal(h.requests.length, 1);
});

test('manual guarded Play uses the ordinary flush and confirmation flow with only the exact extra operation ID', async () => {
  const h = guestHarness([readyGuest()]), calls = [];
  h.context.window.LanguageUI = {flushPending: async () => calls.push('language')};
  h.context.window.SettingsUI = {flushSettings: async () => calls.push('settings')};
  h.context.window.ProfileUI = {flushProfile: async () => calls.push('profile')};
  h.context.confirmSteamCompatibility = async (data, options) => {calls.push(data.id); assert.equal(options.isCurrent(), true); return {allowWithoutSteam: false};};
  const task = h.use(true); await flush();
  assert.deepEqual(calls, ['language', 'settings', 'profile', profiles[1]]);
  assert.deepEqual(h.requests[0].data, {action: 'play', id: profiles[1], allowWithoutSteam: false, guestPreparationId: guestId});
  h.requests[0].resolve({job: 'abc1234567'}); await task;
  assert.equal(h.state.active, profiles[0]); assert.deepEqual(h.navigations, []);
});

test('guest guarded Play abandons a newer selection intent or revoked readiness while flushing settings', async () => {
  for (const change of ['intent', 'readiness', 'navigation']) {
    const h = guestHarness([readyGuest()]), wait = deferred();
    h.context.window.SettingsUI = {flushSettings: () => wait.promise};
    h.context.confirmSteamCompatibility = async () => {throw Error('stale flow reached confirmation');};
    const task = h.use(true); await flush();
    if (change === 'intent') h.run('buildSelectionIntent++');
    else if (change === 'navigation') h.run("view='settings'; navigationRequest++");
    else h.state.runGuestPreparations.items[0].canLaunch = false;
    wait.resolve(); await task;
    assert.equal(h.requests.length, 0); assert.equal(h.run('playSubmission'), false);
  }
});

test('a guest existing choice starts the bound read-only operation once without an installer or selection request', async () => {
  const h = candidatesHarness(); h.state.runSnapshots.guestPreparation = 'durable-local-v1';
  const search = h.openCandidates(); h.requests[0].resolve({job: 'abc1234567'}); await search;
  h.completeCandidates({candidateSearch: candidateReport([candidateRow(1)]), guestPreparation: {available: true, message: ''}});
  const button = {disabled: false, dataset: {runGuestExisting: profiles[1], snapshotId: hashes[0], searchJob: 'abc1234567'}};
  const choose = () => h.form.listeners.click({preventDefault() {}, target: {closest: () => button}});
  const task = choose(); await choose();
  assert.deepEqual(h.requests[1].data, {action: 'startRunGuestPreparation', searchJob: 'abc1234567', snapshotId: hashes[0], mode: 'existing', profileId: profiles[1]});
  h.requests[1].resolve({operationId: guestId, job: null, replayed: false}); await task; await choose();
  assert.equal(h.requests.length, 2); assert.equal(button.disabled, true);
  assert.equal(h.state.active, profiles[0]); assert.deepEqual(h.navigations, []);
});

test('guest guarded Play preserves a newer modal and refuses another job accepted while settings flush', async () => {
  for (const change of ['dialog', 'job']) {
    const h = guestHarness([readyGuest()]), wait = deferred();
    h.context.window.SettingsUI = {flushSettings: () => wait.promise};
    h.context.confirmSteamCompatibility = async () => {throw Error('new context reached confirmation');};
    const task = h.use(true); await flush();
    if (change === 'dialog') h.dialog.open = true;
    else h.state.job = {id: 'fed1234567', busy: true};
    wait.resolve(); await task;
    assert.equal(h.requests.length, 0); assert.equal(h.run('playSubmission'), false);
  }
});

test('guest ready permissions fail closed for forged terminal flags, and a blocked old ready remains nonlaunchable', () => {
  const h = guestHarness([readyGuest({status: 'blocked', canResume: true, canLaunch: false})]);
  assert.doesNotMatch(h.run('runGuestPreparationsMarkup()'), /data-run-guest-play/);
  assert.match(h.run('runGuestPreparationsMarkup()'), /data-run-guest-resume/);
  for (const changes of [{canCancel: true}, {canResume: true}, {profileId: null}, {stage: 'copying'}, {status: 'cancelled'}]) {
    h.state.runGuestPreparations.items = [readyGuest(changes)];
    assert.match(h.run('runGuestPreparationsMarkup()'), /Не удалось прочитать состояние/);
  }
});

test('guest card and confirmation phrases are translated in all supported locales', () => {
  const h = guestHarness();
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      for (const changes of [{}, {stage: 'reserved'}, {stage: 'copying', allowCatalog: true}, {stage: 'verifying'},
        {status: 'busy'}, {status: 'cancelling', canResume: false}, {status: 'blocked'},
        {stage: 'cancelled', status: 'cancelled', canResume: false, canCancel: false},
        {stage: 'ready', status: 'ready', canResume: false, canCancel: false, canLaunch: true}]) {
        h.state.runGuestPreparations.items = [guestItem(changes)];
        const html = h.run('runGuestPreparationsMarkup()');
        if (code !== 'ru') assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
      }
      h.openGuestCopy();
      if (code !== 'ru') assert.doesNotMatch(h.modals.at(-1).html, /[А-Яа-яЁё]/, code);
    }
  } finally {i18n.setLanguage('ru');}
});

test('guest cancel handles the main API ok envelope and an already-terminal race without inventing a cancelled job', async () => {
  for (const cancelRequested of [false, true]) {
    const h = guestHarness(); const task = h.cancel();
    h.requests[0].resolve({ok: true, operationId: guestId, cancelRequested}); await task;
    assert.equal(h.notices.length, 0); assert.equal(h.refreshes, 1);
    assert.equal(h.run('pendingRunGuestPreparation'), null);
  }
  const h = guestHarness(); const task = h.cancel();
  h.requests[0].resolve({ok: true, operationId: guestId, cancelRequested: true, job: 'abc1234567'}); await task;
  assert.equal(h.run('pendingRunGuestPreparation.id'), 'abc1234567');
  h.state.job = {id: 'abc1234567', kind: 'run-guest-preparation', operationId: guestId, busy: true, cancelRequested: true};
  h.state.runGuestPreparations.items[0].status = 'cancelling';
  h.state.runGuestPreparations.items[0].canResume = false;
  assert.match(h.run('runGuestPreparationsMarkup()'), /data-run-guest-cancel="[^"]+" disabled/);
  await h.cancel(); assert.equal(h.requests.length, 1);
});

const worldRuntime = {minecraft: '1.21.1', loader: 'neoforge', loaderVersion: '21.1.267', installedId: 'neoforge-21.1.267'};
function worldItem(index = 0, changes = {}) {
  return {runId: ids[index], profileId: profiles[index % 2], slot: index, snapshotId: hashes[index],
    state: 'open', worldSessionId: 'f'.repeat(32), ...changes};
}
function worldEnvelope(items = [worldItem()]) {
  return {format: 'BlockHarborWorldObservations/1', items};
}
function worldHarness() {
  const h = harness(), timers = new Map();
  let now = 1000, timerId = 0;
  h.context.performance = {now: () => now};
  h.context.setTimeout = (callback, delay) => {
    timers.set(++timerId, {callback, at: now + delay});
    return timerId;
  };
  h.context.clearTimeout = id => timers.delete(id);
  h.state.runSnapshots.worldObservation = 'neoforge-local-world-v1';
  h.state.runSnapshots.runs.forEach(item => {item.runtime = {...worldRuntime};});
  h.state.gameRunning = true;
  h.run('view = "friends"; schedulePoll = () => {};');
  h.worldNodes = h.state.runSnapshots.runs.map(item => ({...outputNode(), hidden: false,
    dataset: {runWorld: item.runId, runWorldBinding: `${item.profile}:${item.slot}:${item.snapshotId}`, worldState: 'unavailable'}}));
  const previousQueryAll = h.context.document.querySelectorAll;
  h.context.document.querySelectorAll = selector => selector === '[data-run-world]' ? h.worldNodes : previousQueryAll(selector);
  h.current = () => h.run('state');
  h.value = (index = 0) => h.run(`runWorldObservationState(runSnapshotRows()[${index}])`);
  h.full = (value = worldEnvelope(), changes = {}) => ({...h.current(), job: {busy: false}, worldObservations: value, ...changes});
  h.startState = () => {
    const task = h.run('updateAppState()');
    return {task, request: h.requests.at(-1)};
  };
  h.read = async (value = worldEnvelope(), changes = {}) => {
    const {task, request} = h.startState();
    request.resolve(h.full(value, changes));
    await task;
  };
  h.startPoll = () => {
    const task = h.run('productionTick()');
    return {task, request: h.requests.at(-1)};
  };
  h.poll = async value => {
    const {task, request} = h.startPoll();
    request.resolve({busy: false, ...(value === undefined ? {} : {worldObservations: value})});
    await task;
  };
  h.advance = (milliseconds, fire = true) => {
    now += milliseconds;
    if (fire) {
      let due;
      while ((due = [...timers].find(([, timer]) => timer.at <= now))) {
        timers.delete(due[0]);
        due[1].callback();
      }
    }
  };
  h.timers = timers;
  return h;
}

test('world observation requires Development and the exact capability without changing snapshot actions', async () => {
  const h = worldHarness();
  await h.read();
  assert.equal(h.value(), 'open');
  assert.match(h.run('runSnapshotsPanel()'), /Локальный мир открыт/);
  for (const capability of [undefined, true, 'fabric-world-v1']) {
    h.current().runSnapshots.worldObservation = capability;
    assert.doesNotMatch(h.run('runSnapshotsPanel()'), /data-run-world=/);
    assert.equal(h.value(), 'unavailable');
  }
  h.current().runSnapshots.worldObservation = 'neoforge-local-world-v1';
  h.current().buildProfile = 'stable';
  assert.equal(h.run('runSnapshotsPanel()'), '');
  assert.equal(h.requests.filter(item => item.data).length, 0);
});

test('world state and job responses use the same strict schema and show only fixed translated text', async () => {
  const h = worldHarness();
  for (const state of ['menu', 'open', 'closed', 'unavailable']) {
    const value = worldEnvelope([worldItem(0, {state, worldSessionId: state === 'open' ? 'f'.repeat(32) : null})]);
    await h.read(value);
    assert.equal(h.value(), state);
    await h.poll(value);
    assert.equal(h.value(), state);
    assert.equal(h.worldNodes[0].dataset.worldState, state);
    assert.doesNotMatch(h.run('runWorldObservationMarkup(runSnapshotRows()[0])'), /f{32}|ACTIVE|worldName|seed|address|player|C:\\/);
  }
});

test('world schema rejects extra private fields, coercions, invalid state combinations and oversized or duplicate inventories', () => {
  const h = worldHarness(), valid = worldItem();
  const badRows = [null, [], {...valid, worldName: '<img src=x onerror=bad>'}, {...valid, path: 'C:/private/world'},
    {...valid, pid: 123}, {...valid, runId: valid.runId.toUpperCase()}, {...valid, runId: [valid.runId]},
    {...valid, profileId: null}, {...valid, snapshotId: '1'.repeat(63)}, {...valid, snapshotId: '1'.repeat(65)},
    {...valid, slot: '0'}, {...valid, slot: -1}, {...valid, slot: 128}, {...valid, slot: 0.5},
    {...valid, state: 'ACTIVE'}, {...valid, state: '<svg onload=bad>'}, {...valid, worldSessionId: null},
    {...valid, worldSessionId: 'G'.repeat(32)}, {...valid, state: 'menu'}, {...valid, state: 'closed'},
    {...valid, state: 'unavailable'}, {...valid, worldSessionId: undefined}];
  const missing = {...valid}; delete missing.snapshotId; badRows.push(missing);
  for (const item of badRows) {
    h.context.badWorld = worldEnvelope([item]);
    assert.equal(h.run('decodeRunWorldObservations(badWorld)'), null, JSON.stringify(item));
  }
  for (const value of [undefined, null, [], {format: 'BlockHarborWorldObservations/2', items: []},
    {...worldEnvelope(), pid: 1}, worldEnvelope([valid, valid]), worldEnvelope(Array(129).fill(valid)),
    {format: 'BlockHarborWorldObservations/1', items: {}}]) {
    h.context.badWorld = value;
    assert.equal(h.run('decodeRunWorldObservations(badWorld)'), null);
  }
  h.context.badWorld = worldEnvelope([{...valid, placeholder: true}]);
  delete h.context.badWorld.items[0].worldSessionId;
  Object.setPrototypeOf(h.context.badWorld.items[0], {worldSessionId: valid.worldSessionId});
  assert.equal(h.run('decodeRunWorldObservations(badWorld)'), null, 'Inherited keys are not protocol fields');
});

test('world proof binds the current run, profile, slot and captured snapshot with the exact supported runtime', async () => {
  for (const changes of [{runId: ids[2]}, {profileId: profiles[1]}, {slot: 1}, {snapshotId: hashes[1]}]) {
    const h = worldHarness(); await h.read(worldEnvelope([worldItem(0, changes)]));
    assert.equal(h.value(), 'unavailable', JSON.stringify(changes));
  }
  for (const changes of [{capture: 'preparing'}, {capture: 'unavailable'}, {snapshotId: null}, {runtime: null},
    {runtime: {...worldRuntime, minecraft: '1.21.2'}}, {runtime: {...worldRuntime, loader: 'fabric'}},
    {runtime: {...worldRuntime, loaderVersion: '21.1.268'}}]) {
    const h = worldHarness(); Object.assign(h.state.runSnapshots.runs[0], changes); await h.read();
    assert.equal(h.value(), 'unavailable', JSON.stringify(changes));
  }
});

test('two world observations remain independent across slots and never borrow Fabric bridge state', async () => {
  const h = worldHarness();
  h.state.runSnapshots.runs[1].profile = profiles[0];
  await h.read(worldEnvelope([worldItem(1, {profileId: profiles[0], state: 'menu', worldSessionId: null}), worldItem()]));
  assert.equal(h.value(0), 'open'); assert.equal(h.value(1), 'menu');
  await h.poll(worldEnvelope([worldItem(1, {profileId: profiles[0]})]));
  assert.equal(h.value(0), 'unavailable'); assert.equal(h.value(1), 'open');
  h.current().roomBridge = {state: 'ACTIVE', status: 'ACTIVE', world: true};
  h.current().gameRunning = true;
  await h.poll(worldEnvelope([]));
  assert.equal(h.value(0), 'unavailable'); assert.equal(h.value(1), 'unavailable');
});

test('world freshness expires five seconds after request start and a render cannot renew it', async () => {
  const h = worldHarness(), pending = h.startState();
  h.advance(4900);
  pending.request.resolve(h.full()); await pending.task;
  assert.equal(h.value(), 'open');
  assert.match(h.run('runSnapshotsPanel()'), /Локальный мир открыт/);
  h.advance(99); assert.equal(h.value(), 'open');
  h.advance(1);
  assert.equal(h.value(), 'unavailable');
  assert.equal(h.worldNodes[0].dataset.worldState, 'unavailable');
  assert.match(h.run('runSnapshotsPanel()'), /Наблюдение локального мира недоступно/);
});

test('a response arriving at or after its freshness deadline cannot briefly resurrect an open world', async () => {
  for (const elapsed of [5000, 60000]) {
    const h = worldHarness(), pending = h.startState();
    h.advance(elapsed); pending.request.resolve(h.full()); await pending.task;
    assert.equal(h.value(), 'unavailable'); assert.equal(h.run('runWorldObservationLease'), null);
  }
});

test('an unanswered job request cannot keep the previous open world alive', async () => {
  const h = worldHarness(); await h.read(); h.advance(1000);
  const pending = h.startPoll();
  h.advance(4000);
  assert.equal(h.worldNodes[0].dataset.worldState, 'unavailable');
  h.advance(1001);
  pending.request.resolve({busy: false, worldObservations: worldEnvelope()}); await pending.task;
  assert.equal(h.value(), 'unavailable');
});

test('world freshness fails closed without a monotonic clock or after a clock rollback', async () => {
  const h = worldHarness(); h.context.performance = undefined;
  await h.read(); assert.equal(h.value(), 'unavailable');
  h.context.performance = {now: () => 100};
  const pending = h.startState(); h.context.performance.now = () => 99;
  pending.request.resolve(h.full()); await pending.task;
  assert.equal(h.value(), 'unavailable');
});

test('late job success cannot overwrite a newer full-state world observation', async () => {
  const h = worldHarness(), old = h.startPoll();
  await h.read(worldEnvelope([worldItem(0, {state: 'closed', worldSessionId: null})]));
  old.request.resolve({busy: false, worldObservations: worldEnvelope()}); await old.task;
  assert.equal(h.value(), 'closed'); assert.equal(h.worldNodes[0].dataset.worldState, 'closed');
});

test('late full-state success cannot overwrite a newer job world observation', async () => {
  const h = worldHarness(), old = h.startState(), oldState = h.full();
  await h.poll(worldEnvelope([worldItem(0, {state: 'menu', worldSessionId: null})]));
  old.request.resolve(oldState); await old.task;
  assert.equal(h.value(), 'menu');
});

test('late failures from either endpoint cannot invalidate newer world evidence or replace its notice', async () => {
  for (const first of ['state', 'job']) {
    const h = worldHarness(), old = first === 'state' ? h.startState() : h.startPoll();
    if (first === 'state') await h.poll(worldEnvelope()); else await h.read();
    old.request.reject(Error('old failure')); await old.task;
    assert.equal(h.value(), 'open'); assert.equal(h.notices.length, 0);
  }
});

test('a current failed refresh clears world proof and fences an older still-pending success', async () => {
  const h = worldHarness(); await h.read();
  const old = h.startPoll(), current = h.startState();
  current.request.reject(Error('current failure'));
  await assert.rejects(current.task, /current failure/);
  assert.equal(h.value(), 'unavailable');
  old.request.resolve({busy: false, worldObservations: worldEnvelope()}); await old.task;
  assert.equal(h.value(), 'unavailable');
});

test('missing or malformed current payloads clear open without destroying valid capture data or copy actions', async () => {
  const h = worldHarness(); h.state.runSnapshots.preparation = 'local-copy-v1';
  for (const value of [undefined, null, worldEnvelope([{...worldItem(), player: '<img src=x>'}])]) {
    await h.read(); assert.equal(h.value(), 'open');
    await h.poll(value); assert.equal(h.value(), 'unavailable');
    const markup = h.run('runSnapshotsPanel()');
    assert.match(markup, /Зафиксировано перед запуском/);
    assert.match(markup, /data-run-snapshot-copy=/);
    assert.doesNotMatch(markup, /<img|player|Локальный мир открыт/);
  }
  await h.read();
  const pending = h.startState(), current = h.full(); delete current.worldObservations;
  pending.request.resolve(current); await pending.task;
  assert.equal(h.value(), 'unavailable');
});

test('job generation fencing rejects earlier world success and earlier failure', async () => {
  for (const failure of [false, true]) {
    const h = worldHarness(), old = h.startState();
    h.run('acceptedJobGeneration++;');
    await h.poll(worldEnvelope([worldItem(0, {state: 'menu', worldSessionId: null})]));
    if (failure) old.request.reject(Error('obsolete generation'));
    else old.request.resolve(h.full());
    await old.task;
    assert.equal(h.value(), 'menu'); assert.equal(h.notices.length, 0);
  }
});

test('focus clears world evidence and fences requests that started before focus returned', async () => {
  const h = worldHarness(); await h.read();
  const old = h.startPoll();
  await h.emitWindow('focus');
  assert.equal(h.value(), 'unavailable');
  old.request.resolve({busy: false, worldObservations: worldEnvelope()}); await old.task;
  assert.equal(h.value(), 'unavailable');
  await h.poll(worldEnvelope()); assert.equal(h.value(), 'open');
});

test('hidden and visible transitions require new world proof even when the old request eventually succeeds', async () => {
  const h = worldHarness(); await h.read();
  const old = h.startPoll();
  h.context.document.hidden = true; await h.emit('visibilitychange');
  assert.equal(h.value(), 'unavailable');
  h.context.document.hidden = false; await h.emit('visibilitychange');
  old.request.resolve({busy: false, worldObservations: worldEnvelope()}); await old.task;
  assert.equal(h.value(), 'unavailable');
  await h.poll(worldEnvelope([worldItem(0, {state: 'menu', worldSessionId: null})]));
  assert.equal(h.value(), 'menu');
});

test('a reopened world uses the newly supplied session without displaying session identity', async () => {
  const h = worldHarness(); await h.read();
  assert.equal(h.run('runWorldObservationLease.items.get(runSnapshotRows()[0].runId).worldSessionId'), 'f'.repeat(32));
  await h.poll(worldEnvelope([worldItem(0, {state: 'closed', worldSessionId: null})]));
  assert.equal(h.value(), 'closed');
  await h.poll(worldEnvelope([worldItem(0, {worldSessionId: 'e'.repeat(32)})]));
  assert.equal(h.run('runWorldObservationLease.items.get(runSnapshotRows()[0].runId).worldSessionId'), 'e'.repeat(32));
  assert.equal(h.value(), 'open');
  assert.doesNotMatch(h.worldNodes[0].textContent, /[a-f0-9]{32}/);
});

test('a replaced or removed card cannot display another snapshot observation in its old DOM node', async () => {
  const h = worldHarness(); await h.read();
  h.current().runSnapshots.runs[0].snapshotId = hashes[2];
  await h.poll(worldEnvelope([worldItem(0, {snapshotId: hashes[2]})]));
  assert.equal(h.value(), 'open');
  assert.equal(h.worldNodes[0].dataset.worldState, 'unavailable', 'The old card binding must not acquire new proof');
  h.current().runSnapshots.runs.splice(0, 1);
  h.run('updateRunWorldObservationLines()');
  assert.equal(h.worldNodes[0].dataset.worldState, 'unavailable');
});

test('world updates preserve open dialogs, focus, selected build and navigation and trigger no action requests', async () => {
  const h = worldHarness(), focused = {id: 'existing-control'};
  h.dialog.open = true; h.context.document.activeElement = focused;
  h.context.renderCalls = 0; h.run('render = () => { renderCalls++; };');
  await h.read(); await h.poll(worldEnvelope([worldItem(0, {state: 'closed', worldSessionId: null})]));
  h.advance(5000);
  assert.equal(h.context.renderCalls, 0);
  assert.equal(h.context.document.activeElement, focused); assert.equal(h.dialog.open, true);
  assert.equal(h.current().active, profiles[0]); assert.equal(h.run('view'), 'friends');
  assert.deepEqual(h.navigations, []); assert.equal(h.requests.filter(item => item.data).length, 0);
});

test('an expired old timer cannot clear a later accepted world observation', async () => {
  const h = worldHarness(); await h.read();
  const oldTimer = [...h.timers.values()][0].callback;
  h.advance(1000); await h.poll(worldEnvelope([worldItem(0, {state: 'menu', worldSessionId: null})]));
  oldTimer(); assert.equal(h.value(), 'menu');
  h.advance(4000); assert.equal(h.value(), 'menu');
  h.advance(1000); assert.equal(h.value(), 'unavailable');
});

test('all four world labels translate in every supported locale while no world content reaches the UI', async () => {
  const h = worldHarness(); await h.read();
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      for (const state of ['menu', 'open', 'closed', 'unavailable']) {
        h.context.worldState = state;
        const text = h.run('runWorldObservationText(worldState)');
        assert.ok(text.length > 0);
        if (code !== 'ru') assert.doesNotMatch(text, /[А-Яа-яЁё]/, code);
      }
      h.run('updateRunWorldObservationLines()');
      if (code !== 'ru') assert.doesNotMatch(h.worldNodes[0].textContent, /[А-Яа-яЁё]/, code);
    }
  } finally {i18n.setLanguage('ru');}
});

function resourceEnvelope(status = 'applied', generation = 1, changes = {}) {
  return {format: 'BlockHarborWorldObservations/2', items: [worldItem(0, {
    appliedResources: {status, generation}, ...changes})]};
}
function resourceHarness() {
  const h = worldHarness();
  h.state.runSnapshots.worldObservation = 'neoforge-local-world-v2';
  h.resource = () => h.run('runWorldAppliedResourcesState(runSnapshotRows()[0])');
  return h;
}

test('resource receipts require the matching v2 capability and never grant new claims to legacy v1', async () => {
  const h = resourceHarness();
  await h.read(resourceEnvelope());
  assert.equal(h.value(), 'open'); assert.equal(h.resource(), 'applied');
  assert.match(h.worldNodes[0].textContent, /Ресурсы мира применены/);
  await h.poll(worldEnvelope());
  assert.equal(h.value(), 'unavailable'); assert.equal(h.resource(), null);
  const legacy = worldHarness();
  await legacy.read(resourceEnvelope()); assert.equal(legacy.value(), 'unavailable');
  await legacy.read(worldEnvelope()); assert.equal(legacy.value(), 'open');
  assert.doesNotMatch(legacy.worldNodes[0].textContent, /ресурс|Ресурс/);
  await legacy.poll(worldEnvelope([worldItem(0, {appliedResources: {status: 'applied', generation: 1}})]));
  assert.equal(legacy.value(), 'unavailable');
});

test('resource schema rejects unsafe generations, wrong state bindings and private or inherited data', () => {
  const h = resourceHarness();
  const badResources = [null, [], {}, {status: 'applied', generation: null},
    ...[0, -1, 0.5, '1', true, Number.MAX_SAFE_INTEGER + 1, NaN, Infinity].map(generation => ({status: 'applied', generation})),
    {status: 'unavailable', generation: 1}, {status: 'pending', generation: null},
    {status: 'failed', generation: null}, {status: 'APPLIED', generation: 1},
    {status: '<img src=x onerror=bad>', generation: 1}, {status: 'applied', generation: 1, worldPath: 'C:/save'},
    Object.assign(Object.create({generation: 1}), {status: 'applied'})];
  for (const appliedResources of badResources) {
    h.context.badResource = resourceEnvelope('applied', 1, {appliedResources});
    assert.equal(h.run('decodeRunWorldObservations(badResource)'), null, JSON.stringify(appliedResources));
  }
  for (const state of ['menu', 'closed', 'unavailable']) {
    for (const status of ['pending', 'applied', 'failed']) {
      h.context.badResource = resourceEnvelope(status, 1, {state, worldSessionId: null});
      assert.equal(h.run('decodeRunWorldObservations(badResource)'), null);
    }
    h.context.validResource = resourceEnvelope('unavailable', null, {state, worldSessionId: null});
    assert.equal(h.run('decodeRunWorldObservations(validResource).size'), 1);
  }
  h.context.validResource = resourceEnvelope('applied', Number.MAX_SAFE_INTEGER);
  assert.equal(h.run('decodeRunWorldObservations(validResource).size'), 1);
  h.context.badResource = resourceEnvelope(); delete h.context.badResource.items[0].appliedResources;
  Object.setPrototypeOf(h.context.badResource.items[0], {appliedResources: {status: 'applied', generation: 1}});
  assert.equal(h.run('decodeRunWorldObservations(badResource)'), null);
});

test('pending, failed and unavailable resource updates replace applied without changing the open world', async () => {
  const h = resourceHarness();
  for (const [status, generation] of [['applied', 1], ['pending', 2], ['failed', 2], ['unavailable', null], ['applied', 3]]) {
    await h.poll(resourceEnvelope(status, generation));
    assert.equal(h.value(), 'open'); assert.equal(h.resource(), status);
    assert.equal(h.worldNodes[0].dataset.resourceState, status);
    assert.equal(/Ресурсы мира применены/.test(h.worldNodes[0].textContent), status === 'applied');
    assert.doesNotMatch(h.worldNodes[0].textContent, /generation|worldSession|[a-f0-9]{32}/);
  }
  await h.poll(resourceEnvelope('unavailable', null, {state: 'closed', worldSessionId: null}));
  assert.equal(h.resource(), null); assert.equal(h.worldNodes[0].dataset.resourceState, undefined);
  assert.doesNotMatch(h.worldNodes[0].textContent, /ресурс|Ресурс/);
  assert.equal(h.requests.filter(item => item.data).length, 0);
});

test('resource evidence is copied at receipt and later payload mutation cannot publish applied', async () => {
  const h = resourceHarness(), payload = resourceEnvelope('pending', 1);
  await h.read(payload);
  payload.items[0].appliedResources.status = 'applied';
  payload.items[0].appliedResources.generation = 2;
  h.run('updateRunWorldObservationLines()');
  assert.equal(h.resource(), 'pending');
  assert.doesNotMatch(h.worldNodes[0].textContent, /Ресурсы мира применены/);
});

test('late applied responses cannot replace a current failure, reopened world or expired resource lease', async () => {
  const h = resourceHarness();
  await h.read(resourceEnvelope());
  const old = h.startPoll();
  await h.read(resourceEnvelope('failed', 2));
  old.request.resolve({busy: false, worldObservations: resourceEnvelope('applied', 1)}); await old.task;
  assert.equal(h.resource(), 'failed');
  await h.read(resourceEnvelope('unavailable', null, {state: 'closed', worldSessionId: null}));
  await h.read(resourceEnvelope('pending', 1, {worldSessionId: 'e'.repeat(32)}));
  assert.equal(h.resource(), 'pending');
  h.advance(5000);
  assert.equal(h.value(), 'unavailable'); assert.equal(h.resource(), null);
  assert.equal(h.worldNodes[0].dataset.resourceState, undefined);
  assert.doesNotMatch(h.worldNodes[0].textContent, /Ресурсы мира применены/);
});

test('applied resource labels stay bound to the exact run and preserve unsupported capture actions', async () => {
  for (const changes of [{runId: ids[1]}, {profileId: profiles[1]}, {slot: 1}, {snapshotId: hashes[1]}]) {
    const h = resourceHarness(); await h.read(resourceEnvelope('applied', 1, changes));
    assert.equal(h.resource(), null);
    assert.doesNotMatch(h.run('runSnapshotsPanel()'), /Ресурсы мира применены/);
  }
  const h = resourceHarness(); h.state.runSnapshots.preparation = 'local-copy-v1';
  h.state.runSnapshots.runs[0].runtime.loader = 'fabric';
  await h.read(resourceEnvelope());
  assert.equal(h.resource(), null);
  const markup = h.run('runSnapshotsPanel()');
  assert.match(markup, /Зафиксировано перед запуском/); assert.match(markup, /data-run-snapshot-copy=/);
  assert.doesNotMatch(markup, /Ресурсы мира применены/);
});

test('resource labels translate in every supported locale without exposing generation or world data', async () => {
  const h = resourceHarness();
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      for (const status of ['unavailable', 'pending', 'applied', 'failed']) {
        await h.read(resourceEnvelope(status, status === 'unavailable' ? null : 123456789), {language: code});
        const text = h.worldNodes[0].textContent;
        assert.ok(text.length > 0);
        assert.doesNotMatch(text, /123456789|[a-f0-9]{32}|generation/);
        if (code !== 'ru') assert.doesNotMatch(text, /[А-Яа-яЁё]/, code);
      }
    }
  } finally {i18n.setLanguage('ru');}
});

function inputSummary(status = 'observed', verifiedCount = 2, unverifiedPackCount = 2) {
  return {status, verifiedCount: status === 'observed' ? verifiedCount : null,
    unverifiedPackCount: status === 'observed' ? unverifiedPackCount : null,
    digest: status === 'observed' ? 'd'.repeat(64) : null};
}
function inputEnvelope(selectedInputs = inputSummary(), status = 'applied', generation = 1, changes = {}) {
  return {format: 'BlockHarborWorldObservations/3', items: [worldItem(0, {
    appliedResources: {status, generation, selectedInputs}, ...changes})]};
}
function inputHarness() {
  const h = resourceHarness();
  h.state.runSnapshots.worldObservation = 'neoforge-local-world-v3';
  h.inputs = () => h.run('runWorldSelectedInputs(runSnapshotRows()[0])');
  return h;
}

test('selected inputs require v3 and preserve strict v1 and v2 boundaries', async () => {
  const h = inputHarness();
  await h.read(inputEnvelope());
  assert.equal(h.value(), 'open'); assert.equal(h.resource(), 'applied');
  assert.equal(h.inputs().verifiedCount, 2);
  assert.equal(h.worldNodes[0].dataset.selectedInputState, 'observed');
  for (const payload of [worldEnvelope(), resourceEnvelope()]) {
    await h.poll(payload); assert.equal(h.value(), 'unavailable'); assert.equal(h.inputs(), null);
  }
  for (const legacy of [worldHarness(), resourceHarness()]) {
    await legacy.read(inputEnvelope()); assert.equal(legacy.value(), 'unavailable');
  }
  const legacy = resourceHarness();
  await legacy.read(resourceEnvelope());
  assert.equal(legacy.resource(), 'applied');
  assert.equal(legacy.worldNodes[0].dataset.selectedInputState, undefined);
  assert.doesNotMatch(legacy.worldNodes[0].textContent, /ZIP|источник/);
});

test('selected input schema rejects impossible counts, hidden paths, indices and malformed digests', () => {
  const h = inputHarness();
  const bad = [null, [], {}, {status: 'observed'},
    ...[-1, 33, true, '2', 0.5, NaN, Infinity].map(verifiedCount => ({...inputSummary(), verifiedCount})),
    ...[-1, 129, true, '2', 0.5, NaN, Infinity].map(unverifiedPackCount => ({...inputSummary(), unverifiedPackCount})),
    inputSummary('observed', 32, 97),
    ...[null, '', 'A'.repeat(64), 'd'.repeat(63), 'd'.repeat(65), '<img src=x>'].map(digest => ({...inputSummary(), digest})),
    {...inputSummary(), status: 'complete'}, {...inputSummary(), path: 'C:/PRIVATE'},
    {...inputSummary(), indices: [1, 0]}, {...inputSummary(), packId: 'private-pack'},
    {...inputSummary('unavailable'), verifiedCount: 0}, {...inputSummary('unavailable'), unverifiedPackCount: 0},
    {...inputSummary('unavailable'), digest: 'd'.repeat(64)},
    Object.assign(Object.create({digest: 'd'.repeat(64)}), {status: 'observed', verifiedCount: 2, unverifiedPackCount: 2})];
  for (const summary of bad) {
    h.context.badInputs = inputEnvelope(summary);
    assert.equal(h.run('decodeRunWorldObservations(badInputs)'), null, JSON.stringify(summary));
  }
  for (const summary of [inputSummary('observed', 0, 0), inputSummary('observed', 0, 128),
    inputSummary('observed', 32, 96), inputSummary('unavailable')]) {
    h.context.validInputs = inputEnvelope(summary);
    assert.equal(h.run('decodeRunWorldObservations(validInputs).size'), 1);
  }
  h.context.badInputs = inputEnvelope();
  delete h.context.badInputs.items[0].appliedResources.selectedInputs;
  Object.setPrototypeOf(h.context.badInputs.items[0].appliedResources, {selectedInputs: inputSummary()});
  assert.equal(h.run('decodeRunWorldObservations(badInputs)'), null);
});

test('selected inputs require applied and never survive pending, failed, menu, close or unavailable', async () => {
  const h = inputHarness();
  for (const status of ['pending', 'failed', 'unavailable']) {
    h.context.badInputs = inputEnvelope(inputSummary(), status, status === 'unavailable' ? null : 2);
    assert.equal(h.run('decodeRunWorldObservations(badInputs)'), null);
    await h.read(inputEnvelope());
    await h.poll(inputEnvelope(inputSummary('unavailable'), status, status === 'unavailable' ? null : 2));
    assert.equal(h.value(), 'open'); assert.equal(h.resource(), status); assert.equal(h.inputs(), null);
    assert.equal(h.worldNodes[0].dataset.selectedInputState, undefined);
    assert.doesNotMatch(h.worldNodes[0].textContent, /ZIP|источник/);
  }
  for (const state of ['menu', 'closed', 'unavailable']) {
    await h.read(inputEnvelope());
    await h.poll(inputEnvelope(inputSummary('unavailable'), 'unavailable', null, {state, worldSessionId: null}));
    assert.equal(h.inputs(), null); assert.equal(h.worldNodes[0].dataset.selectedInputState, undefined);
    assert.doesNotMatch(h.worldNodes[0].textContent, /ZIP|источник/);
  }
  assert.equal(h.requests.filter(item => item.data).length, 0);
});

test('unavailable provenance preserves applied, while zero verified ZIPs remain qualified', async () => {
  const h = inputHarness();
  await h.read(inputEnvelope(inputSummary('unavailable')));
  assert.equal(h.resource(), 'applied'); assert.equal(h.inputs().status, 'unavailable');
  assert.match(h.worldNodes[0].textContent, /Ресурсы мира применены.*Источники пакетов не подтверждены/);
  await h.poll(inputEnvelope(inputSummary('observed', 0, 4), 'applied', 2));
  assert.match(h.worldNodes[0].textContent, /Подтверждено сохранённых ZIP: 0/);
  assert.match(h.worldNodes[0].textContent, /Пакетов с неподтверждённым источником: 4/);
  assert.doesNotMatch(h.worldNodes[0].textContent, /совместим|полный|отсутствуют|digest|[a-f0-9]{64}/);
});

test('selected proof is deeply copied and only its qualified counts reach markup', async () => {
  const h = inputHarness(), payload = inputEnvelope();
  await h.read(payload);
  payload.items[0].appliedResources.selectedInputs.verifiedCount = 32;
  payload.items[0].appliedResources.selectedInputs.unverifiedPackCount = 0;
  payload.items[0].appliedResources.selectedInputs.digest = 'e'.repeat(64);
  h.run('updateRunWorldObservationLines()');
  assert.equal(h.inputs().verifiedCount, 2); assert.equal(h.inputs().unverifiedPackCount, 2);
  assert.equal(h.inputs().digest, 'd'.repeat(64));
  const markup = h.run('runWorldObservationMarkup(runSnapshotRows()[0])');
  assert.match(markup, /Подтверждено сохранённых ZIP: 2/);
  assert.doesNotMatch(markup, /d{64}|e{64}|indices|generation|worldSession|packId|digest/);
});

test('selected proof is bound to the exact run and expires with the same monotonic lease', async () => {
  for (const changes of [{runId: ids[1]}, {profileId: profiles[1]}, {slot: 1}, {snapshotId: hashes[1]}]) {
    const h = inputHarness(); await h.read(inputEnvelope(inputSummary(), 'applied', 1, changes));
    assert.equal(h.inputs(), null); assert.doesNotMatch(h.worldNodes[0].textContent, /ZIP/);
  }
  const h = inputHarness(); await h.read(inputEnvelope());
  h.advance(5000);
  assert.equal(h.inputs(), null); assert.equal(h.worldNodes[0].dataset.selectedInputState, undefined);
  assert.doesNotMatch(h.worldNodes[0].textContent, /ZIP|источник/);
  await h.read(inputEnvelope());
  const old = h.startPoll();
  await h.read(inputEnvelope(inputSummary('unavailable'), 'failed', 2));
  old.request.resolve({busy: false, worldObservations: inputEnvelope()}); await old.task;
  assert.equal(h.resource(), 'failed'); assert.equal(h.inputs(), null);
});

test('selected source labels translate in every locale and never publish raw proof identifiers', async () => {
  const h = inputHarness();
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      for (const summary of [inputSummary(), inputSummary('unavailable')]) {
        await h.read(inputEnvelope(summary), {language: code});
        const text = h.worldNodes[0].textContent;
        assert.ok(text.length > 0);
        assert.doesNotMatch(text, /\{count\}|d{64}|digest|generation/);
        if (code !== 'ru') assert.doesNotMatch(text, /[А-Яа-яЁё]/, code);
      }
    }
  } finally {i18n.setLanguage('ru');}
});

function serverConfigSummary(status = 'observed', generation = 1) {
  return {status, generation: status === 'observed' ? generation : null,
    digest: status === 'observed' ? 'f'.repeat(64) : null};
}
function serverConfigEnvelope(config = serverConfigSummary(), changes = {}, resources = 'applied') {
  const envelope = inputEnvelope(resources === 'applied' ? inputSummary() : inputSummary('unavailable'),
    resources, resources === 'unavailable' ? null : 12);
  envelope.format = 'BlockHarborWorldObservations/4';
  Object.assign(envelope.items[0], {serverConfig: config}, changes);
  return envelope;
}
function serverConfigHarness() {
  const h = inputHarness();
  h.state.runSnapshots.worldObservation = 'neoforge-local-world-v4';
  h.config = () => h.run('runWorldServerConfig(runSnapshotRows()[0])');
  return h;
}

test('accepted server settings require v4 and remain independent of resource reload outcomes', async () => {
  const h = serverConfigHarness();
  for (const resource of ['applied', 'pending', 'failed', 'unavailable']) {
    await h.read(serverConfigEnvelope(serverConfigSummary('observed', 3), {}, resource));
    assert.equal(h.value(), 'open'); assert.equal(h.resource(), resource);
    assert.equal(h.config().generation, 3);
    assert.equal(h.worldNodes[0].dataset.serverConfigState, 'observed');
    assert.match(h.worldNodes[0].textContent, /Серверные настройки NeoForge приняты/);
  }
  for (const legacy of [worldHarness(), resourceHarness(), inputHarness()]) {
    await legacy.read(serverConfigEnvelope()); assert.equal(legacy.value(), 'unavailable');
  }
  for (const envelope of [worldEnvelope(), resourceEnvelope(), inputEnvelope()]) {
    await h.poll(envelope); assert.equal(h.config(), null);
  }
});

test('server settings reject unsafe or inherited values, private contents and false world bindings', () => {
  const h = serverConfigHarness();
  const invalid = [null, [], {}, {status: 'observed'},
    ...[null, 0, -1, true, '1', 1.5, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1].map(generation => ({...serverConfigSummary(), generation})),
    ...[null, '', 'F'.repeat(64), 'f'.repeat(63), 'f'.repeat(65), '<img src=x>'].map(digest => ({...serverConfigSummary(), digest})),
    {...serverConfigSummary(), status: 'applied'}, {...serverConfigSummary(), values: {permissionHandler: 'PRIVATE'}},
    {...serverConfigSummary(), path: 'C:/PRIVATE_WORLD/serverconfig'},
    {...serverConfigSummary('unavailable'), generation: 1}, {...serverConfigSummary('unavailable'), digest: 'f'.repeat(64)},
    Object.assign(Object.create({digest: 'f'.repeat(64)}), {status: 'observed', generation: 1})];
  for (const config of invalid) {
    h.context.badConfig = serverConfigEnvelope(config);
    assert.equal(h.run('decodeRunWorldObservations(badConfig)'), null, JSON.stringify(config));
  }
  for (const state of ['menu', 'closed', 'unavailable']) {
    h.context.badConfig = serverConfigEnvelope(serverConfigSummary(), {state, worldSessionId: null}, 'unavailable');
    assert.equal(h.run('decodeRunWorldObservations(badConfig)'), null);
  }
  h.context.badConfig = serverConfigEnvelope();
  delete h.context.badConfig.items[0].serverConfig;
  Object.setPrototypeOf(h.context.badConfig.items[0], {serverConfig: serverConfigSummary()});
  assert.equal(h.run('decodeRunWorldObservations(badConfig)'), null);
});

test('unconfirmed config preserves valid world/resource proof, closing clears settings status', async () => {
  const h = serverConfigHarness();
  await h.read(serverConfigEnvelope());
  await h.poll(serverConfigEnvelope(serverConfigSummary('unavailable')));
  assert.equal(h.value(), 'open'); assert.equal(h.resource(), 'applied');
  assert.equal(h.config().status, 'unavailable');
  assert.match(h.worldNodes[0].textContent, /Серверные настройки NeoForge не подтверждены/);
  for (const state of ['menu', 'closed', 'unavailable']) {
    await h.read(serverConfigEnvelope());
    await h.poll(serverConfigEnvelope(serverConfigSummary('unavailable'), {state, worldSessionId: null}, 'unavailable'));
    assert.equal(h.config(), null); assert.equal(h.worldNodes[0].dataset.serverConfigState, undefined);
    assert.doesNotMatch(h.worldNodes[0].textContent, /NeoForge/);
  }
  assert.equal(h.requests.filter(item => item.data).length, 0);
});

test('server config proof is deeply copied and its generation or digest never reach markup', async () => {
  const h = serverConfigHarness(), envelope = serverConfigEnvelope();
  await h.read(envelope);
  envelope.items[0].serverConfig.status = 'unavailable';
  envelope.items[0].serverConfig.digest = 'e'.repeat(64);
  h.run('updateRunWorldObservationLines()');
  assert.equal(h.config().status, 'observed'); assert.equal(h.config().digest, 'f'.repeat(64));
  const markup = h.run('runWorldObservationMarkup(runSnapshotRows()[0])');
  assert.match(markup, /Серверные настройки NeoForge приняты/);
  assert.doesNotMatch(markup, /f{64}|e{64}|generation|digest|permissionHandler|serverconfig/);
});

test('server config is bound to the exact run and expires with the shared monotonic lease', async () => {
  for (const changes of [{runId: ids[1]}, {profileId: profiles[1]}, {slot: 1}, {snapshotId: hashes[1]}]) {
    const h = serverConfigHarness(); await h.read(serverConfigEnvelope(serverConfigSummary(), changes));
    assert.equal(h.config(), null); assert.doesNotMatch(h.worldNodes[0].textContent, /NeoForge/);
  }
  const h = serverConfigHarness(); await h.read(serverConfigEnvelope());
  h.advance(5000);
  assert.equal(h.config(), null); assert.equal(h.worldNodes[0].dataset.serverConfigState, undefined);
  await h.read(serverConfigEnvelope());
  const old = h.startPoll();
  await h.read(serverConfigEnvelope(serverConfigSummary('unavailable')));
  old.request.resolve({busy: false, worldObservations: serverConfigEnvelope()}); await old.task;
  assert.equal(h.config().status, 'unavailable');
});

test('accepted settings labels translate in every locale without exposing private proof', async () => {
  const h = serverConfigHarness();
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      for (const config of [serverConfigSummary(), serverConfigSummary('unavailable')]) {
        await h.read(serverConfigEnvelope(config), {language: code});
        const text = h.worldNodes[0].textContent;
        assert.ok(text.includes('NeoForge'));
        assert.doesNotMatch(text, /f{64}|digest|generation|permissionHandler/);
        if (code !== 'ru') assert.doesNotMatch(text, /[А-Яа-яЁё]/, code);
      }
    }
  } finally {i18n.setLanguage('ru');}
});

function effectiveSummary(status = 'observed') {
  if (status === 'unavailable') return {status, digest: null, resourceCount: null, stackCount: null, providerCount: null, unknownProviders: null};
  return {status, digest: '5'.repeat(64), resourceCount: status === 'observed' ? 1234 : 0,
    stackCount: status === 'observed' ? 1400 : 0, providerCount: 3, unknownProviders: status === 'observed' ? 0 : 1};
}
function compositionSummary(item, status = 'complete') {
  const unavailable = status === 'unavailable';
  const components = {execution: 'observed', sharedConfigs: 'observed', scripts: 'not-required',
    serverConfig: 'observed', worldResources: item.appliedResources.effectiveResources.status};
  if (unavailable) for (const name of Object.keys(components)) components[name] = 'unavailable';
  if (status === 'partial') components.sharedConfigs = 'unavailable';
  const reasons = unavailable ? ['world-unavailable'] : status === 'partial' ? ['configs-unconfirmed'] : [];
  if (!unavailable && components.worldResources === 'partial') reasons.push('worldResources-partial');
  if (!unavailable && components.worldResources === 'unavailable') reasons.push('resources-unconfirmed');
  reasons.sort();
  return {format: 'BlockHarborRunComposition/1', policy: 'minecraft-1.21.1-neoforge-21.1.267-local-v1',
    status: unavailable ? 'unavailable' : reasons.length ? 'partial' : 'complete',
    runId: unavailable ? null : item.runId, profileId: unavailable ? null : item.profileId,
    slot: unavailable ? null : item.slot, snapshotId: unavailable ? null : item.snapshotId,
    revisionId: unavailable ? null : '9'.repeat(64), worldSessionId: unavailable ? null : item.worldSessionId,
    sequence: unavailable ? null : 10, digest: unavailable ? null : '6'.repeat(64), components,
    generations: {sharedConfigs: unavailable || status === 'partial' ? null : 3, scripts: unavailable ? null : 1,
      serverConfig: unavailable ? null : item.serverConfig.generation,
      worldResources: unavailable || components.worldResources === 'unavailable' ? null : item.appliedResources.generation},
    reasons, shareable: false, compatibility: 'unconfirmed'};
}
function compositionEnvelope(status = 'complete', effective = 'observed') {
  const envelope = serverConfigEnvelope();
  envelope.format = 'BlockHarborWorldObservations/5';
  const item = envelope.items[0];
  item.appliedResources.effectiveResources = effectiveSummary(effective);
  item.composition = compositionSummary(item, status);
  return envelope;
}
function compositionHarness() {
  const h = serverConfigHarness();
  h.state.runSnapshots.worldObservation = 'neoforge-local-world-v5';
  h.state.runSnapshots.runs.forEach(item => {item.execution = {status: 'isolated', scope: 'classpath-java-mods',
    revisionId: '9'.repeat(64), fileCount: 12, byteCount: 1024};});
  h.composition = () => h.run('runWorldComposition(runSnapshotRows()[0])');
  h.effective = () => h.run('runWorldEffectiveResources(runSnapshotRows()[0])');
  return h;
}

function comparedWorlds() {
  const envelope = compositionEnvelope();
  const second = JSON.parse(JSON.stringify(envelope.items[0]));
  Object.assign(second, worldItem(1, {worldSessionId: 'e'.repeat(32)}));
  second.composition = compositionSummary(second);
  second.composition.digest = '7'.repeat(64);
  envelope.items.push(second);
  return envelope;
}

test('live comparison uses the backend content result despite different local composition digests', async () => {
  const h = compositionHarness();
  await h.read(comparedWorlds());
  h.open();
  const task = h.submit();
  h.requests.at(-1).resolve(result({currentComposition: currentComparison()}));
  await task;
  assert.match(h.form.output.innerHTML, /data-composition="exact"/);
  assert.match(h.form.output.innerHTML, /data-current-composition="exact"/);
  assert.match(h.form.output.innerHTML, /Разовая проверка/);
  assert.doesNotMatch(h.form.output.innerHTML, /6{64}|7{64}|e{32}|f{32}/);
  assert.equal(h.requests.filter(request => request.data?.action === 'compareRunSnapshots').length, 1);
});

test('heartbeat does not extend a one-time comparison and expiry preserves the selected result', async () => {
  const h = compositionHarness();
  await h.read(comparedWorlds());
  h.open();
  let task = h.submit();
  h.requests.at(-1).resolve(result({currentComposition: currentComparison()}));
  await task;
  h.advance(4000);
  const heartbeat = comparedWorlds();
  heartbeat.items.forEach(item => {item.composition.sequence++;});
  await h.poll(heartbeat);
  assert.match(h.form.output.innerHTML, /data-current-composition="exact"/);
  h.advance(999);
  assert.match(h.form.output.innerHTML, /data-current-composition="exact"/);
  h.advance(1);
  assert.match(h.form.output.innerHTML, /data-composition="exact"/);
  assert.match(h.form.output.innerHTML, /data-current-composition="unavailable"/);
  assert.match(h.form.output.innerHTML, /Нажми «Сравнить» ещё раз/);
  assert.equal(h.form.submit.disabled, false);
  assert.equal(h.requests.filter(request => request.data?.action === 'compareRunSnapshots').length, 1);
  task = h.submit();
  h.requests.at(-1).resolve(result({currentComposition: currentComparison({sharedConfigs: 'different'})}));
  await task;
  assert.match(h.form.output.innerHTML, /data-current-composition="different"/);
});

test('changed or lost world evidence clears only the current comparison and cannot restore it by revert', async () => {
  for (const change of ['digest', 'world', 'revision', 'partial', 'closed', 'missing', 'failed']) {
    const h = compositionHarness();
    await h.read(comparedWorlds());
    h.open();
    const task = h.submit();
    h.requests.at(-1).resolve(result({currentComposition: currentComparison()}));
    await task;
    const changed = comparedWorlds(), second = changed.items[1];
    if (change === 'digest') second.composition.digest = '8'.repeat(64);
    if (change === 'world') second.worldSessionId = second.composition.worldSessionId = 'c'.repeat(32);
    if (change === 'revision') second.composition.revisionId = '8'.repeat(64);
    if (change === 'partial') second.composition = compositionSummary(second, 'partial');
    if (change === 'closed') {
      second.state = 'closed'; second.worldSessionId = null;
      second.serverConfig = serverConfigSummary('unavailable');
      second.appliedResources = {status: 'unavailable', generation: null,
        selectedInputs: inputSummary('unavailable'), effectiveResources: effectiveSummary('unavailable')};
      second.composition = compositionSummary(second, 'unavailable');
    }
    if (change === 'missing') changed.items.pop();
    if (change === 'failed') {
      const request = h.startPoll(); request.request.reject(new Error('offline')); await request.task;
    } else await h.poll(changed);
    assert.match(h.form.output.innerHTML, /data-composition="exact"/, change);
    assert.match(h.form.output.innerHTML, /data-current-composition="unavailable"/, change);
    await h.poll(comparedWorlds());
    assert.doesNotMatch(h.form.output.innerHTML, /data-current-composition="exact"/, change);
    assert.equal(h.requests.filter(request => request.data?.action === 'compareRunSnapshots').length, 1, change);
  }
});

test('current observation changes while awaiting compare cannot appear as a fresh positive', async () => {
  for (const change of ['digest', 'timeout', 'hidden', 'clock']) {
    const h = compositionHarness();
    await h.read(comparedWorlds());
    h.open();
    const task = h.submit(), request = h.requests.at(-1);
    if (change === 'digest') {
      const changed = comparedWorlds(); changed.items[0].composition.digest = '8'.repeat(64);
      await h.poll(changed);
    }
    if (change === 'timeout') h.advance(5001);
    if (change === 'hidden') h.context.document.hidden = true;
    if (change === 'clock') h.context.performance = undefined;
    request.resolve(result({currentComposition: currentComparison()}));
    await task;
    assert.match(h.form.output.innerHTML, /data-composition="exact"/, change);
    assert.match(h.form.output.innerHTML, /data-current-composition="unavailable"/, change);
    assert.doesNotMatch(h.form.output.innerHTML, /Текущий состав совпадает/, change);
  }
});

test('ended captures invalidate both results while old expiry callbacks cannot clear a new comparison', async () => {
  const h = compositionHarness();
  await h.read(comparedWorlds());
  h.open();
  let task = h.submit();
  h.requests.at(-1).resolve(result({currentComposition: currentComparison()}));
  await task;
  const oldExpiry = [...h.timers.values()].at(-1).callback;
  h.advance(1000);
  task = h.submit();
  h.requests.at(-1).resolve(result({currentComposition: currentComparison({scripts: 'different'})}));
  await task;
  const timers = h.timers.size;
  oldExpiry();
  assert.equal(h.timers.size, timers);
  assert.match(h.form.output.innerHTML, /data-current-composition="different"/);
  // Mutating the existing row must not mutate the comparison's saved binding.
  h.current().runSnapshots.runs[1].snapshotId = hashes[2];
  h.run('updateRunWorldObservationLines()');
  assert.match(h.form.output.textContent, /завершился/);
  assert.equal(h.form.output.innerHTML, '');
});

test('composition requires v5 and keeps independent current generation vector', async () => {
  const h = compositionHarness();
  await h.read(compositionEnvelope());
  assert.equal(h.value(), 'open');
  assert.equal(h.composition().status, 'complete');
  assert.equal(h.effective().resourceCount, 1234);
  assert.equal(h.worldNodes[0].dataset.compositionState, 'complete');
  assert.notEqual(h.composition().generations.serverConfig, h.composition().generations.worldResources);
  assert.equal(h.composition().shareable, false);
  assert.equal(h.composition().compatibility, 'unconfirmed');
  const legacy = serverConfigHarness();
  await legacy.read(compositionEnvelope());
  assert.equal(legacy.value(), 'unavailable');
});

test('partial consumers and unknown providers cannot be upgraded by complete text', async () => {
  const h = compositionHarness();
  await h.read(compositionEnvelope('partial', 'partial'));
  assert.equal(h.composition().status, 'partial');
  assert.equal(h.effective().status, 'partial');
  assert.match(h.worldNodes[0].textContent, /частично/);
  const forged = compositionEnvelope('partial', 'partial');
  forged.items[0].composition.status = 'complete';
  await h.poll(forged);
  assert.equal(h.composition(), null);
  assert.equal(h.value(), 'unavailable');
});

test('current effective resource wording replaces narrow selected ZIP counts without changing proof state', async () => {
  const h = compositionHarness();
  await h.read(compositionEnvelope());
  const node = h.worldNodes[0];
  for (const [status, effective] of [['complete', 'observed'], ['partial', 'observed'], ['partial', 'partial']]) {
    await h.poll(compositionEnvelope(status, effective));
    assert.equal(h.worldNodes[0], node);
    assert.equal(h.composition().status, status);
    assert.equal(h.effective().status, effective);
    assert.equal(h.inputs().verifiedCount, 2);
    assert.equal(h.inputs().unverifiedPackCount, 2);
    assert.equal(h.inputs().digest, 'd'.repeat(64));
    assert.equal(node.dataset.selectedInputState, 'observed');
    assert.equal(node.dataset.compositionState, status);
    assert.doesNotMatch(node.textContent, /Подтверждено сохранённых ZIP|Пакетов с неподтверждённым источником/);
    assert.match(node.textContent, effective === 'observed' ? /Итоговые ресурсы мира подтверждены: 1234/
      : /В ресурсах мира есть неподтверждённые источники/);
    assert.match(node.textContent, status === 'complete' ? /Состав запуска подтверждён$/
      : /Состав запуска подтверждён частично/);
    const panel = h.run('runSnapshotsPanel()');
    assert.match(panel, /Результат проверки относится к текущему локальному запуску\./);
    assert.match(panel, /Передача файлов и совместимость для игры с друзьями пока не подтверждены\./);
    assert.doesNotMatch(panel, /Настройки и мир игры пока не закреплены|Пакетов с неподтверждённым источником/);
  }
});

test('unavailable effective resources retain the separate qualified selected ZIP summary', async () => {
  const h = compositionHarness();
  await h.read(compositionEnvelope('partial', 'unavailable'));
  assert.equal(h.composition().status, 'partial');
  assert.equal(h.effective().status, 'unavailable');
  assert.match(h.worldNodes[0].textContent, /Подтверждено сохранённых ZIP: 2/);
  assert.match(h.worldNodes[0].textContent, /Пакетов с неподтверждённым источником: 2/);
  assert.match(h.worldNodes[0].textContent, /Итоговый состав ресурсов мира не подтверждён/);
});

test('legacy world protocols retain their original scope notices and selected ZIP wording', async () => {
  for (const [h, envelope, selected] of [[worldHarness(), worldEnvelope(), false],
      [resourceHarness(), resourceEnvelope(), false], [inputHarness(), inputEnvelope(), true],
      [serverConfigHarness(), serverConfigEnvelope(), true]]) {
    await h.read(envelope);
    assert.equal(h.value(), 'open');
    const panel = h.run('runSnapshotsPanel()');
    assert.match(panel, /Здесь показаны запуски на этом компьютере\./);
    assert.match(panel, /Настройки и мир игры пока не закреплены\./);
    assert.doesNotMatch(panel, /Результат проверки относится к текущему локальному запуску/);
    if (selected) {
      assert.match(h.worldNodes[0].textContent, /Подтверждено сохранённых ZIP: 2/);
      assert.match(h.worldNodes[0].textContent, /Пакетов с неподтверждённым источником: 2/);
    }
  }
});

test('composition schema rejects changed run world snapshot receipt generation and permissions', async () => {
  const h = compositionHarness();
  for (const change of [value => {value.runId = 'f'.repeat(32);}, value => {value.worldSessionId = '0'.repeat(32);},
      value => {value.snapshotId = 'f'.repeat(64);}, value => {value.slot = 3;}, value => {value.shareable = true;},
      value => {value.compatibility = 'confirmed';}, value => {value.generations.serverConfig = 99;},
      value => {value.generations.worldResources = 99;}, value => {value.generations.scripts = true;},
      value => {value.sequence = 0;}, value => {value.sequence = Number.MAX_SAFE_INTEGER + 1;},
      value => {value.components.sharedConfigs = 'not-required';}, value => {value.reasons = ['unknown-reason'];},
      value => {value.privateValues = 'PRIVATE_SCRIPT_TOKEN';}]) {
    const envelope = compositionEnvelope(); change(envelope.items[0].composition);
    h.context.badComposition = envelope;
    assert.equal(h.run('decodeRunWorldObservations(badComposition)'), null);
  }
});

test('effective catalog schema rejects hidden paths impossible counts and mixed unavailable claims', () => {
  const h = compositionHarness();
  for (const change of [{resourceCount: true}, {stackCount: 0}, {providerCount: 257}, {unknownProviders: 1},
      {status: 'partial'}, {digest: 'F'.repeat(64)}, {catalog: 'C:/PRIVATE_WORLD'},
      {status: 'unavailable', resourceCount: 1}, {resourceCount: 32769}, {stackCount: 131073}]) {
    const envelope = compositionEnvelope(); Object.assign(envelope.items[0].appliedResources.effectiveResources, change);
    h.context.badEffective = envelope;
    assert.equal(h.run('decodeRunWorldObservations(badEffective)'), null, JSON.stringify(change));
  }
});

test('composition deep copies nested state and never displays private hashes', async () => {
  const h = compositionHarness(), envelope = compositionEnvelope('partial');
  await h.read(envelope);
  envelope.items[0].composition.components.sharedConfigs = 'observed';
  envelope.items[0].composition.reasons.length = 0;
  envelope.items[0].appliedResources.effectiveResources.resourceCount = 99999;
  h.run('updateRunWorldObservationLines()');
  assert.equal(h.composition().status, 'partial');
  assert.equal(h.composition().components.sharedConfigs, 'unavailable');
  assert.equal(h.effective().resourceCount, 1234);
  assert.doesNotMatch(h.worldNodes[0].textContent, /[5-9]{64}|generation|digest|PRIVATE/);
});

test('composition expires with world lease and delayed old response cannot restore complete', async () => {
  const h = compositionHarness();
  await h.read(compositionEnvelope());
  h.advance(5001);
  assert.equal(h.composition(), null);
  assert.equal(h.worldNodes[0].dataset.compositionState, undefined);
  await h.read(compositionEnvelope());
  const old = h.startPoll();
  await h.read(compositionEnvelope('partial'));
  old.request.resolve({busy: false, worldObservations: compositionEnvelope()}); await old.task;
  assert.equal(h.composition().status, 'partial');
});

test('composition requires the same retained execution revision shown by the card', async () => {
  const h = compositionHarness();
  const envelope = compositionEnvelope(); envelope.items[0].composition.revisionId = '8'.repeat(64);
  await h.read(envelope);
  assert.equal(h.composition(), null);
  assert.equal(h.value(), 'unavailable');
  await h.read(compositionEnvelope());
  h.current().runSnapshots.runs[0].execution = {status: 'unconfirmed'};
  h.run('updateRunWorldObservationLines()');
  assert.equal(h.composition(), null);
});

test('closing a world removes aggregate and effective claims with no DOM replacement', async () => {
  const h = compositionHarness();
  await h.read(compositionEnvelope());
  const node = h.worldNodes[0];
  const closed = compositionEnvelope('unavailable', 'unavailable');
  Object.assign(closed.items[0], {state: 'closed', worldSessionId: null, serverConfig: serverConfigSummary('unavailable')});
  closed.items[0].appliedResources = {status: 'unavailable', generation: null, selectedInputs: inputSummary('unavailable'),
    effectiveResources: effectiveSummary('unavailable')};
  await h.poll(closed);
  assert.equal(h.value(), 'closed');
  assert.equal(h.composition().status, 'unavailable');
  assert.equal(h.effective(), null);
  assert.equal(h.worldNodes[0], node);
  assert.doesNotMatch(node.textContent, /подтверждён|1234/);
});

test('composition labels and the local run notice translate without raw identities in all locales', async () => {
  const h = compositionHarness();
  const notice = 'Результат проверки относится к текущему локальному запуску. Передача файлов и совместимость для игры с друзьями пока не подтверждены.';
  try {
    for (const code of i18n.languages.map(item => item.code)) {
      for (const status of ['complete', 'partial', 'unavailable']) {
        await h.read(compositionEnvelope(status, status === 'partial' ? 'partial' : 'observed'), {language: code});
        const text = h.worldNodes[0].textContent;
        assert.ok(text.length > 0);
        assert.doesNotMatch(text, /\{count\}|[5-9]{64}|generation|digest/);
        if (code !== 'ru') assert.doesNotMatch(text, /[А-Яа-яЁё]/, code);
        const footer = h.run('runSnapshotNotice()');
        assert.equal(footer, i18n.text(notice));
        if (code !== 'ru') assert.doesNotMatch(footer, /[А-Яа-яЁё]/, code);
        assert.doesNotMatch(h.run('runSnapshotsPanel()'), new RegExp(i18n.text('Настройки и мир игры пока не закреплены.')));
      }
    }
  } finally {i18n.setLanguage('ru');}
});
