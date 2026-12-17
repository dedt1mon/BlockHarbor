// Exercise the production progress controller with real snapshot shapes.
// Browser geometry remains part of the existing release UI smoke tests.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

function element(attributes = {}) {
  return {
    attributes: {...attributes}, listeners: {}, hidden: false, disabled: false, textContent: "", parentElement: null,
    setAttribute(name, value) { this.attributes[name] = String(value); },
    hasAttribute(name) { return Object.hasOwn(this.attributes, name); },
    removeAttribute(name) { delete this.attributes[name]; if (name === "value") delete this.value; },
    addEventListener(type, callback) { this.listeners[type] = callback; },
    closest(selector) { return selector === "button" ? this : null; },
    append(child) { child.parentElement = this; },
  };
}
function harness() {
  const fields = Object.fromEntries([
    "[data-download-title]", "[data-download-percent]", "[data-download-message]", "[data-download-metric]", "[data-download-summary]", "progress", ".download-progress-actions",
  ].map(selector => [selector, element()]));
  fields["#downloadProgressBody"] = element();
  for (const part of ["toggle", "pages", "count", "prev", "next", "retry", "dismiss", "details"]) {
    const attr = "data-download-" + part;
    fields["[" + attr + "]"] = element({[attr]: ""});
  }
  fields["[data-download-cancel]"] = element({"data-download-cancel": ""});
  const panel = element({popover: "manual"}), body = element(), dialog = element();
  panel.hidden = true;
  panel.parentElement = body;
  panel.querySelector = selector => fields[selector];
  panel.popoverOpen = false;
  panel.matches = selector => selector === ":popover-open" && panel.popoverOpen;
  panel.showPopover = () => { panel.popoverOpen = true; };
  panel.hidePopover = () => { panel.popoverOpen = false; };
  dialog.open = false;
  let onAct = async () => ({ok: true}), scheduled = 0;
  const calls = [], notices = [], navigations = [], cancellationIntents = [], searchCopyCancellationIntents = [];
  const context = {
    window: {},
    document: {
      body,
      querySelector(selector) {
        if (selector === "#downloadProgress") return panel;
        if (selector === "#dialog") return dialog;
        return null;
      },
      querySelectorAll: () => dialog.open ? [dialog] : [],
      addEventListener() {},
    },
    act: async (action, params) => { calls.push({action, params: JSON.parse(JSON.stringify(params))}); return onAct(action, params); },
    cancelRunSnapshotCandidateRecheckIntent: id => cancellationIntents.push(id),
    cancelRunSnapshotSearchCopyIntent: id => searchCopyCancellationIntents.push(id),
    notice: (message, bad) => notices.push({message, bad}),
    tick: async () => {}, schedulePoll: () => { scheduled++; },
    closeDialog: () => { dialog.open = false; },
    navigateFresh: async (...args) => navigations.push(args),
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "download-progress.js"), "utf8"), context);
  return {ui: context.window.DownloadProgressUI, panel, fields, body, dialog, calls, notices, navigations, cancellationIntents, searchCopyCancellationIntents,
    click: selector => panel.listeners.click({target: fields[selector]}),
    set act(callback) {onAct = callback;},
    get scheduled() {return scheduled;},
  };
}
const transfer = overrides => ({id: "file-a", category: "content", state: "downloading", title: "mod.jar", bytes: 1024, total: 4096, rate: 512, ...overrides});
const snapshot = overrides => ({id: "job-a", busy: false, message: "Готово", contentTransfers: {tasks: []}, ...overrides});

test("ordinary actions and their results never open the download panel", () => {
  const h = harness();
  for (const action of ["saveProfile", "signin", "experiencePreferences", "updateCheck", "purgeBuild", "communityPublish"]) {
    h.ui.remember("job-a", action);
    h.ui.observe(snapshot({action, busy: true, message: "Скачиваем сведения для обычного действия…"}));
    assert.equal(h.panel.hidden, true, action);
    h.ui.observe(snapshot({action, ok: false, message: "Действие не удалось"}));
    assert.equal(h.panel.hidden, true, action);
  }
  assert.deepEqual(h.notices, [], "Progress must not duplicate completion notifications");
});

test("file percentages, bytes and speed come from active transfer counters", () => {
  const h = harness();
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer()]}}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-details]"].hidden, true, "Downloads should not add a settings shortcut to progress");
  assert.equal(h.fields["[data-download-cancel]"].hidden, false, "Transfer cancellation remains available");
  assert.equal(h.fields.progress.value, 1024);
  assert.equal(h.fields.progress.max, 4096);
  assert.equal(h.fields["[data-download-percent]"].textContent, "25%");
  assert.match(h.fields["[data-download-metric]"].textContent, /^25% · 1.0 КБ \/ 4.0 КБ · 512 Б\/с$/);
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({state: "verifying", bytes: 4096})]}}));
  assert.equal(h.fields.progress.value, 4096, "The verified byte total is still known after downloading");
  assert.equal(h.fields.progress.max, 4096);
  assert.equal(h.fields["[data-download-percent]"].textContent, "100%");
  assert.match(h.fields["[data-download-message]"].textContent, /^Проверяем:/);
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({state: "completed"})]}}));
  assert.equal(h.panel.hidden, true);
  assert.equal(h.ui.isActive(), false);
});

