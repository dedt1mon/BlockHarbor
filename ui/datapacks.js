"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhDatapacksText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhDatapacksHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}


// Datapack management is local to the selected build/world. Loading this module
// makes no requests; metadata is read only after opening its panel.
(() => {
  const MAX_ZIP = 512 * 1024 ** 2;
  const RISK_WARNING = () => (bhDatapacksText("Мир может зависеть от этого датапака. После отключения или удаления мир может загрузиться с ошибкой или потерять связанные данные."));
  const OPERATIONS = {get enable() { return (bhDatapacksText("Включить")); }, get disable() { return (bhDatapacksText("Отключить")); }, get remove() { return (bhDatapacksText("Удалить")); }};
  const cleanList = value => Array.isArray(value) ? value : [];
  const needsChangeRisk = (operation, row) => operation !== "enable" || row?.worldgen === true;
  function sameTarget(data, target) {
    return data?.id === target.id && data?.scope === target.scope && String(data.world || "") === target.world;
  }
  function mayInstall(data, choices = {}) {
    return Boolean(data?.token && data.blocked !== true && data.running !== true && data.supported !== false &&
      data.compatibility?.status === "compatible" && !cleanList(data.errors).length &&
      (!data.worldgen || choices.acknowledgeRisk === true));
  }
  function jobMatches(job, request) {
    if (!job?.id || job.profile !== request.id || job.datapackScope !== request.scope || String(job.datapackWorld || "") !== request.world) return false;
    return request.token ? job.kind === "datapack-install" && job.datapackToken === request.token
      : job.kind === "datapack-change" && job.datapackName === request.name && job.datapackOperation === request.operation;
  }
  function size(value) {
    if (!Number.isFinite(value) || value < 0) return "";
    return value >= 1024 ** 2 ? (globalThis.BlockHarborI18n?.number(value / 1024 ** 2, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (value / 1024 ** 2).toFixed(1)) + (bhDatapacksText(" МБ")) : Math.max(1, Math.round(value / 1024)) + (bhDatapacksText(" КБ"));
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {sameTarget, mayInstall, jobMatches, needsChangeRisk, MAX_ZIP};
  if (typeof window === "undefined" || typeof document === "undefined") return;

  const panels = new WeakMap();
  let dialogContext = null;
  const text = value => esc(value ?? "");
  const json = (endpoint, payload) => api("/api/datapacks/" + endpoint, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  });
  const query = ctx => new URLSearchParams({id: ctx.id, scope: ctx.scope, world: ctx.world});
  const alive = ctx => !ctx.closed && ctx.host.isConnected && (!ctx.dialog || dialogContext === ctx && ctx.dialog.open);
  const button = (action, label, icon = "", attributes = "") => `<button type="button" class="btn${action === "remove" || action === "remove-shared" ? " danger" : ""}" data-datapack-action="${action}" ${attributes}>${icon ? ic(icon) : ""}${label}</button>`;
  const targetName = ctx => ctx.data?.targetLabel || (ctx.scope === "world" ? (bhDatapacksText("Мир «")) + ctx.world + "»" : (bhDatapacksText("Выбранная сборка")));
  const backupLabel = ctx => ctx.scope === "world" ? (bhDatapacksText("Создать резервную копию этого мира перед изменением")) : (bhDatapacksText("Создать копии всех миров этой сборки и точку восстановления сборки"));
  const backupChoice = ctx => `<label class="datapack-choice"><input type="checkbox" data-datapack-backup checked><span>${backupLabel(ctx)}</span></label>`;
  const riskChoice = () => (bhDatapacksText('<label class="datapack-choice"><input type="checkbox" data-datapack-risk><span>Я понимаю риск для сохранённых миров и хочу продолжить</span></label>'));
  const warnings = (values, cls = "") => cleanList(values).length ? `<div class="datapack-warnings ${cls}">${cleanList(values).map(value => `<p>${text(value)}</p>`).join("")}</div>` : "";

  function render(profile) {
    return (bhDatapacksHtml)`<section class="datapack-panel" data-datapack-panel data-datapack-id="${text(profile.id)}" data-datapack-scope="build" data-datapack-world=""><div class="empty" role="status">Читаем датапаки сборки…</div></section>`;
  }
  function makeContext(host, target, dialog = null) {
    const ctx = {id: target.id, scope: target.scope, world: String(target.world || ""), host, dialog, data: null, preview: null,
      overview: null, selectedWorld: String(target.selectedWorld || target.world || ""), page: "list", closed: false, busy: false, job: "", request: 0, timer: null, token: "", ownsJob: false};
    panels.set(host, ctx);
    host.addEventListener("click", event => click(ctx, event));
    host.addEventListener("change", event => change(ctx, event));
    if (dialog) {
      whenDialogClosed(dialog, host, () => retire(ctx));
      if (typeof MutationObserver !== "undefined" && host.parentNode) {
        ctx.observer = new MutationObserver(() => {if (!host.isConnected) retire(ctx);});
        ctx.observer.observe(host.parentNode, {childList: true});
      }
    }
    return ctx;
  }
  function retire(ctx) {
    if (ctx.closed) return;
    ctx.closed = true;
    clearTimeout(ctx.timer);
    ctx.observer?.disconnect();
    if (ctx.token && !ctx.ownsJob) json("discard", {token: ctx.token}).catch(() => {});
    if (dialogContext === ctx) dialogContext = null;
  }
  function makeDialog(target) {
    if (dialogContext) retire(dialogContext);
    modal((bhDatapacksText("Датапаки сборки")), (bhDatapacksText('<section class="datapack-panel datapack-dialog" data-datapack-dialog><div class="empty" role="status">Читаем датапаки…</div></section>')), {size: "large"});
    const host = document.querySelector("[data-datapack-dialog]");
    return dialogContext = makeContext(host, target, document.querySelector("#dialog"));
  }
  async function openWorld(id, world) {
    if (!id || !world) return;
    const ctx = makeDialog({id, scope: "world", world});
    await load(ctx);
  }
  async function openBuild(id) {
    if (!id) return;
    await load(makeDialog({id, scope: "build", world: ""}));
  }
  const indexed = (rows, value) => /^\d+$/.test(String(value)) && Number.isSafeInteger(Number(value)) ? cleanList(rows)[Number(value)] : null;
  function selectedData(ctx, row) {
    if (!row) return null;
    const overview = ctx.overview;
    return {...row, id: ctx.id, scope: "world", world: row.name, profile: overview.profile,
      targetLabel: (bhDatapacksText("Мир «")) + row.name + "» · «" + (overview.profile?.name || "") + "»",
      packs: cleanList(row.packs).filter(pack => pack.source === "world"),
      running: overview.running === true || row.running === true,
      runningReason: row.runningReason || overview.runningReason};
  }
  function selectWorld(ctx, name) {
    const row = cleanList(ctx.overview?.worlds).find(world => world.name === name);
    ctx.selectedWorld = row?.name || "";
    ctx.scope = "world";
    ctx.world = ctx.selectedWorld;
    ctx.data = selectedData(ctx, row);
  }
  function sharedManaged(row) {
    // Overview rows are read-only from a world's perspective. Their separate
    // global action still re-fetches the writable build state before review.
    return row?.canRemoveFromBuild !== false && row?.source === "build" && /\.zip(?:\.disabled)?$/.test(row.name || "") && /^[a-f0-9]{64}$/.test(row.sha256 || "");
  }
  function error(ctx, message) {
    if (!alive(ctx)) return;
    const target = ctx.host.querySelector("[data-datapack-error]");
    if (target) {target.textContent = message; target.hidden = !message;}
    else ctx.host.innerHTML = `<div class="datapack-error" role="alert">${text(message)}</div><div class="actions">${button("reload", (bhDatapacksText("Повторить")), "refresh")}</div>`;
  }
  function compatibility(data) {
    const value = data?.compatibility;
    return `<span class="datapack-compatibility" data-status="${text(value?.status || "unconfirmed")}">${text(value?.message || (bhDatapacksText("Совместимость не подтверждена")))}</span>`;
  }
  function packMarkup(ctx, row, index, worldIndex = null) {
    const shared = worldIndex === null;
    const world = shared ? null : indexed(ctx.overview?.worlds, worldIndex);
    const readonly = shared || row.source !== "world" || row.readOnly === true || row.canChange === false;
    const blocked = ctx.overview?.running || world?.running || world?.supported === false;
    const stateLabel = row.enabled === false ? (bhDatapacksText("Файл отключён")) : shared
      ? row.applicationStatus === "unconfirmed" ? (bhDatapacksText("Применение не подтверждено")) : (bhDatapacksText("Общий пакет")) : (bhDatapacksText("Установлен"));
    const attributes = `data-datapack-index="${index}"${shared ? "" : ` data-datapack-world-index="${worldIndex}"`} ${blocked ? "disabled" : ""}`;
    const controls = shared
      ? sharedManaged(row) ? (row.enabled === false ? button("enable-shared", (bhDatapacksText("Включить для всех миров")), "check", attributes) : "") + button("remove-shared", (bhDatapacksText("Удалить из всех миров")), "trash", attributes) : (bhDatapacksText('<span class="pill">Конфигурация автора</span>'))
      : readonly ? (bhDatapacksText('<span class="pill">Только чтение</span>'))
      : (row.enabled === false ? button("enable", (bhDatapacksText("Включить")), "check", attributes) : "") + button("remove", (bhDatapacksText("Удалить")), "trash", attributes);
    return `<article class="datapack-row${row.enabled === false ? " is-disabled" : ""}"><div class="datapack-row-info"><strong>${text(row.name || row.filename)}</strong>${row.description ? `<span>${text(row.description)}</span>` : ""}<small>${stateLabel}${size(row.size) ? " · " + text(size(row.size)) : ""}${row.worldgen ? (bhDatapacksText(" · Генерация мира")) : ""}</small>${compatibility(row)}${row.reason && !sharedManaged(row) ? `<small>${text(row.reason)}</small>` : ""}</div><div class="datapack-row-actions">${controls}</div></article>`;
  }
  function inlineWorldMarkup(ctx, world, index) {
    const rows = cleanList(world.packs).filter(row => row.source === "world");
    const blocked = ctx.overview.running || world.running || world.supported === false;
    const attr = `data-datapack-world-index="${index}"`;
    const removable = rows.some(row => !row.readOnly && row.canChange !== false);
    const options = rows.map((row, i) => `<option value="${i}" ${row.readOnly || row.canChange === false ? "disabled" : ""}>${text(row.name)}${row.enabled === false ? " · " + text(bhDatapacksText("Файл отключён")) : ""}</option>`).join("");
    const name = text(world.name);
    return `<article class="datapack-world" ${attr}>
      <div class="datapack-world-bar">
        <h3>${ic("layers")}${name}</h3>
        <div class="actions">
          ${button("pick", text(bhDatapacksText("Добавить датапак")), "plus", attr + (blocked ? " disabled" : ""))}
          ${button("remove", text(bhDatapacksText("Удалить датапак")), "trash", attr + (blocked || !removable ? " disabled" : ""))}
        </div>
      </div>
      ${rows.length > 1 ? `<select class="field" data-world-pack aria-label="${text(bhDatapacksText("Датапаки"))} · ${name}">${options}</select>` :
        `<p class="datapack-world-empty">${rows.length ? text(rows[0].name) + (rows[0].enabled === false ? " · " + text(bhDatapacksText("Файл отключён")) : "") : text(bhDatapacksText("Нет датапаков"))}</p>`}
      ${warnings(world.reason ? [world.reason] : world.warnings)}
    </article>`;
  }
  function worldMarkup(ctx, world, index) {
    const selected = ctx.selectedWorld === world.name;
    const rows = cleanList(world.packs).filter(row => row.source === "world");
    return `<article class="datapack-world${selected ? " selected" : ""}" data-datapack-world-index="${index}"><button type="button" class="datapack-world-select" data-datapack-action="select-world" data-datapack-world-index="${index}" aria-pressed="${selected}"><span class="datapack-world-symbol" aria-hidden="true">${ic("layers")}</span><strong>${text(world.name)}</strong><span class="datapack-world-check" aria-hidden="true">${selected ? ic("check") : ""}</span></button>${world.supported === false ? warnings([world.reason || (bhDatapacksText("Не удалось прочитать этот мир."))], "datapack-blocked") : ""}${warnings(world.warnings)}<div class="datapack-world-packs">${rows.map((row, packIndex) => packMarkup(ctx, row, packIndex, index)).join("") || (bhDatapacksText('<p class="datapack-world-empty">Датапаков нет</p>'))}</div></article>`;
  }
  function paintDialog(ctx) {
    if (!alive(ctx) || !ctx.overview) return;
    const overview = ctx.overview;
    selectWorld(ctx, ctx.selectedWorld);
    ctx.page = "list";
    ctx.row = null;
    ctx.operation = "";
    const unavailable = !ctx.data || ctx.data.supported === false || ctx.data.running;
    const running = overview.running ? [overview.runningReason || (bhDatapacksText("Выйди из Minecraft этой сборки перед изменением датапаков."))] : [];
    const shared = cleanList(overview.sharedPacks);
    ctx.host.innerHTML = (bhDatapacksHtml)`<div class="datapack-heading"><div>${ctx.dialog ? "" : (bhDatapacksText("<h2>Датапаки сборки</h2>"))}<p class="datapack-target">${text(overview.targetLabel)}</p></div><div class="actions">${button("pick", (bhDatapacksText("Добавить")), "plus", `${unavailable ? "disabled" : ""}${!ctx.selectedWorld ? (bhDatapacksText(' title="Выбери мир в списке"')) : ""}`)}${button("reload", (bhDatapacksText("Обновить")), "refresh")}</div></div>
      ${warnings(running)}${warnings(overview.warnings)}<div class="datapack-world-list" aria-label="Миры сборки">${cleanList(overview.worlds).map((world, index) => worldMarkup(ctx, world, index)).join("") || (bhDatapacksText('<div class="empty">В этой сборке пока нет сохранённых миров.</div>'))}</div>
      ${shared.length ? (bhDatapacksHtml)`<section class="datapack-shared"><h3>Общие пакеты сборки</h3><div class="datapack-list">${shared.map((row, index) => packMarkup(ctx, row, index)).join("")}</div></section>` : ""}
      <p class="datapack-error" data-datapack-error role="alert" hidden></p><input type="file" data-datapack-file accept=".zip,application/zip" hidden>`;
  }
  function paintList(ctx) {
    if (ctx.dialog) return paintDialog(ctx);
    if (!alive(ctx) || !ctx.overview) return;
    const overview = ctx.overview;
    selectWorld(ctx, ctx.selectedWorld);
    ctx.page = "list";
    ctx.row = null;
    ctx.operation = "";
    const running = overview.running ? [overview.runningReason || bhDatapacksText("Выйди из Minecraft этой сборки перед изменением датапаков.")] : [];
    const shared = cleanList(overview.sharedPacks);
    ctx.host.innerHTML = `${warnings(running)}${warnings(overview.warnings)}
      <div class="datapack-world-list">${cleanList(overview.worlds).map((world, index) => inlineWorldMarkup(ctx, world, index)).join("") ||
        '<div class="empty">' + text(bhDatapacksText("Сохранённых миров пока нет. Здесь появятся миры, созданные в этой сборке.")) + '</div>'}</div>
      ${shared.length ? `<details class="datapack-shared"><summary>${text(bhDatapacksText("Общие пакеты сборки"))}</summary><div class="datapack-list">${shared.map((row, index) => packMarkup(ctx, row, index)).join("")}</div></details>` : ""}
      <p class="datapack-error" data-datapack-error role="alert" hidden></p><input type="file" data-datapack-file accept=".zip,application/zip" hidden>`;
  }
  async function load(ctx) {
    if (!alive(ctx) || ctx.busy) return;
    const request = ++ctx.request;
    if (ctx.page !== "list") ctx.page = "loading";
    try {
      const data = await api("/api/datapacks/worlds?" + new URLSearchParams({id: ctx.id}));
      if (!alive(ctx) || request !== ctx.request || ctx.busy || !["list", "loading"].includes(ctx.page)) return;
      const worlds = cleanList(data?.worlds);
      if (data?.id !== ctx.id || data?.profile?.id !== ctx.id || !Array.isArray(data.worlds) ||
          worlds.some(row => typeof row.name !== "string" || !row.name) || new Set(worlds.map(row => row.name)).size !== worlds.length) {
        throw Error((bhDatapacksText("Ответ относится к другой сборке или миру. Открой датапаки ещё раз.")));
      }
      ctx.overview = data;
      paintList(ctx);
      return data;
    } catch (failure) {if (request === ctx.request) error(ctx, failure.message);}
  }
  function mount() {
    for (const host of document.querySelectorAll("[data-datapack-panel]")) {
      if (!panels.has(host)) load(makeContext(host, {id: host.dataset.datapackId, scope: host.dataset.datapackScope, world: host.dataset.datapackWorld}));
    }
  }
  function previewMarkup(ctx) {
    const data = ctx.preview;
    return (bhDatapacksHtml)`<div class="datapack-heading"><div><h2>Проверка перед установкой</h2><p class="datapack-target">${text(data.targetLabel)}</p></div></div><div class="datapack-review-file"><strong>${text(data.name)}</strong><span>${text(size(data.size))}${data.worldgen ? (bhDatapacksText(" · Генерация мира")) : ""}</span><p>${text(data.description || "")}</p>${compatibility(data)}</div>
      ${warnings(data.errors, "datapack-blocked")}${warnings(data.warnings)}
      ${data.running ? warnings([data.runningReason || (bhDatapacksText("Выйди из Minecraft этой сборки перед изменением датапаков."))]) : ""}
      ${data.blocked || data.compatibility?.status !== "compatible" ? (bhDatapacksText('<p class="datapack-blocked-note">Установка недоступна. Исправь указанные причины и выбери пакет заново.</p>')) : `${backupChoice(ctx)}${data.worldgen ? riskChoice() : ""}`}
      <p class="datapack-error" data-datapack-error role="alert" hidden></p><div class="datapack-footer"><span>Назначение: ${text(data.targetLabel)}</span><div class="actions">${button("back", (bhDatapacksText("Отмена")))}${button("install", (bhDatapacksText("Установить датапак")), "download", 'data-datapack-confirm disabled')}</div></div>`;
  }
  function refreshConfirm(ctx) {
    if (!alive(ctx)) return;
    const confirm = ctx.host.querySelector("[data-datapack-confirm]");
    if (!confirm) return;
    const choices = {acknowledgeRisk: ctx.host.querySelector("[data-datapack-risk]")?.checked === true};
    confirm.disabled = ctx.busy || (ctx.page === "preview" ? !mayInstall(ctx.preview, choices) :
      ctx.operation === "enable" && ctx.row?.compatibility?.status !== "compatible" || needsChangeRisk(ctx.operation, ctx.row) && !choices.acknowledgeRisk);
  }
  async function previewFile(origin, file) {
    if (!file || !alive(origin) || origin.busy || origin.page !== "list" || !origin.data || origin.scope !== "world" || !origin.world || origin.data.supported === false || origin.data.running) return;
    if (!/\.zip$/i.test(file.name) || !Number.isSafeInteger(file.size) || file.size <= 0 || file.size > MAX_ZIP) return error(origin, (bhDatapacksText("Выбери ZIP-архив датапака размером до 512 МБ.")));
    const ctx = origin;
    ctx.busy = true;
    ctx.page = "loading";
    const request = ++ctx.request;
    ctx.host.innerHTML = (bhDatapacksHtml)`<div class="datapack-heading"><div><h2>Проверяем датапак…</h2><p class="datapack-target">${text(targetName(ctx))}</p><p>${text(file.name)}</p></div></div><p role="status">Читаем pack.mcmeta, проверяем совместимость и конфликты имён.</p><div class="actions">${button("back", (bhDatapacksText("Отмена")))}</div>`;
    try {
      const data = await api("/api/datapacks/preview?" + query(ctx) + "&name=" + encodeURIComponent(file.name), {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file});
      if (!alive(ctx) || request !== ctx.request) {if (data?.token) json("discard", {token: data.token}).catch(() => {}); return;}
      if (!sameTarget(data, ctx) || typeof data.token !== "string" || !data.token) {
        if (data?.token) json("discard", {token: data.token}).catch(() => {});
        throw Error((bhDatapacksText("Предпросмотр относится к другой сборке или миру. Выбери файл ещё раз.")));
      }
      ctx.token = data.token;
      ctx.preview = data;
      ctx.page = "preview";
      ctx.busy = false;
      // Choosing a normal local ZIP is the install action. Generation changes
      // still need an explicit decision, never synthesize acknowledgement.
      if (!ctx.dialog && mayInstall(data)) return await submit(ctx, true);
      ctx.host.innerHTML = previewMarkup(ctx);
      refreshConfirm(ctx);
    } catch (failure) {
      if (alive(ctx) && request === ctx.request) {
        ctx.busy = false;
        ctx.host.innerHTML = `<div class="datapack-error" role="alert">${text(failure.message)}</div><div class="actions">${button("back", (bhDatapacksText("Вернуться к датапакам")), "back")}</div>`;
      }
    }
  }
  async function back(ctx) {
    if (!alive(ctx) || ctx.ownsJob) return;
    if (ctx.fromWorldList) return closeDialog();
    ++ctx.request;
    ctx.busy = false;
    if (ctx.token) {json("discard", {token: ctx.token}).catch(() => {}); ctx.token = "";}
    ctx.preview = null;
    ctx.row = null;
    ctx.operation = "";
    ctx.page = "loading";
    // Retire the cancelled confirmation before the network round trip. An old
    // enabled button must not remain actionable while its overview is loading.
    ctx.host.innerHTML = (bhDatapacksText('<div class="empty" role="status">Читаем миры сборки…</div>'));
    await load(ctx);
  }
  function reviewChange(origin, row, operation) {
    if (!alive(origin) || origin.busy || row.readOnly || row.canChange === false || origin.data?.running || origin.data?.supported === false && !(origin.scope === "build" && operation !== "enable")) return;
    const ctx = origin.dialog ? origin : makeDialog(origin);
    ctx.fromWorldList = !origin.dialog;
    if (!ctx.data) ctx.data = origin.data;
    if (!ctx.overview) ctx.overview = origin.overview;
    ++ctx.request;
    ctx.page = "change";
    ctx.operation = operation;
    ctx.row = row;
    ctx.host.innerHTML = `<div class="datapack-heading"><div><h2>${ctx.scope === "build" ? operation === "remove" ? (bhDatapacksText("Удалить датапак из всех миров?")) : (bhDatapacksText("Включить датапак для всех миров?")) : OPERATIONS[operation] + (bhDatapacksText(" датапак?"))}</h2><p class="datapack-target">${text(targetName(ctx))}</p></div></div><div class="datapack-review-file"><strong>${text(row.name)}</strong>${compatibility(row)}</div>${operation === "enable" ? (bhDatapacksText('<p>Пакет будет доступен при следующей загрузке мира.</p>')) : `<div class="datapack-warnings"><p>${RISK_WARNING()}</p></div>`}${backupChoice(ctx)}${needsChangeRisk(operation, row) ? riskChoice() : ""}<p class="datapack-error" data-datapack-error role="alert" hidden></p><div class="datapack-footer"><span>${text(targetName(ctx))}</span><div class="actions">${button("back", (bhDatapacksText("Отмена")))}${button("confirm-change", OPERATIONS[operation], operation === "remove" ? "trash" : "check", "data-datapack-confirm disabled" + (operation === "remove" ? " data-datapack-removal" : ""))}</div></div>`;
    refreshConfirm(ctx);
  }
  async function reviewSharedChange(origin, listed, operation) {
    const ctx = origin.dialog ? origin : makeDialog(origin);
    if (!ctx.overview) ctx.overview = origin.overview;
    const request = ++ctx.request;
    ctx.busy = true;
    ctx.page = "loading";
    ctx.host.innerHTML = (bhDatapacksText('<div class="empty" role="status">Проверяем общий пакет…</div><div class="actions">')) + button("back", (bhDatapacksText("Отмена"))) + '</div>';
    try {
      const data = await api("/api/datapacks/state?" + new URLSearchParams({id: ctx.id, scope: "build", world: ""}));
      if (!alive(ctx) || request !== ctx.request) return;
      if (!sameTarget(data, {id: ctx.id, scope: "build", world: ""})) throw Error((bhDatapacksText("Ответ относится к другой сборке. Открой датапаки ещё раз.")));
      const matches = cleanList(data.packs).filter(row => row.source === "build" && row.name === listed.name && row.sha256 === listed.sha256);
      if (matches.length !== 1) throw Error((bhDatapacksText("Датапак изменился после открытия списка. Проверь актуальный файл и выбери действие заново.")));
      const row = matches[0];
      if (row.readOnly || row.canChange === false) throw Error(row.reason || (bhDatapacksText("Этот датапак сохраняется как часть авторской конфигурации.")));
      if (data.running || operation === "enable" && data.supported === false) throw Error(data.runningReason || data.reason || (bhDatapacksText("Изменение датапаков сейчас недоступно.")));
      ctx.busy = false;
      ctx.scope = "build";
      ctx.world = "";
      ctx.data = data;
      reviewChange(ctx, row, operation);
    } catch (failure) {
      if (alive(ctx) && request === ctx.request) {
        ctx.busy = false;
        paintList(ctx);
        error(ctx, failure.message);
      }
    }
  }
  function paintBusy(ctx, message = (bhDatapacksText("Подготавливаем изменение…"))) {
    if (!alive(ctx)) return;
    ctx.page = "busy";
    ctx.host.innerHTML = (bhDatapacksHtml)`<div class="datapack-heading"><div><h2>Сохраняем датапаки</h2><p class="datapack-target">${text(targetName(ctx))}</p></div></div><div class="datapack-progress" role="status"><progress></progress><p data-datapack-message>${text(message)}</p></div><p class="datapack-footnote">Можно закрыть это окно: подтверждённая операция продолжится в лаунчере.</p><p class="datapack-error" data-datapack-error role="alert" hidden></p>`;
  }
  function rememberJob(job) {
    if (typeof acceptedJobGeneration !== "undefined") acceptedJobGeneration++;
    if (typeof lastJob !== "undefined") lastJob = job.id;
    window.DownloadProgressUI?.remember(job.id, "datapacks");
  }
  async function acceptJob(ctx, job) {
    if (!jobMatches(job, ctx.mutation)) throw Error((bhDatapacksText("Лаунчер вернул другую операцию. Обнови список датапаков перед дальнейшими действиями.")));
    ctx.job = job.id;
    ctx.ownsJob = true;
    rememberJob(job);
    if (!alive(ctx)) return;
    await processJob(ctx, job);
  }
  async function processJob(ctx, job) {
    if (!alive(ctx)) return retire(ctx);
    if (job.id !== ctx.job || !jobMatches(job, ctx.mutation)) {
      ctx.busy = false;
      ctx.ownsJob = false;
      ctx.token = "";
      error(ctx, (bhDatapacksText("Лаунчер уже выполняет другую операцию. Результат предыдущей можно проверить в уведомлениях; обнови список датапаков.")));
      ctx.host.insertAdjacentHTML("beforeend", `<div class="actions">${button("reload", (bhDatapacksText("Обновить список")), "refresh")}</div>`);
      return;
    }
    if (job.busy) {
      ctx.host.querySelector("[data-datapack-message]").textContent = job.message || (bhDatapacksText("Сохраняем изменения…"));
      ctx.timer = setTimeout(() => poll(ctx), 600);
      return;
    }
    ctx.busy = false;
    ctx.ownsJob = false;
    if (ctx.token) json("discard", {token: ctx.token}).catch(() => {});
    ctx.token = "";
    ctx.preview = null;
    window.BuildCareUI?.invalidate(ctx.id);
    if (job.ok) {
      notice(ctx.dialog && !ctx.fromWorldList && job.message ? job.message : bhDatapacksText("Датапаки сохранены."));
      if (ctx.fromWorldList) closeDialog();
      try {await refresh();} catch (failure) {notice(failure.message, true);}
      if (alive(ctx)) await load(ctx);
    } else {
      await load(ctx);
      error(ctx, job.message || (bhDatapacksText("Изменение не завершено. Проверь список датапаков перед повторной попыткой.")));
    }
  }
  async function poll(ctx) {
    if (!alive(ctx)) return retire(ctx);
    try {await processJob(ctx, await api("/api/job"));}
    catch (failure) {
      if (!alive(ctx)) return;
      error(ctx, (bhDatapacksText("Не удалось узнать состояние операции. ")) + failure.message);
      ctx.timer = setTimeout(() => poll(ctx), 2000);
    }
  }
  async function submit(ctx, direct = false) {
    if (!alive(ctx) || ctx.busy || !["preview", "change"].includes(ctx.page)) return;
    const choices = {backup: direct || ctx.host.querySelector("[data-datapack-backup]")?.checked === true,
      acknowledgeRisk: ctx.host.querySelector("[data-datapack-risk]")?.checked === true};
    const install = ctx.page === "preview";
    if (!install && (!ctx.row || !Object.hasOwn(OPERATIONS, ctx.operation))) return;
    if (install ? !mayInstall(ctx.preview, choices) :
      ctx.operation === "enable" && ctx.row?.compatibility?.status !== "compatible" || needsChangeRisk(ctx.operation, ctx.row) && !choices.acknowledgeRisk) return;
    const target = {id: ctx.id, scope: ctx.scope, world: ctx.world};
    const payload = install ? {token: ctx.token, ...choices}
      : {...target, name: ctx.row.name, operation: ctx.operation, expectedSha256: ctx.row.sha256, ...choices};
    ctx.mutation = install ? {...target, token: ctx.token} : {...target, name: ctx.row.name, operation: ctx.operation};
    ++ctx.request;
    ctx.busy = true;
    // The worker can own the token even if its HTTP response is lost. Closing
    // during submission must not discard the source out from under that job.
    ctx.ownsJob = true;
    paintBusy(ctx);
    try {await acceptJob(ctx, await json(install ? "install" : "change", payload));}
    catch (failure) {
      if (failure.connection) {
        try {
          const job = await api("/api/job");
          if (jobMatches(job, ctx.mutation)) {await acceptJob(ctx, job); return;}
        } catch {}
        if (alive(ctx)) {
          error(ctx, (bhDatapacksText("Ответ на подтверждение потерян. Не отправляем операцию повторно: проверь её результат в уведомлениях и заново открой список датапаков.")));
        }
      } else {
        ctx.ownsJob = false;
        ctx.busy = false;
        if (!alive(ctx)) {if (ctx.token) json("discard", {token: ctx.token}).catch(() => {}); return;}
        await back(ctx);
        error(ctx, failure.message);
      }
    }
  }
  async function click(ctx, event) {
    const control = event.target.closest("[data-datapack-action]");
    if (!alive(ctx) || control?.disabled) return;
    const action = control?.dataset.datapackAction;
    try {
      if (action === "back") return await back(ctx);
      if (ctx.busy) return;
      if (action === "reload" && !["preview", "change"].includes(ctx.page)) return await load(ctx);
      if (action === "install" && ctx.page === "preview" || action === "confirm-change" && ctx.page === "change") return await submit(ctx);
      if (ctx.page !== "list") return;
      if (!ctx.dialog && (action === "pick" || action === "remove")) {
        const card = control.closest("article[data-datapack-world-index]");
        const world = indexed(ctx.overview?.worlds, card?.dataset.datapackWorldIndex);
        if (!world || ctx.overview.running || world.running || world.supported === false) return;
        selectWorld(ctx, world.name);
        if (action === "pick") {
          const picker = ctx.host.querySelector("[data-datapack-file]");
          picker.dataset.worldName = world.name;
          picker.click();
        } else {
          const packs = cleanList(world.packs).filter(row => row.source === "world");
          const row = indexed(packs, card.querySelector("[data-world-pack]")?.value ?? "0");
          if (row && !row.readOnly && row.canChange !== false) reviewChange(ctx, row, "remove");
        }
        return;
      }
      if (ctx.dialog) {
        if (action === "select-world" || !control) {
          const card = event.target.closest("[data-datapack-world-index]");
          const row = indexed(ctx.overview?.worlds, card?.dataset.datapackWorldIndex);
          if (row) {
            selectWorld(ctx, row.name);
            paintList(ctx);
            if (action === "select-world") ctx.host.querySelector(`[data-datapack-action="select-world"][data-datapack-world-index="${Number(card.dataset.datapackWorldIndex)}"]`)?.focus?.({preventScroll: true});
          }
          return;
        }
        if (action === "pick" && ctx.data && ctx.scope === "world" && ctx.world && ctx.data.supported !== false && !ctx.data.running) return ctx.host.querySelector("[data-datapack-file]")?.click();
      }
      if (action === "remove-shared" || action === "enable-shared") {
        const row = indexed(ctx.overview?.sharedPacks, control.dataset.datapackIndex);
        if (sharedManaged(row) && !ctx.overview?.running) return await reviewSharedChange(ctx, row, action === "remove-shared" ? "remove" : "enable");
        return;
      }
      if (Object.hasOwn(OPERATIONS, action)) {
        const world = indexed(ctx.overview?.worlds, control.dataset.datapackWorldIndex);
        const row = indexed(cleanList(world?.packs).filter(pack => pack.source === "world"), control.dataset.datapackIndex);
        if (world && row) {
          selectWorld(ctx, world.name);
          reviewChange(ctx, row, action);
        }
      }
    } catch (failure) {error(ctx, failure.message);}
  }
  async function change(ctx, event) {
    const input = event.target;
    if (!alive(ctx)) return;
    if (input.matches("[data-datapack-file]")) {
      if (!ctx.dialog && (!input.dataset.worldName || input.dataset.worldName !== ctx.world)) return;
      const file = input.files?.[0];
      input.value = "";
      return previewFile(ctx, file);
    }
    if (input.matches("[data-datapack-risk]")) refreshConfirm(ctx);
  }
  document.addEventListener("click", event => {
    const control = event.target.closest("[data-build-datapacks]");
    if (!control || control.disabled) return;
    const id = control.closest("[data-care-pid]")?.dataset.carePid;
    const opened = openBuild(id);
    opened.catch(failure => notice(failure.message, true));
  });
  window.DatapacksUI = {render, mount, openWorld, openBuild};
})();
