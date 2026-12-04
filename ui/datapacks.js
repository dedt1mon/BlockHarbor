"use strict";

// Datapack management is local to the selected build/world. Loading this module
// makes no requests; metadata is read only after opening its panel.
(() => {
  const MAX_ZIP = 512 * 1024 ** 2;
  const RISK_WARNING = "Мир может зависеть от этого датапака. После отключения или удаления мир может загрузиться с ошибкой или потерять связанные данные.";
  const OPERATIONS = {enable: "Включить", disable: "Отключить", remove: "Удалить"};
  const cleanList = value => Array.isArray(value) ? value : [];
  const needsChangeRisk = (operation, row) => operation !== "enable" || row?.worldgen === true;
  function sameTarget(data, target) {
    return data?.id === target.id && data?.scope === target.scope && String(data.world || "") === target.world;
  }
  function mayInstall(data, choices = {}) {
    return Boolean(data?.token && data.blocked !== true && data.running !== true && data.supported !== false &&
      data.compatibility?.status === "compatible" && !cleanList(data.errors).length &&
      (!data.paxiConsentRequired || choices.consentPaxi === true) && (!data.worldgen || choices.acknowledgeRisk === true));
  }
  function jobMatches(job, request) {
    if (!job?.id || job.profile !== request.id || job.datapackScope !== request.scope || String(job.datapackWorld || "") !== request.world) return false;
    return request.token ? job.kind === "datapack-install" && job.datapackToken === request.token
      : job.kind === "datapack-change" && job.datapackName === request.name && job.datapackOperation === request.operation;
  }
  function size(value) {
    if (!Number.isFinite(value) || value < 0) return "";
    return value >= 1024 ** 2 ? (value / 1024 ** 2).toFixed(1) + " МБ" : Math.max(1, Math.round(value / 1024)) + " КБ";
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
  const button = (action, label, icon = "", attributes = "") => `<button type="button" class="btn" data-datapack-action="${action}" ${attributes}>${icon ? ic(icon) : ""}${label}</button>`;
  const targetName = ctx => ctx.data?.targetLabel || (ctx.scope === "world" ? "Мир «" + ctx.world + "»" : "Выбранная сборка");
  const backupLabel = ctx => ctx.scope === "world" ? "Создать резервную копию этого мира перед изменением" : "Создать копии всех миров этой сборки и точку восстановления сборки";
  const backupChoice = ctx => `<label class="datapack-choice"><input type="checkbox" data-datapack-backup checked><span>${backupLabel(ctx)}</span></label>`;
  const riskChoice = () => '<label class="datapack-choice"><input type="checkbox" data-datapack-risk><span>Я понимаю риск для сохранённых миров и хочу продолжить</span></label>';
  const warnings = (values, cls = "") => cleanList(values).length ? `<div class="datapack-warnings ${cls}">${cleanList(values).map(value => `<p>${text(value)}</p>`).join("")}</div>` : "";

  function render(profile) {
    return `<section class="datapack-panel" data-datapack-panel data-datapack-id="${text(profile.id)}" data-datapack-scope="build" data-datapack-world=""><div class="empty" role="status">Читаем датапаки сборки…</div></section>`;
  }
  function makeContext(host, target, dialog = null) {
    const ctx = {id: target.id, scope: target.scope, world: String(target.world || ""), host, dialog, data: null, preview: null,
      selectedWorld: String(target.selectedWorld || target.world || ""), page: "list", closed: false, busy: false, job: "", request: 0, timer: null, token: "", ownsJob: false};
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
    modal("Датапаки", '<section class="datapack-panel datapack-dialog" data-datapack-dialog><div class="empty" role="status">Читаем датапаки…</div></section>', {size: "large"});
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
  async function switchScope(ctx, scope) {
    if (!alive(ctx) || ctx.busy || ctx.page !== "list" || !["world", "build"].includes(scope) || scope === "world" && !ctx.selectedWorld) return;
    ++ctx.request;
    ctx.scope = scope;
    ctx.world = scope === "world" ? ctx.selectedWorld : "";
    ctx.data = null;
    ctx.host.innerHTML = '<div class="empty" role="status">Читаем датапаки…</div>';
    return load(ctx);
  }
  function scopePicker(ctx) {
    return `<div class="datapack-scopes" role="group" aria-label="Область датапаков">${button("scope-world", "Этот мир", "", `aria-pressed="${ctx.scope === "world"}" ${ctx.selectedWorld ? `title="${text(ctx.selectedWorld)}"` : 'disabled title="Сначала выбери мир"'}`)}${button("scope-build", "Все миры этой сборки", "", `aria-pressed="${ctx.scope === "build"}"`)}</div>`;
  }
  function inheritedManaged(ctx, row) {
    // World state intentionally marks inherited rows read-only. A removal is
    // reviewed only after fetching the writable build state and matching its
    // filename and fingerprint, never by changing those flags locally.
    return ctx.scope === "world" && row.source === "build" && /\.zip(?:\.disabled)?$/.test(row.name || "") && /^[a-f0-9]{64}$/.test(row.sha256 || "");
  }
  function error(ctx, message) {
    if (!alive(ctx)) return;
    const target = ctx.host.querySelector("[data-datapack-error]");
    if (target) {target.textContent = message; target.hidden = !message;}
    else ctx.host.innerHTML = `<div class="datapack-error" role="alert">${text(message)}</div><div class="actions">${button("reload", "Повторить", "refresh")}</div>`;
  }
  function compatibility(data) {
    const value = data?.compatibility;
    return `<span class="datapack-compatibility" data-status="${text(value?.status || "unconfirmed")}">${text(value?.message || "Совместимость не подтверждена")}</span>`;
  }
  function packMarkup(ctx, row, index) {
    const inherited = ctx.scope === "world" && row.source !== "world";
    const readonly = inherited || row.readOnly === true || row.canChange === false;
    const origin = inherited ? "Для всех миров этой сборки" : row.source === "root" || row.source === "configured" ? "Из конфигурации сборки" : ctx.scope === "world" ? "Только этот мир" : "Для всех миров этой сборки";
    const stateLabel = ctx.scope === "world" && row.source === "world" ? row.enabled === false ? "Файл отключён" : "Установлен"
      : row.enabled === false ? "Отключён" : ctx.scope === "build" && ctx.data?.paxi?.status !== "ready"
        ? ctx.data?.paxi?.status === "missing" ? "Ожидает Paxi" : "Применение не подтверждено" : "Включён";
    const blocked = ctx.data?.running || ctx.data?.supported === false;
    const attributes = `data-datapack-index="${index}" ${blocked ? "disabled" : ""}`;
    const controls = readonly
      ? '<span class="pill">' + (inherited ? "Из сборки" : "Конфигурация автора") + "</span>" + (inheritedManaged(ctx, row) ? button("remove", "Удалить", "trash", attributes) : "")
      : button(row.enabled === false ? "enable" : "disable", row.enabled === false ? "Включить" : "Отключить", row.enabled === false ? "check" : "close", attributes) + button("remove", "Удалить", "trash", attributes);
    return `<article class="datapack-row${row.enabled === false ? " is-disabled" : ""}"><div class="datapack-row-info"><strong>${text(row.name || row.filename)}</strong><span>${text(row.description || row.filename || "")}</span><small>${text(origin)} · ${stateLabel}${size(row.size) ? " · " + text(size(row.size)) : ""}${row.worldgen ? " · Генерация мира" : ""}</small>${compatibility(row)}${row.reason && !inheritedManaged(ctx, row) ? `<small>${text(row.reason)}</small>` : ""}</div><div class="datapack-row-actions">${controls}</div></article>`;
  }
  function paintList(ctx) {
    if (!alive(ctx) || !ctx.data) return;
    const data = ctx.data, rows = cleanList(data.packs);
    ctx.page = "list";
    const local = rows.map((row, index) => ({row, index})).filter(({row}) => ctx.scope !== "world" || row.source === "world");
    const inherited = rows.map((row, index) => ({row, index})).filter(({row}) => ctx.scope === "world" && row.source !== "world");
    const intro = ctx.scope === "world" ? "Пакеты устанавливаются только в этот мир. Дополнительный мод не нужен." : "Для всех существующих и новых миров этой сборки. Пакеты применятся при следующей загрузке мира.";
    const running = data.running ? [data.runningReason || "Выйди из Minecraft этой сборки перед изменением датапаков."] : [];
    ctx.host.innerHTML = `${scopePicker(ctx)}<div class="datapack-heading"><div><h2>${ctx.scope === "world" ? "Датапаки мира" : "Датапаки сборки"}</h2><p class="datapack-target">${text(data.targetLabel)}</p><p>${intro}</p></div><div class="actions">${button("worlds", "Выбрать мир", "layers")}${button("pick", "Добавить", "plus", `${data.supported === false || data.running ? "disabled" : ""}`)}${button("reload", "Обновить", "refresh")}</div></div>
      ${warnings(running)}${data.supported === false ? warnings([data.paxi?.status === "unsupported" ? "В этой сборке датапаки можно добавить в отдельный мир. Нажми «Выбрать мир»." : data.reason || data.paxi?.message || "Не удалось подготовить установку датапаков."]) : ""}
      ${ctx.scope === "build" && data.paxi?.status === "missing" ? `<div class="datapack-note"><strong>Для работы нужен Paxi</strong><p>${text(data.paxi.message || "Перед установкой датапака лаунчер предложит добавить совместимый Paxi и необходимые зависимости. Ты сможешь подтвердить или отменить установку.")}</p></div>` : ""}
      ${warnings(data.warnings)}<div class="datapack-list">${local.map(({row, index}) => packMarkup(ctx, row, index)).join("") || '<div class="empty">Датапаки пока не добавлены.</div>'}</div>
      ${inherited.length ? `<section class="datapack-inherited"><h3>Для всех миров этой сборки</h3><div class="datapack-list">${inherited.map(({row, index}) => packMarkup(ctx, row, index)).join("")}</div></section>` : ""}
      ${ctx.scope === "world" ? '<p class="datapack-footnote">Выбор датапаков внутри Minecraft сохраняется. Если пакет был отключён в самой игре, включи его там после загрузки мира.</p>' : ""}
      <p class="datapack-error" data-datapack-error role="alert" hidden></p><input type="file" data-datapack-file accept=".zip,application/zip" hidden>`;
  }
  async function load(ctx) {
    if (!alive(ctx) || ctx.busy) return;
    const request = ++ctx.request;
    try {
      const data = await api("/api/datapacks/state?" + query(ctx));
      if (!alive(ctx) || request !== ctx.request) return;
      if (!sameTarget(data, ctx)) throw Error("Ответ относится к другой сборке или миру. Открой датапаки ещё раз.");
      ctx.data = data;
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
    const data = ctx.preview, modules = cleanList(data.paxi?.required);
    return `<div class="datapack-heading"><div><h2>Проверка перед установкой</h2><p class="datapack-target">${text(data.targetLabel)}</p></div></div><div class="datapack-review-file"><strong>${text(data.name)}</strong><span>${text(size(data.size))}${data.worldgen ? " · Генерация мира" : ""}</span><p>${text(data.description || "")}</p>${compatibility(data)}</div>
      ${warnings(data.errors, "datapack-blocked")}${warnings(data.warnings)}
      ${data.running ? warnings([data.runningReason || "Выйди из Minecraft этой сборки перед изменением датапаков."]) : ""}
      ${data.paxiConsentRequired ? `<section class="datapack-dependencies"><h3>Добавить поддержку датапаков сборки</h3><p>Paxi подключает один пакет ко всем мирам этой сборки. Будут добавлены следующие моды:</p><ul>${modules.map(row => `<li><strong>${text(row.name)}</strong> <span>${text(row.version)}${size(row.size) ? " · " + text(size(row.size)) : ""}</span></li>`).join("")}</ul><p>${text(data.paxi?.message || "")}</p><label class="datapack-choice"><input type="checkbox" data-datapack-consent><span>Разрешаю установить перечисленные моды в эту сборку</span></label></section>` : ""}
      ${data.blocked || data.compatibility?.status !== "compatible" ? '<p class="datapack-blocked-note">Установка недоступна. Исправь указанные причины и выбери пакет заново.</p>' : `${backupChoice(ctx)}${data.worldgen ? riskChoice() : ""}`}
      <p class="datapack-error" data-datapack-error role="alert" hidden></p><div class="datapack-footer"><span>Назначение: ${text(data.targetLabel)}</span><div class="actions">${button("back", "Отмена")}${button("install", "Установить датапак", "download", 'data-datapack-confirm disabled')}</div></div>`;
  }
  function refreshConfirm(ctx) {
    if (!alive(ctx)) return;
    const confirm = ctx.host.querySelector("[data-datapack-confirm]");
    if (!confirm) return;
    const choices = {consentPaxi: ctx.host.querySelector("[data-datapack-consent]")?.checked === true, acknowledgeRisk: ctx.host.querySelector("[data-datapack-risk]")?.checked === true};
    confirm.disabled = ctx.busy || (ctx.page === "preview" ? !mayInstall(ctx.preview, choices) :
      ctx.operation === "enable" && ctx.row?.compatibility?.status !== "compatible" || needsChangeRisk(ctx.operation, ctx.row) && !choices.acknowledgeRisk);
  }
  async function previewFile(origin, file) {
    if (!file || !alive(origin) || origin.busy) return;
    if (!/\.zip$/i.test(file.name) || !Number.isSafeInteger(file.size) || file.size <= 0 || file.size > MAX_ZIP) return error(origin, "Выбери ZIP-архив датапака размером до 512 МБ.");
    const ctx = origin.dialog ? origin : makeDialog(origin);
    if (!ctx.data) ctx.data = origin.data;
    ctx.busy = true;
    ctx.page = "loading";
    const request = ++ctx.request;
    ctx.host.innerHTML = `<div class="datapack-heading"><div><h2>Проверяем датапак…</h2><p class="datapack-target">${text(targetName(ctx))}</p><p>${text(file.name)}</p></div></div><p role="status">Читаем pack.mcmeta, проверяем совместимость и конфликты имён.</p><div class="actions">${button("back", "Отмена")}</div>`;
    try {
      const data = await api("/api/datapacks/preview?" + query(ctx) + "&name=" + encodeURIComponent(file.name), {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file});
      if (!alive(ctx) || request !== ctx.request) {if (data?.token) json("discard", {token: data.token}).catch(() => {}); return;}
      if (!sameTarget(data, ctx) || typeof data.token !== "string" || !data.token) {
        if (data?.token) json("discard", {token: data.token}).catch(() => {});
        throw Error("Предпросмотр относится к другой сборке или миру. Выбери файл ещё раз.");
      }
      ctx.token = data.token;
      ctx.preview = data;
      ctx.page = "preview";
      ctx.busy = false;
      ctx.host.innerHTML = previewMarkup(ctx);
      refreshConfirm(ctx);
    } catch (failure) {
      if (alive(ctx) && request === ctx.request) {
        ctx.busy = false;
        ctx.host.innerHTML = `<div class="datapack-error" role="alert">${text(failure.message)}</div><div class="actions">${button("back", "Вернуться к датапакам", "back")}</div>`;
      }
    }
  }
  async function back(ctx) {
    if (!alive(ctx) || ctx.ownsJob) return;
    ++ctx.request;
    ctx.busy = false;
    if (ctx.token) {json("discard", {token: ctx.token}).catch(() => {}); ctx.token = "";}
    ctx.preview = null;
    await load(ctx);
  }
  function reviewChange(origin, row, operation) {
    if (!alive(origin) || origin.busy || row.readOnly || row.canChange === false || origin.data?.running || origin.data?.supported === false) return;
    const ctx = origin.dialog ? origin : makeDialog(origin);
    if (!ctx.data) ctx.data = origin.data;
    ctx.page = "change";
    ctx.operation = operation;
    ctx.row = row;
    ctx.host.innerHTML = `<div class="datapack-heading"><div><h2>${OPERATIONS[operation]} датапак?</h2><p class="datapack-target">${text(targetName(ctx))}</p></div></div><div class="datapack-review-file"><strong>${text(row.name)}</strong>${compatibility(row)}</div>${operation === "enable" ? '<p>Пакет будет доступен при следующей загрузке мира.</p>' : `<div class="datapack-warnings"><p>${RISK_WARNING}</p></div>`}${backupChoice(ctx)}${needsChangeRisk(operation, row) ? riskChoice() : ""}<p class="datapack-error" data-datapack-error role="alert" hidden></p><div class="datapack-footer"><span>${text(targetName(ctx))}</span><div class="actions">${button("back", "Отмена")}${button("confirm-change", OPERATIONS[operation], operation === "remove" ? "trash" : "check", "data-datapack-confirm disabled" + (operation === "remove" ? " data-datapack-removal" : ""))}</div></div>`;
    refreshConfirm(ctx);
  }
  async function reviewInheritedRemoval(ctx, listed) {
    const data = await switchScope(ctx, "build");
    if (!data || !alive(ctx) || ctx.scope !== "build") return;
    const matches = cleanList(data.packs).filter(row => row.source === "build" && row.name === listed.name && row.sha256 === listed.sha256);
    if (matches.length !== 1) return error(ctx, "Датапак изменился после открытия списка. Проверь актуальный файл и выбери действие заново.");
    const row = matches[0];
    if (row.readOnly || row.canChange === false) return error(ctx, row.reason || "Этот датапак сохраняется как часть авторской конфигурации.");
    if (data.running || data.supported === false) return error(ctx, data.runningReason || data.reason || "Изменение датапаков сейчас недоступно.");
    reviewChange(ctx, row, "remove");
  }
  function paintBusy(ctx, message = "Подготавливаем изменение…") {
    if (!alive(ctx)) return;
    ctx.host.innerHTML = `<div class="datapack-heading"><div><h2>Сохраняем датапаки</h2><p class="datapack-target">${text(targetName(ctx))}</p></div></div><div class="datapack-progress" role="status"><progress></progress><p data-datapack-message>${text(message)}</p></div><p class="datapack-footnote">Можно закрыть это окно: подтверждённая операция продолжится в лаунчере.</p><p class="datapack-error" data-datapack-error role="alert" hidden></p>`;
  }
  function rememberJob(job) {
    if (typeof acceptedJobGeneration !== "undefined") acceptedJobGeneration++;
    if (typeof lastJob !== "undefined") lastJob = job.id;
    window.DownloadProgressUI?.remember(job.id, "datapacks");
  }
  async function acceptJob(ctx, job) {
    if (!jobMatches(job, ctx.mutation)) throw Error("Лаунчер вернул другую операцию. Обнови список датапаков перед дальнейшими действиями.");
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
      error(ctx, "Лаунчер уже выполняет другую операцию. Результат предыдущей можно проверить в уведомлениях; обнови список датапаков.");
      ctx.host.insertAdjacentHTML("beforeend", `<div class="actions">${button("reload", "Обновить список", "refresh")}</div>`);
      return;
    }
    if (job.busy) {
      ctx.host.querySelector("[data-datapack-message]").textContent = job.message || "Сохраняем изменения…";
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
      notice(job.message || "Датапаки сохранены.");
      try {await refresh();} catch (failure) {notice(failure.message, true);}
      if (alive(ctx)) await load(ctx);
    } else {
      await load(ctx);
      error(ctx, job.message || "Изменение не завершено. Проверь список датапаков перед повторной попыткой.");
    }
  }
  async function poll(ctx) {
    if (!alive(ctx)) return retire(ctx);
    try {await processJob(ctx, await api("/api/job"));}
    catch (failure) {
      if (!alive(ctx)) return;
      error(ctx, "Не удалось узнать состояние операции. " + failure.message);
      ctx.timer = setTimeout(() => poll(ctx), 2000);
    }
  }
  async function submit(ctx) {
    if (!alive(ctx) || ctx.busy) return;
    const choices = {backup: ctx.host.querySelector("[data-datapack-backup]")?.checked === true,
      consentPaxi: ctx.host.querySelector("[data-datapack-consent]")?.checked === true,
      acknowledgeRisk: ctx.host.querySelector("[data-datapack-risk]")?.checked === true};
    const install = ctx.page === "preview";
    if (install ? !mayInstall(ctx.preview, choices) :
      ctx.operation === "enable" && ctx.row?.compatibility?.status !== "compatible" || needsChangeRisk(ctx.operation, ctx.row) && !choices.acknowledgeRisk) return;
    const target = {id: ctx.id, scope: ctx.scope, world: ctx.world};
    const payload = install ? {token: ctx.token, ...choices}
      : {...target, name: ctx.row.name, operation: ctx.operation, expectedSha256: ctx.row.sha256, ...choices};
    ctx.mutation = install ? {...target, token: ctx.token} : {...target, name: ctx.row.name, operation: ctx.operation};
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
          error(ctx, "Ответ на подтверждение потерян. Не отправляем операцию повторно: проверь её результат в уведомлениях и заново открой список датапаков.");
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
    if (!control || control.disabled || !alive(ctx)) return;
    const action = control.dataset.datapackAction;
    try {
      if (action === "back") return await back(ctx);
      if (ctx.busy) return;
      if (action === "reload") return await load(ctx);
      if (action === "scope-world" || action === "scope-build") return await switchScope(ctx, action === "scope-world" ? "world" : "build");
      if (action === "pick" && ctx.data?.supported !== false && !ctx.data?.running) return ctx.host.querySelector("[data-datapack-file]")?.click();
      if (action === "worlds") {
        if (ctx.dialog) closeDialog();
        if (active()?.id !== ctx.id) {await act("select", {id: ctx.id}); await refresh();}
        return navigate("worlds");
      }
      if (action === "install" || action === "confirm-change") return await submit(ctx);
      if (Object.hasOwn(OPERATIONS, action)) {
        const row = cleanList(ctx.data?.packs)[Number(control.dataset.datapackIndex)];
        if (row) {
          if (action === "remove" && inheritedManaged(ctx, row)) return await reviewInheritedRemoval(ctx, row);
          reviewChange(ctx, row, action);
        }
      }
    } catch (failure) {error(ctx, failure.message);}
  }
  async function change(ctx, event) {
    const input = event.target;
    if (!alive(ctx)) return;
    if (input.matches("[data-datapack-file]")) {
      const file = input.files?.[0];
      input.value = "";
      return previewFile(ctx, file);
    }
    if (input.matches("[data-datapack-consent], [data-datapack-risk]")) refreshConfirm(ctx);
  }
  document.addEventListener("click", event => {
    const control = event.target.closest("[data-world-datapacks], [data-build-datapacks]");
    if (!control || control.disabled) return;
    const id = control.closest("[data-care-pid]")?.dataset.carePid;
    const opened = control.hasAttribute("data-build-datapacks") ? openBuild(id) : openWorld(id, control.dataset.worldDatapacks);
    opened.catch(failure => notice(failure.message, true));
  });
  window.DatapacksUI = {render, mount, openWorld, openBuild};
})();