test("unknown totals remain indeterminate and failed transfers disappear", () => {
  const h = harness();
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({total: null, bytes: 9000})]}}));
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-percent]"].textContent, "Подготовка…");
  assert.doesNotMatch(h.fields["[data-download-metric]"].textContent, /%/);
  assert.match(h.fields["[data-download-metric]"].textContent, /8.8 КБ/);
  for (const state of ["failed", "cancelled", "interrupted"]) {
    h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({state})]}}));
    assert.equal(h.panel.hidden, true, state);
  }
});

test("pack installation remains visible between files and hides after failure", () => {
  const h = harness();
  h.ui.observe(snapshot({action: "packInstall", busy: true, message: "Применяем настройки модпака…"}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-cancel]"].hidden, true, "No unsupported job cancellation should be offered");
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  assert.equal(h.fields[".download-progress-actions"].hidden, true, "Installation without cancellable transfers has no empty action row");
  h.ui.observe(snapshot({action: "packInstall", busy: false, ok: false, message: "Файл повреждён"}));
  assert.equal(h.panel.hidden, true);
  assert.deepEqual(h.notices, []);
});

test("catalog installation shows processed item counts and cancels its exact job", async () => {
  const h = harness();
  const job = snapshot({kind: "catalog-install", busy: true, cancellable: true, items: [
    {status: "installed"}, {status: "downloading"}, {status: "queued"},
  ]});
  h.ui.observe(job);
  assert.equal(h.fields.progress.value, 1);
  assert.equal(h.fields.progress.max, 3);
  assert.match(h.fields["[data-download-summary]"].textContent, /1 из 3/);
  await h.click("[data-download-cancel]");
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "cancelCatalogInstall", params: {job: "job-a"}}]);
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  h.ui.observe({...job, id: "job-b"});
  assert.equal(h.fields["[data-download-cancel]"].disabled, false, "Old cancellation cannot disable a newer install");
});

test("snapshot copying stays visible between local files and cancels only its exact job", async () => {
  const h = harness();
  const job = snapshot({id: "copy-a", kind: "run-snapshot-copy", busy: true, cancellable: true,
    message: "Проверяем сохранённые файлы…", contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(job);
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Создание отдельной сборки");
  assert.equal(h.fields["[data-download-message]"].textContent, job.message);
  assert.equal(h.fields.progress.value, undefined, "An unrelated transfer must not supply fake copy percentages");
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  assert.equal(h.fields["[data-download-cancel]"].hidden, false);
  await h.click("[data-download-cancel]");
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "cancelRunSnapshotCopy", params: {job: "copy-a"}}]);
  h.ui.observe({...job, contentTransfers: {tasks: []}, cancelRequested: true, message: "Отменяем…"});
  assert.equal(h.panel.hidden, false, "Rollback must remain visible until the worker finishes");
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  assert.equal(h.fields["[data-download-cancel]"].textContent, "Отменяем…");
  h.ui.observe({...job, id: "copy-b", contentTransfers: {tasks: []}});
  assert.equal(h.fields["[data-download-cancel]"].disabled, false, "An earlier cancellation cannot disable another copy");
  h.ui.observe({...job, busy: false, cancelled: true, contentTransfers: {tasks: []}});
  assert.equal(h.panel.hidden, true);
  assert.deepEqual(h.notices, []);
});

test("snapshot cancellation failures permit retry and old replies cannot target a newer operation", async () => {
  const h = harness();
  const job = snapshot({id: "copy-a", kind: "run-snapshot-copy", busy: true, cancellable: true});
  h.ui.observe(job);
  h.act = async () => {throw Error("Cancel failed");};
  await h.click("[data-download-cancel]");
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  assert.deepEqual(h.notices, [{message: "Cancel failed", bad: true}]);
  let resolve;
  h.act = () => new Promise(done => {resolve = done;});
  const pending = h.click("[data-download-cancel]");
  h.ui.observe(snapshot({id: "other-a", kind: "catalog-install", busy: true, cancellable: true, items: []}));
  resolve({ok: true});
  await pending;
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  h.act = async () => ({ok: true});
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [
    {action: "cancelRunSnapshotCopy", params: {job: "copy-a"}},
    {action: "cancelRunSnapshotCopy", params: {job: "copy-a"}},
    {action: "cancelCatalogInstall", params: {job: "other-a"}},
  ]);
});

test("discarding an interrupted snapshot copy stays visible without another cancellation control", () => {
  const h = harness();
  h.ui.observe(snapshot({id: "discard-a", kind: "run-snapshot-copy", copyOperation: "discard", busy: true,
    cancellable: false, message: "Отменяем создание сборки…"}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-message]"].textContent, "Отменяем создание сборки…");
  assert.equal(h.fields["[data-download-cancel]"].hidden, true);
  assert.equal(h.fields.progress.value, undefined);
  assert.deepEqual(h.calls, []);
});

test("Minecraft preparation owns progress and cancellation instead of an unrelated transfer", async () => {
  const h = harness();
  const job = snapshot({id: "prepare-a", kind: "run-snapshot-prepare", busy: true, cancellable: true,
    message: "Проверяем выбранные файлы…", contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(job);
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Подготовка Minecraft");
  assert.equal(h.fields["[data-download-message]"].textContent, job.message);
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  await h.click("[data-download-cancel]");
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "cancelRunSnapshotPreparation", params: {job: "prepare-a"}}]);
  h.ui.observe({...job, cancelRequested: true, message: "Отменяем…"});
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  h.ui.observe({...job, busy: false, cancelled: true, contentTransfers: {tasks: []}});
  assert.equal(h.panel.hidden, true);
  assert.deepEqual(h.navigations, []);
});

test("Minecraft preparation uses only explicit own stage counters", () => {
  const h = harness(), job = snapshot({id: "prepare-a", kind: "run-snapshot-prepare", busy: true, cancellable: true});
  h.ui.observe({...job, message: "Подготовка файлов Minecraft и Java · 3 МБ / 12 МБ · client.jar"});
  assert.equal(h.fields.progress.value, 3 * 1024 ** 2);
  assert.equal(h.fields.progress.max, 12 * 1024 ** 2);
  assert.equal(h.fields["[data-download-percent]"].textContent, "25%");
  h.ui.observe({...job, message: "Проверяем папку 1/4 и NeoForge 21.1.267"});
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-percent]"].textContent, "Подготовка…");
});

test("failed preparation cancellation permits retry and a late reply cannot cancel another job", async () => {
  const h = harness(), job = snapshot({id: "prepare-a", kind: "run-snapshot-prepare", busy: true, cancellable: true});
  h.ui.observe(job);
  h.act = async () => {throw Error("Cancel failed");};
  await h.click("[data-download-cancel]");
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  let resolve;
  h.act = () => new Promise(done => {resolve = done;});
  const pending = h.click("[data-download-cancel]");
  h.ui.observe({...job, id: "prepare-b"});
  resolve({ok: true});
  await pending;
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  h.act = async () => ({ok: true});
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [
    {action: "cancelRunSnapshotPreparation", params: {job: "prepare-a"}},
    {action: "cancelRunSnapshotPreparation", params: {job: "prepare-a"}},
    {action: "cancelRunSnapshotPreparation", params: {job: "prepare-b"}},
  ]);
});

test("transfer cancellation errors stay in notification history and allow retry", async () => {
  const h = harness();
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer()]}}));
  h.act = async () => { throw new Error("Не удалось отменить загрузку"); };
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "transferCancel", params: {id: "file-a"}}]);
  assert.deepEqual(h.notices, [{message: "Не удалось отменить загрузку", bad: true}]);
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
});

test("preparing a selected pack is visible before job acceptance without losing its selector", () => {
  const h = harness();
  h.ui.begin("preview:a", "Загрузка сборки", "Загружаем и проверяем модпак…");
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-details]"].hidden, true, "Navigation would abandon the pending selector");
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({category: "modpack"})]}}));
  assert.equal(h.fields.progress.value, 1024);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  h.ui.observe(snapshot({action: "packInstall", busy: true, message: "Устанавливаем сборку"}));
  h.ui.end("preview:a");
  assert.equal(h.panel.hidden, false, "Accepted installation must survive preview cleanup");
  h.ui.observe(snapshot());
  assert.equal(h.panel.hidden, true);
  assert.equal(h.scheduled, 2);
});

test("Minecraft download stages show real text without claiming the game session is a download", () => {
  const h = harness();
  h.ui.remember("job-a", "play");
  h.ui.observe(snapshot({busy: true, message: "Скачиваем minecraft.jar · 10.0 МБ / 30.0 МБ"}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields.progress.value, 10 * 1024 ** 2);
  assert.equal(h.fields.progress.max, 30 * 1024 ** 2);
  assert.equal(h.fields["[data-download-percent]"].textContent, "33%");
  assert.match(h.fields["[data-download-message]"].textContent, /10.0 МБ \/ 30.0 МБ/);
  for (const message of [
    "Проверяем локальные файлы игры…",
    "Подготовка файлов NeoForge · проверяем контрольную сумму…",
    "Подготовка файлов NeoForge · проверяем сохранённый установщик…",
    "Подготовка файлов NeoForge · используем проверенные файлы из сборки…",
    "Настраиваем NeoForge · все файлы подготовлены, устанавливаем локально…",
    "Резервный источник neoforged.forgecdn.net · neoforge-installer.jar",
  ]) {
    h.ui.observe(snapshot({action: "play", busy: true, message}));
    assert.equal(h.panel.hidden, false, message);
    assert.equal(h.fields["[data-download-message]"].textContent, message);
    assert.equal(h.fields.progress.value, undefined, "Recovery must not invent a percentage");
    h.ui.observe(snapshot({action: "saveProfile", busy: true, message}));
    assert.equal(h.panel.hidden, true, "Only game preparation belongs in the download panel");
  }
  for (const [message, value, maximum, percent] of [
    ["Подготовка зависимостей NeoForge · 14 / 70", 14, 70, "20%"],
    ["Повтор загрузки neoforge-installer.jar · 2 / 6", 2, 6, "33%"],
  ]) {
    h.ui.observe(snapshot({action: "play", busy: true, message}));
    assert.equal(h.fields.progress.value, value);
    assert.equal(h.fields.progress.max, maximum);
    assert.equal(h.fields["[data-download-percent]"].textContent, percent);
    assert.equal(h.fields["[data-download-message]"].textContent, message);
  }
  h.ui.observe(snapshot({action: "play", busy: true, message: "Готовим гардероб в игре: QuickSkin…"}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields.progress.value, undefined);
  h.ui.observe(snapshot({action: "saveProfile", busy: true, message: "Готовим гардероб в игре: QuickSkin…"}));
  assert.equal(h.panel.hidden, true, "The wardrobe stage must not turn ordinary profile saving into a download");
  for (const message of ["Запускается Minecraft…", "Войди в Microsoft в открывшемся браузере.", "Проверка профиля Minecraft Java Edition…"]) {
    h.ui.observe(snapshot({busy: true, message}));
    assert.equal(h.panel.hidden, true, message);
  }
  h.ui.observe(snapshot({action: "play", gameRunning: true}));
  assert.equal(h.panel.hidden, true);
});

for (const [message, value, maximum, percent] of [
  ["Скачиваем archive.jar · 1,5 МБ / 3,0 МБ", 1.5 * 1024 ** 2, 3 * 1024 ** 2, "50%"],
  ["Скачиваем archive.jar · 512 КБ / 1 МБ", 512 * 1024, 1024 ** 2, "50%"],
  ["Скачиваем archive.jar · 512 / 1024 КБ", 512 * 1024, 1024 ** 2, "50%"],
  ["Библиотеки · 7 / 20", 7, 20, "35%"],
  ["Ресурсы игры · 12 / 10", 10, 10, "100%"],
  ["Библиотеки · 0 / 24", 0, 24, "0%"],
]) {
  test("known preparation fractions use their real counters: " + message, () => {
    const h = harness();
    h.ui.observe(snapshot({action: "play", busy: true, message}));
    assert.equal(h.fields.progress.value, value);
    assert.equal(h.fields.progress.max, maximum);
    assert.equal(h.fields["[data-download-percent]"].textContent, percent);
  });
}

test("unknown or invalid preparation totals and fractional filenames never fabricate percentages", () => {
  const h = harness();
  for (const message of [
    "Скачиваем archive.jar…", "Библиотеки · ? / 24", "Библиотеки · 2 / 0",
    "Скачиваем archive.jar · -2 / 8", "Скачиваем archive.jar · 1.2.3 / 10",
    "Скачиваем 1/2.jar", "Скачиваем версия 1/2 · ожидаем ответ…",
  ]) {
    h.ui.observe(snapshot({action: "play", busy: true, message}));
    assert.equal(h.panel.hidden, false, message);
    assert.equal(h.fields.progress.value, undefined, message);
    assert.equal(h.fields["[data-download-percent]"].textContent, "Подготовка…", message);
  }
});

test("active transfer counters take priority over an older textual preparation fraction", () => {
  const h = harness();
  h.ui.observe(snapshot({action: "play", busy: true, message: "Библиотеки · 7 / 20",
    contentTransfers: {tasks: [transfer()]}}));
  assert.equal(h.fields.progress.value, 1024);
  assert.equal(h.fields.progress.max, 4096);
  assert.equal(h.fields["[data-download-percent]"].textContent, "25%");
});

test("launcher downloads are visible while ordinary update checks remain silent", () => {
  const h = harness();
  h.ui.observe(snapshot({updater: {autoChecking: true, transfers: {tasks: []}}}));
  assert.equal(h.panel.hidden, true);
  h.ui.observe(snapshot({updater: {transfers: {tasks: [transfer({category: "launcher-update"})]}}}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Обновление BlockHarbor");
  h.ui.observe(snapshot({updater: {ready: true, transfers: {tasks: [transfer({category: "launcher-update", state: "completed"})]}}}));
  assert.equal(h.panel.hidden, true);
});

test("catalog progress and cancellation remain available without a result shortcut", async () => {
  const h = harness();
  h.ui.observe(snapshot({kind: "catalog-install", busy: true, cancellable: true, items: [{status: "queued"}]}));
  assert.equal(h.panel.parentElement, h.body);
  assert.equal(h.panel.popoverOpen, true);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  h.dialog.open = true;
  h.ui.observe(snapshot({kind: "catalog-install", busy: true, cancellable: true, items: [{status: "downloading"}]}));
  assert.equal(h.panel.parentElement, h.dialog);
  assert.equal(h.panel.popoverOpen, true);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  assert.equal(h.fields["[data-download-cancel]"].hidden, false, "Details no longer have a duplicate cancel action");
  assert.equal(h.fields[".download-progress-actions"].hidden, false);
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "cancelCatalogInstall", params: {job: "job-a"}}]);
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  h.dialog.open = false;
  h.ui.relocate();
  assert.equal(h.panel.parentElement, h.body);
  h.ui.observe(snapshot());
  assert.equal(h.panel.hidden, true);
  assert.equal(h.panel.popoverOpen, false);
});

test("archive checking uses bottom progress without borrowing unrelated transfer counts", () => {
  const h = harness();
  h.ui.observe(snapshot({busy: true, kind: "catalog-install", items: [{status: "queued"}],
    contentTransfers: {tasks: [transfer()]}}));
  h.ui.setImport("import:a", {phase: "preparing", message: "Читаем и проверяем архив…", cancel: () => {}});
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Импорт сборки");
  assert.equal(h.fields["[data-download-message]"].textContent, "Читаем и проверяем архив…");
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields.progress.hidden, false);
  assert.equal(h.fields["[data-download-metric]"].hidden, true);
  assert.equal(h.fields["[data-download-summary]"].hidden, true);
  assert.equal(h.fields["[data-download-percent]"].textContent, "Подготовка…");
  assert.deepEqual(h.calls, []);
});

test("manual exceptions expose an explicit file action and remain paused across ordinary job polls", async () => {
  const h = harness();
  let opened = 0;
  h.ui.setImport("import:a", {phase: "waiting", message: "Нужно добавить файлов: 1.",
    detailsLabel: "Добавить файлы", details: () => {opened++;}, cancel: () => {}});
  h.ui.observe(snapshot({action: "saveProfile", busy: true, message: "Профиль сохранён"}));
  assert.equal(h.panel.hidden, false);
  assert.equal(opened, 0, "Details opened without an explicit request");
  assert.equal(h.fields["[data-download-details]"].textContent, "Добавить файлы");
  assert.equal(h.fields["[data-download-percent]"].textContent, "Ожидание");
  assert.equal(h.fields.progress.hidden, true, "Waiting must not look like a running download");
  await h.click("[data-download-details]");
  assert.equal(opened, 1);
  assert.deepEqual(h.calls, []);
});

test("import counts survive between files and accepted import transfers provide actual bytes", async () => {
  const h = harness();
  h.ui.setImport("import:a", {phase: "installing", message: "Устанавливаем файлы…", progress: {done: 2, total: 8}});
  assert.equal(h.fields.progress.value, 2);
  assert.equal(h.fields.progress.max, 8);
  assert.equal(h.fields["[data-download-percent]"].textContent, "25%");
  assert.equal(h.fields["[data-download-summary]"].textContent, "Файлов: 2 из 8");
  h.ui.observe(snapshot({kind: "build-import", busy: true, contentTransfers: {tasks: [transfer()]}}));
  assert.equal(h.fields.progress.value, 1024);
  assert.equal(h.fields.progress.max, 4096);
  assert.match(h.fields["[data-download-metric]"].textContent, /25% · 1.0 КБ \/ 4.0 КБ · 512 Б\/с/);
  assert.equal(h.fields["[data-download-summary]"].textContent, "Файлов: 2 из 8");
  h.ui.observe(snapshot({kind: "build-import", busy: true}));
  assert.equal(h.fields.progress.value, 2);
  assert.equal(h.fields["[data-download-metric]"].hidden, true);
  h.ui.observe(snapshot({kind: "catalog-install", busy: true, contentTransfers: {tasks: [transfer()]}}));
  assert.equal(h.fields.progress.value, 2, "An unrelated job replaced import progress");
});

test("import cancellation targets its own callback exactly once while pending", async () => {
  const h = harness();
  let cancelled = 0, resolve;
  const pending = new Promise(yes => {resolve = yes;});
  const descriptor = {phase: "installing", cancel: () => {cancelled++; return pending;}};
  h.ui.observe(snapshot({kind: "build-import", busy: true, contentTransfers: {tasks: [transfer()]}}));
  h.ui.setImport("import:a", descriptor);
  const cancelling = h.click("[data-download-cancel]");
  await h.click("[data-download-cancel]");
  assert.equal(cancelled, 1);
  assert.deepEqual(h.calls, [], "Import used a catalog or transfer cancellation endpoint");
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  h.ui.setImport("import:a", {...descriptor, cancelling: true});
  resolve();
  await cancelling;
  assert.equal(h.fields["[data-download-cancel]"].disabled, true, "Accepted cancellation must remain disabled until the snapshot changes");
  h.ui.setImport("import:a", {...descriptor, phase: "cancelled", cancelLabel: "Закрыть"});
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  assert.equal(h.fields["[data-download-cancel]"].textContent, "Закрыть");
  assert.equal(h.fields.progress.hidden, true);
});

test("releasing an old import cannot hide the next one and restores concurrent downloads", () => {
  const h = harness();
  h.ui.observe(snapshot({updater: {transfers: {tasks: [transfer({category: "launcher-update"})]}}}));
  h.ui.setImport("import:a", {phase: "preparing", message: "Первый архив"});
  h.ui.setImport("import:b", {phase: "preparing", message: "Второй архив"});
  h.ui.clearImport("import:a");
  assert.equal(h.fields["[data-download-message]"].textContent, "Второй архив");
  h.ui.clearImport("import:b");
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Обновление BlockHarbor");
  h.ui.observe(snapshot());
  assert.equal(h.panel.hidden, true);
  assert.equal(h.scheduled, 3, "Stale cleanup scheduled an unnecessary poll");
});

test("an active backend import remains visible before its lazy controller is loaded", () => {
  const h = harness();
  h.ui.observe(snapshot({kind: "build-import", busy: true, message: "Распаковываем архив…"}));
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-message]"].textContent, "Распаковываем архив…");
  assert.equal(h.fields["[data-download-cancel]"].hidden, true, "No unknown token cancellation may be offered");
  h.ui.observe(snapshot({kind: "build-import", busy: false, ok: true}));
  assert.equal(h.panel.hidden, true);
});

test("local candidate search owns its cancellation and never borrows a transfer percentage", async () => {
  const h = harness();
  const job = snapshot({id: "search-a", kind: "run-snapshot-candidates", busy: true, cancellable: true,
    message: "Проверяем местные сборки…", contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(job);
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Поиск местных сборок");
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  h.ui.observe({...job, candidateProgress: {checked: 2, total: 5}});
  assert.equal(h.fields.progress.value, 2);
  assert.equal(h.fields.progress.max, 5);
  assert.equal(h.fields["[data-download-summary]"].textContent, "Проверено сборок: 2 / 5");
  h.ui.observe({...job, candidateProgress: {checked: 6, total: 5}});
  assert.equal(h.fields.progress.value, undefined);
  await h.click("[data-download-cancel]"); await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "cancelRunSnapshotCandidates", params: {job: "search-a"}}]);
  h.ui.observe({...job, contentTransfers: {tasks: []}, cancelRequested: true});
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  assert.equal(h.panel.hidden, false);
  h.ui.observe({...job, id: "search-b", contentTransfers: {tasks: []}});
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  h.ui.observe({...job, busy: false, cancelled: true, contentTransfers: {tasks: []}});
  assert.equal(h.panel.hidden, true);
});

test("candidate recheck is indeterminate and cancels selection intent before its exact cancel request settles", async () => {
  const h = harness();
  const job = snapshot({id: "recheck-a", kind: "run-snapshot-candidate-recheck", busy: true, cancellable: true,
    message: "Проверяем выбранную сборку… · 1 / 100", candidateProgress: {checked: 1, total: 2},
    contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(job);
  assert.equal(h.fields["[data-download-title]"].textContent, "Проверка выбранной сборки");
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-metric]"].hidden, true);
  assert.equal(h.fields["[data-download-summary]"].hidden, true);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  let finish;
  h.act = () => new Promise(resolve => {finish = resolve;});
  const cancel = h.click("[data-download-cancel]");
  assert.deepEqual(h.cancellationIntents, ["recheck-a"]);
  assert.deepEqual(h.calls, [{action: "cancelRunSnapshotCandidateRecheck", params: {job: "recheck-a"}}]);
  await h.click("[data-download-cancel]");
  assert.equal(h.calls.length, 1);
  finish({ok: true}); await cancel;
  assert.equal(h.fields["[data-download-cancel]"].disabled, true);
  h.ui.observe({...job, busy: false, contentTransfers: {tasks: []}});
  assert.equal(h.panel.hidden, true);
});

test("recheck cancellation errors permit a deliberate retry without cancelling a newer job", async () => {
  const h = harness(), job = snapshot({id: "recheck-a", kind: "run-snapshot-candidate-recheck", busy: true, cancellable: true});
  h.ui.observe(job);
  h.act = async () => {throw Error("Cancel unavailable");};
  await h.click("[data-download-cancel]");
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  let finish;
  h.act = () => new Promise(resolve => {finish = resolve;});
  const cancel = h.click("[data-download-cancel]");
  h.ui.observe({...job, id: "recheck-b"});
  finish({ok: true}); await cancel;
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  h.act = async () => ({ok: true});
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [
    {action: "cancelRunSnapshotCandidateRecheck", params: {job: "recheck-a"}},
    {action: "cancelRunSnapshotCandidateRecheck", params: {job: "recheck-a"}},
    {action: "cancelRunSnapshotCandidateRecheck", params: {job: "recheck-b"}},
  ]);
  assert.deepEqual(h.cancellationIntents, ["recheck-a", "recheck-a", "recheck-b"]);
});

test("bound search copy owns progress and invalidates selection intent before cancellation acknowledgement", async () => {
  const h = harness(), job = snapshot({id: "search-copy-a", kind: "run-snapshot-copy", copyOperation: "search",
    busy: true, cancellable: true, message: "Создаём отдельную сборку из сохранённых файлов…", contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(job);
  assert.equal(h.fields["[data-download-title]"].textContent, "Создание отдельной сборки");
  assert.equal(h.fields.progress.value, undefined);
  assert.equal(h.fields["[data-download-metric]"].hidden, true);
  assert.equal(h.fields["[data-download-details]"].hidden, true);
  let finish;
  h.act = () => new Promise(resolve => {finish = resolve;});
  const cancel = h.click("[data-download-cancel]");
  assert.deepEqual(h.searchCopyCancellationIntents, ["search-copy-a"]);
  assert.deepEqual(h.calls, [{action: "cancelRunSnapshotCopy", params: {job: "search-copy-a"}}]);
  await h.click("[data-download-cancel]"); assert.equal(h.calls.length, 1);
  finish({ok: true}); await cancel;
  h.ui.observe({...job, busy: false, contentTransfers: {tasks: []}});
  assert.equal(h.panel.hidden, true);
  assert.deepEqual(h.navigations, []);
});

test("search-copy cancellation failure and late replies never cancel a replacement job", async () => {
  const h = harness(), job = snapshot({id: "search-copy-a", kind: "run-snapshot-copy", copyOperation: "search", busy: true, cancellable: true});
  h.ui.observe(job);
  h.act = async () => {throw Error("Cancel unavailable");};
  await h.click("[data-download-cancel]");
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  let finish; h.act = () => new Promise(resolve => {finish = resolve;});
  const retry = h.click("[data-download-cancel]");
  h.ui.observe({...job, id: "search-copy-b"}); finish({ok: true}); await retry;
  assert.equal(h.fields["[data-download-cancel]"].disabled, false);
  h.act = async () => ({ok: true}); await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [
    {action: "cancelRunSnapshotCopy", params: {job: "search-copy-a"}},
    {action: "cancelRunSnapshotCopy", params: {job: "search-copy-a"}},
    {action: "cancelRunSnapshotCopy", params: {job: "search-copy-b"}},
  ]);
  assert.deepEqual(h.searchCopyCancellationIntents, ["search-copy-a", "search-copy-a", "search-copy-b"]);
});

test('guest preparation progress follows its durable operation and ignores unrelated transfer counters', async () => {
  const h = harness(), operationId = '7'.repeat(32);
  const job = snapshot({id: 'guest-a', kind: 'run-guest-preparation', operationId, busy: true, cancellable: true,
    message: 'Подготавливаем Minecraft', contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(job);
  assert.equal(h.fields['[data-download-title]'].textContent, 'Подготовка гостевой сборки');
  assert.equal(h.fields['[data-download-message]'].textContent, job.message);
  assert.equal(h.fields.progress.value, undefined);
  await h.click('[data-download-cancel]'); await h.click('[data-download-cancel]');
  assert.deepEqual(h.calls, [{action: 'cancelRunGuestPreparation', params: {operationId}}]);
  h.ui.observe({...job, busy: false, contentTransfers: {tasks: []}});
  assert.equal(h.panel.hidden, true); assert.deepEqual(h.navigations, []);
});

test('guest progress rejects a malformed operation and a failed cancel remains explicitly retryable', async () => {
  const h = harness(), operationId = '8'.repeat(32);
  const job = snapshot({id: 'guest-a', kind: 'run-guest-preparation', operationId, busy: true, cancellable: true});
  h.ui.observe({...job, operationId: '../foreign'});
  assert.equal(h.fields['[data-download-cancel]'].hidden, true);
  h.ui.observe(job); h.act = async () => {throw Error('Unavailable');};
  await h.click('[data-download-cancel]'); assert.equal(h.fields['[data-download-cancel]'].disabled, false);
  h.act = async () => ({operationId, cancelRequested: true}); await h.click('[data-download-cancel]');
  assert.equal(h.calls.length, 2); assert.equal(h.notices.length, 1);
});

test("first-run and concurrent builds share the footer and use their own component percentages", async () => {
  const h = harness(), panel = h.panel, fields = h.fields;
  const starter = {busy: true, id: "first", name: "Моя сборка", component: "Quick Skin", progress: 29};
  const second = {busy: true, id: "second", name: "<Вторая>", message: "В очереди…", progress: null};
  h.ui.observe(snapshot({builds: [starter, second]}));
  assert.equal(panel.hidden, false);
  assert.equal(fields["[data-download-count]"].textContent, "1/2");
  assert.equal(fields["[data-download-title]"].textContent, "Подготовка сборки · Моя сборка");
  assert.equal(fields["[data-download-message]"].textContent, "Quick Skin");
  assert.equal(fields["[data-download-percent]"].textContent, "29%");
  assert.equal(fields.progress.value, 29);
  assert.equal(fields["[data-download-cancel]"].hidden, true);
  await h.click("[data-download-next]");
  assert.equal(fields["[data-download-title]"].textContent, "Подготовка сборки · <Вторая>");
  assert.equal(fields["[data-download-message]"].textContent, "В очереди…");
  assert.equal(fields["[data-download-percent]"].hidden, true);
  assert.equal(fields.progress.value, undefined);
  h.ui.observe(snapshot({builds: [{...starter, busy: false, ok: true}, {...second, component: "API", progress: 58}]}));
  assert.equal(fields["[data-download-pages]"].hidden, true);
  assert.equal(fields["[data-download-percent]"].textContent, "58%");
  h.ui.observe(snapshot({builds: []}));
  assert.equal(panel.hidden, true);
});

test("a collapsed transfer keeps updating over a modal, never cancels and resets on completion", async () => {
  const h = harness(), toggle = h.fields["[data-download-toggle]"];
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({bytes: 29, total: 100})]}}));
  assert.equal(h.fields["[data-download-percent]"].textContent, "29%");
  await h.click("[data-download-toggle]");
  assert.equal(h.ui.isActive(), true);
  assert.equal(toggle.attributes["aria-expanded"], "false");
  assert.equal(toggle.title, "Показать загрузки");
  assert.equal(h.fields["#downloadProgressBody"].inert, true);
  assert.equal(h.panel.hasAttribute("data-drawer-motion"), true);
  h.dialog.open = true;
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer({bytes: 58, total: 100})]}}));
  assert.equal(h.panel.parentElement, h.dialog);
  assert.equal(toggle.attributes["aria-expanded"], "false");
  await h.click("[data-download-toggle]");
  assert.equal(toggle.attributes["aria-expanded"], "true");
  assert.equal(h.fields["[data-download-percent]"].textContent, "58%");
  assert.equal(h.fields["#downloadProgressBody"].inert, false);
  await h.click("[data-download-toggle]");
  h.ui.observe(snapshot({}));
  assert.equal(h.panel.hidden, true);
  h.ui.observe(snapshot({contentTransfers: {tasks: [transfer()]}}));
  assert.equal(h.panel.hasAttribute("data-drawer-motion"), false);
  assert.equal(toggle.attributes["aria-expanded"], "true");
  assert.deepEqual(h.calls, []);
});

test("failed creations keep retry and dismiss bound to the selected ID, without borrowing a cancellation", async () => {
  const h = harness(), fields = h.fields;
  const builds = [
    {busy: true, id: "first", name: "Активная", progress: 64},
    {busy: false, id: "broken", ok: false, name: "Другая", message: "Сервер недоступен"},
  ];
  h.ui.observe(snapshot({builds}));
  assert.equal(fields["[data-download-retry]"].attributes["data-build-retry"], "broken");
  assert.equal(fields["[data-download-dismiss]"].attributes["data-build-dismiss"], "broken");
  assert.equal(fields.progress.hidden, true);
  assert.equal(fields["[data-download-message]"].textContent, builds[1].message);
  const pending = snapshot({builds, contentTransfers: {tasks: [transfer()]}});
  h.ui.observe(pending);
  assert.equal(fields.progress.value, 1024);
  assert.equal(fields["[data-download-retry]"].hidden, true);
  assert.equal(fields["[data-download-retry]"].hasAttribute("data-build-retry"), false);
  await h.click("[data-download-next]");
  assert.equal(fields.progress.value, 64);
  assert.equal(fields["[data-download-cancel]"].hidden, true);
  await h.click("[data-download-prev]");
  await h.click("[data-download-cancel]");
  assert.deepEqual(h.calls, [{action: "transferCancel", params: {id: "file-a"}}]);
  h.ui.observe(snapshot({builds: [builds[1]]}));
  assert.equal(fields["[data-download-retry]"].hidden, false);
  assert.equal(h.ui.isActive(), false);
});

test("friend join uses the active panel, current file and measured total bytes", () => {
  const h = harness();
  const job = snapshot({busy:true, action:"play", kind:"friend-mods", message:"1/2 · api.jar",
    friendDownload:{done:2048,total:8192}});
  h.ui.observe(job);
  assert.equal(h.panel.hidden, false);
  assert.equal(h.fields["[data-download-title]"].textContent, "Доустанавливаем моды");
  assert.equal(h.fields["[data-download-message]"].textContent, "1/2 · api.jar");
  assert.equal(h.fields.progress.value, 2048);
  assert.equal(h.fields.progress.max, 8192);
  h.ui.observe({...job,busy:false});
  assert.equal(h.panel.hidden, true);
});

test("pre-game exchange shows download bytes without exposing pairing codes", () => {
  const h = harness(), job = snapshot({busy:true,kind:"friend-preflight",action:"friendPreflight",
    message:"Ожидание…",friendCode:"2345-6789-ABCD-EFGH"});
  h.ui.observe(job);
  assert.equal(h.panel.hidden,true);
  h.ui.observe({...job,message:"1/2 · api.jar",friendCode:null,friendDownload:{done:512,total:2048}});
  assert.equal(h.panel.hidden,false);
  assert.equal(h.fields["[data-download-message]"].textContent,"1/2 · api.jar");
  assert.equal(h.fields.progress.value,512);
  assert.equal(h.fields.progress.max,2048);
  h.ui.observe({...job,busy:false});
  assert.equal(h.panel.hidden,true);
});
