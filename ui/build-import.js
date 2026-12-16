"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhBuildImportText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhBuildImportHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}


// Loaded only after choosing an archive. No startup requests, timers or scans.
(() => {
  const ACTIVE = new Set(["installing", "cancelling"]);
  const LABELS = {blockharbor: "BlockHarbor ZIP", modrinth: "Modrinth .mrpack", curseforge: "CurseForge ZIP", get bta() { return (bhBuildImportText("Официальный профиль BTA")); }};
  const SOURCE_HOSTS = new Set(["modrinth.com", "www.modrinth.com", "cdn.modrinth.com", "cdn-raw.modrinth.com", "curseforge.com", "www.curseforge.com", "edge.forgecdn.net", "mediafilez.forgecdn.net", "github.com", "raw.githubusercontent.com", "gitlab.com"]);
  const PAGE_SIZE = 50;
  const MAX_ARCHIVE = 8 * 1024 ** 3;
  const MAX_FILE = 512 * 1024 ** 2;
  let current = null, sequence = 0;

  function sourceUrl(value) {
    try {
      const url = new URL(value);
      return url.protocol === "https:" && SOURCE_HOSTS.has(url.hostname) && !url.username && !url.password && (!url.port || url.port === "443") ? url.href : "";
    } catch { return ""; }
  }
  function required(row) { return row.required !== false; }
  function selectedRows(data, optional) {
    return (Array.isArray(data?.files) ? data.files : []).filter(row => required(row) || optional.has(row.id));
  }
  function missingRows(data, optional) {
    return selectedRows(data, optional).filter(row => row.ready !== true && !["automatic", "embedded"].includes(row.mode));
  }
  function canInstall(data, optional) {
    return data?.supported === true && Number.isSafeInteger(data.revision) && data.revision >= 0 && !ACTIVE.has(data.state) && data.state !== "complete" && data.scan?.status !== "threat" && data.scan?.blocked !== true && missingRows(data, optional).length === 0;
  }
  function scanPresentation(scan) {
    const status = scan?.status;
    const title = status === "clean" ? (bhBuildImportText("Угроз не обнаружено"))
      : status === "threat" ? (bhBuildImportText("Установка заблокирована: обнаружена угроза"))
      : status === "pending" ? (bhBuildImportText("Антивирусная проверка перед завершением импорта"))
      : (bhBuildImportText("Сканирование не выполнено"));
    return {status: ["clean", "threat", "pending"].includes(status) ? status : "not-performed", title, message: typeof scan?.message === "string" ? scan.message : ""};
  }
  function byteSize(value) {
    if (!Number.isFinite(value) || value < 0) return (bhBuildImportText("Размер не указан"));
    if (value >= 1024 ** 3) return (globalThis.BlockHarborI18n?.number(value / 1024 ** 3, {minimumFractionDigits: 2, maximumFractionDigits: 2}) ?? (value / 1024 ** 3).toFixed(2)) + (bhBuildImportText(" ГБ"));
    if (value >= 1024 ** 2) return (globalThis.BlockHarborI18n?.number(value / 1024 ** 2, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (value / 1024 ** 2).toFixed(1)) + (bhBuildImportText(" МБ"));
    if (value >= 1024) return (globalThis.BlockHarborI18n?.number(value / 1024, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (value / 1024).toFixed(1)) + (bhBuildImportText(" КБ"));
    return value + (bhBuildImportText(" Б"));
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {sourceUrl, selectedRows, missingRows, canInstall, scanPresentation, byteSize};
  if (typeof window === "undefined" || typeof document === "undefined") return;

  const json = (endpoint, data, options = {}) => api("/api/build-import/" + endpoint, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data), ...options,
  });
  // The import owns its state. Its only automatic surface is the existing
  // bottom progress panel; the detached details view opens on explicit request.
  const alive = ctx => current === ctx && !ctx.closed;
  const active = ctx => ctx.installPending || ACTIVE.has(ctx.data?.state);
  const occupied = ctx => ctx.preparing || active(ctx) || ctx.installFlight || ctx.manualPending || ctx.cancelPending;

  function hideDetails(ctx) {
    const dialog = document.querySelector("#dialog");
    if (dialog?.open && dialog.contains(ctx.host)) closeDialog();
    ctx.host.remove();
  }
  function openDetails(ctx = current) {
    if (!ctx || !alive(ctx) || ctx.data?.state === "complete") return;
    modal((bhBuildImportText("Импорт сборки")), '<div data-import-dialog></div>', {size: "large"});
    document.querySelector("[data-import-dialog]")?.append(ctx.host);
    if (ctx.data) paint(ctx);
  }
  function publishProgress(ctx) {
    if (!alive(ctx)) return;
    if (ctx.data?.state === "complete") {
      window.DownloadProgressUI?.clearImport(ctx.id);
      return;
    }
    const data = ctx.data, missing = data ? missingRows(data, ctx.optional).length : 0;
    const blocked = data && (data.supported !== true || data.scan?.blocked || data.scan?.status === "threat");
    const phase = ctx.preparing || ctx.manualPending ? "preparing"
      : active(ctx) ? "installing"
      : data?.state === "cancelled" ? "cancelled"
      : blocked || ctx.error || data?.state === "failed" ? "failed"
      : missing ? "waiting" : "preparing";
    const message = ctx.error || (ctx.preparing ? (bhBuildImportText("Загрузка сборки…"))
      : ctx.manualPending ? (bhBuildImportText("Проверяем выбранный файл…"))
      : data?.state === "cancelling" ? (bhBuildImportText("Отменяем импорт…"))
      : ctx.installPending ? (bhBuildImportText("Начинаем установку сборки…"))
      : blocked ? data.supportReason || (bhBuildImportText("Установка остановлена проверкой."))
      : missing ? (bhBuildImportHtml)`Нужно добавить файлов: ${missing}.`
      : data?.message || (bhBuildImportText("Готовим файлы сборки…")));
    window.DownloadProgressUI?.setImport(ctx.id, {
      phase, message, progress: data?.progress,
      detailsLabel: missing ? (bhBuildImportText("Добавить файлы")) : ["failed", "cancelled"].includes(phase) ? (bhBuildImportText("Что делать")) : (bhBuildImportText("Подробнее")),
      details: () => openDetails(ctx), cancel: () => cancelOrClose(ctx),
      cancelLabel: phase === "failed" || phase === "cancelled" ? (bhBuildImportText("Закрыть")) : (bhBuildImportText("Отменить")),
      cancelling: ctx.cancelPending || data?.state === "cancelling",
    });
  }

  function errorMessage(ctx, message) {
    if (!alive(ctx)) return;
    ctx.error = message;
    const target = ctx.host.querySelector("[data-import-error]");
    target.textContent = message;
    target.hidden = !message;
    publishProgress(ctx);
  }
  function stop(ctx) {
    clearTimeout(ctx.timer);
    ctx.timer = null;
    ctx.controller.abort();
  }
  function release(ctx, token, running) {
    if (!token || ctx.releasedToken === token) return;
    ctx.releasedToken = token;
    json(running ? "cancel" : "discard", {token}).catch(() => {});
  }
  function retire(ctx) {
    if (ctx.closed) return;
    ctx.closed = true;
    stop(ctx);
    if (current === ctx) current = null;
    hideDetails(ctx);
    window.DownloadProgressUI?.clearImport(ctx.id);
    // A close never discards files while a worker still owns them. The
    // backend cancels its operation and retains verified cache objects.
    release(ctx, ctx.token, active(ctx));
  }
  function close(ctx) {
    if (alive(ctx)) hideDetails(ctx);
  }
  function cancelOrClose(ctx) {
    if (!alive(ctx)) return;
    if (active(ctx)) return cancel(ctx);
    if (!ctx.installFlight && !ctx.cancelPending) retire(ctx);
  }
  function selected(ctx) { return selectedRows(ctx.data, ctx.optional); }
  function refreshButtons(ctx) {
    if (!alive(ctx)) return;
    const pending = active(ctx), busy = occupied(ctx), data = ctx.data;
    const install = ctx.host.querySelector("[data-import-install]");
    install.hidden = !data || pending || data.state === "complete" || (ctx.autoStart && data.state === "preview");
    install.disabled = busy || !canInstall(data, ctx.optional);
    install.textContent = ctx.attempted || ["failed", "cancelled"].includes(data?.state) ? (bhBuildImportText("Повторить установку")) : (bhBuildImportText("Продолжить установку"));
    const cancel = ctx.host.querySelector("[data-import-cancel]");
    cancel.hidden = !pending;
    cancel.disabled = ctx.cancelPending || data?.state === "cancelling";
    cancel.textContent = cancel.disabled ? (bhBuildImportText("Отменяем…")) : (bhBuildImportText("Отменить установку"));
    const leave = ctx.host.querySelector("[data-import-close]");
    leave.hidden = false;
    leave.disabled = false;
    leave.textContent = (bhBuildImportText("Закрыть"));
    for (const input of ctx.host.querySelectorAll("[data-import-optional], [data-import-file]")) input.disabled = busy || data?.state === "complete";
    publishProgress(ctx);
    if (!data) return;
    const missing = missingRows(data, ctx.optional);
    const hint = ctx.host.querySelector("[data-import-hint]");
    hint.textContent = data.state === "complete" ? (bhBuildImportText("Сборка добавлена в список."))
      : pending ? (bhBuildImportText("При отмене уже скачанные и проверенные файлы сохранятся для повторной попытки."))
      : data.supported !== true ? data.supportReason || (bhBuildImportText("Установка и запуск этого загрузчика не подтверждены для выбранной версии Minecraft."))
      : data.scan?.blocked || data.scan?.status === "threat" ? (bhBuildImportText("Установка остановлена. Результат проверки показан ниже."))
      : missing.length ? (bhBuildImportHtml)`Нужно добавить обязательные или выбранные файлы: ${missing.length}. ${ctx.autoStart ? (bhBuildImportText("После проверки файлов установка продолжится автоматически.")) : (bhBuildImportText("Затем можно повторить установку."))}`
      : ctx.autoStart ? (bhBuildImportText("Проверяем сборку и начинаем установку…")) : (bhBuildImportText("Существующие сборки и миры сохраняются."));
    const rows = selected(ctx);
    const totals = ctx.host.querySelector("[data-import-totals]");
    totals.textContent = (bhBuildImportHtml)`Выбрано файлов: ${rows.length} · Автоматически: ${rows.filter(row => row.mode === "automatic").length} · Из архива: ${rows.filter(row => row.mode === "embedded").length} · Вручную: ${rows.filter(row => ["manual", "unavailable"].includes(row.mode)).length}`;
  }
  function paintProgress(ctx) {
    if (!alive(ctx) || !ctx.data) return;
    const data = ctx.data;
    const block = ctx.host.querySelector("[data-import-progress]");
    const meter = block.querySelector("progress");
    block.hidden = !active(ctx);
    const done = Number(data.progress?.done), total = Number(data.progress?.total);
    if (Number.isFinite(done) && Number.isFinite(total) && total > 0) {
      meter.max = total;
      meter.value = Math.max(0, Math.min(done, total));
    } else meter.removeAttribute("value");
    ctx.host.querySelector("[data-import-message]").textContent = data.message || (active(ctx) ? (bhBuildImportText("Готовим файлы сборки…")) : "");
    const scan = scanPresentation(data.scan);
    const scanBox = ctx.host.querySelector("[data-import-scan]");
    scanBox.hidden = !data.scan?.blocked && scan.status !== "threat";
    scanBox.dataset.status = scan.status;
    scanBox.querySelector("strong").textContent = scan.title;
    scanBox.querySelector("span").textContent = scan.message;
    refreshButtons(ctx);
  }
  function fileMarkup(ctx, row) {
    const optional = !required(row), included = !optional || ctx.optional.has(row.id);
    const ready = row.ready === true;
    const mode = ready && ["manual", "unavailable"].includes(row.mode) ? (bhBuildImportText("Файл проверен"))
      : row.mode === "automatic" ? (bhBuildImportText("Скачается автоматически"))
      : row.mode === "embedded" ? (bhBuildImportText("Есть в архиве"))
      : row.mode === "manual" ? (bhBuildImportText("Добавь скачанный файл")) : (bhBuildImportText("Автоматическая установка недоступна"));
    const official = sourceUrl(row.sourceUrl);
    const manual = ["manual", "unavailable"].includes(row.mode);
    const choose = row.mode === "manual";
    return `<article class="build-import-file${included ? "" : " is-skipped"}">
      <div class="build-import-file-info">${optional ? `<label class="build-import-choice"><input type="checkbox" data-import-optional="${esc(row.id)}"${included ? " checked" : ""}><strong>${esc(row.name || row.path || row.id)}</strong></label>` : `<strong>${esc(row.name || row.path || row.id)}</strong>`}
        <span class="build-import-file-path">${esc(row.path || "")}</span>
        <span class="build-import-file-meta">${optional ? (bhBuildImportText("Необязательный")) : (bhBuildImportText("Обязательный"))} · ${esc(byteSize(row.size))} · ${esc(mode)}</span>
        ${row.reason ? `<p>${esc(row.reason)}</p>` : ""}
      </div>${manual && (official || choose) ? `<div class="build-import-file-actions">${official ? (bhBuildImportHtml)`<a class="btn" href="${esc(official)}" target="_blank" rel="noopener noreferrer">Официальный источник ${ic("link")}</a>` : ""}${choose ? `<button class="btn" type="button" data-import-file="${esc(row.id)}">${ic("upload")}${ready ? (bhBuildImportText("Выбрать другой файл")) : (bhBuildImportText("Выбрать файл"))}</button>` : ""}</div>` : ""}
    </article>`;
  }
  function paintFiles(ctx) {
    if (!alive(ctx) || !ctx.data) return;
    const rows = (Array.isArray(ctx.data.files) ? ctx.data.files : []).filter(row => !ctx.query || [row.name, row.path].some(value => String(value || "").toLocaleLowerCase("ru-RU").includes(ctx.query)));
    ctx.host.querySelector("[data-import-files]").innerHTML = rows.slice(0, ctx.visible).map(row => fileMarkup(ctx, row)).join("") || (bhBuildImportText('<p class="note">Файлов по этому запросу нет.</p>'));
    const more = ctx.host.querySelector("[data-import-more]");
    more.hidden = rows.length <= ctx.visible;
    more.textContent = (bhBuildImportHtml)`Показать ещё ${Math.min(PAGE_SIZE, Math.max(0, rows.length - ctx.visible))} · осталось ${Math.max(0, rows.length - ctx.visible)}`;
    refreshButtons(ctx);
  }
  function paint(ctx) {
    if (!alive(ctx) || !ctx.data) return;
    const data = ctx.data;
    ctx.host.querySelector("[data-import-loading]").hidden = true;
    ctx.host.querySelector("[data-import-content]").hidden = false;
    ctx.host.querySelector("[data-import-name]").textContent = data.result?.name || data.name || (bhBuildImportText("Сборка"));
    const meta = [LABELS[String(data.format).toLowerCase()] || data.format, "Minecraft " + data.minecraft, (loaders[data.loader] || data.loader || (bhBuildImportText("Загрузчик не указан"))) + (data.loaderVersion ? " " + data.loaderVersion : "")];
    ctx.host.querySelector("[data-import-meta]").textContent = meta.filter(Boolean).join(" · ");
    const warnings = Array.isArray(data.warnings) ? data.warnings : [];
    const components = data.format === "bta" && Array.isArray(data.components)
      ? (bhBuildImportText('<p><strong>Компоненты профиля:</strong> ')) + data.components.slice(0, 12).map(value => esc(typeof value === "string" ? value : [value.name, value.version].filter(Boolean).join(" "))).join(" · ") + (bhBuildImportText('</p><p>После установки запускай сборку обычной кнопкой «Играть». Prism устанавливать не нужно.</p>')) : "";
    ctx.host.querySelector("[data-import-warnings]").innerHTML = components + warnings.map(value => `<p>${esc(typeof value === "string" ? value : value.message || "")}</p>`).join("");
    if (missingRows(data, ctx.optional).length || data.supported !== true || ["failed", "cancelled"].includes(data.state) || data.scan?.blocked || data.scan?.status === "threat") ctx.host.querySelector("[data-import-details]").open = true;
    paintFiles(ctx);
    paintProgress(ctx);
  }
  async function accept(ctx, data) {
    if (!data || typeof data.token !== "string") throw Error((bhBuildImportText("Лаунчер не подтвердил описание архива. Выбери файл ещё раз.")));
    if (ctx.token && ctx.token !== data.token) throw Error((bhBuildImportText("Ответ относится к другому импорту. Выбери архив ещё раз.")));
    if (!alive(ctx)) {
      release(ctx, data.token, ACTIVE.has(data.state));
      return;
    }
    // A cancellation can overtake the response to an earlier installation.
    // Never replace that newer decision with an obsolete accepted snapshot.
    if (Number.isSafeInteger(data.revision) && Number.isSafeInteger(ctx.data?.revision) && data.revision < ctx.data.revision) return;
    const previousState = ctx.data?.state;
    data = {...ctx.data, ...data};
    ctx.token = data.token;
    ctx.installPending = false;
    ctx.data = data;
    const ids = new Set((data.files || []).filter(row => !required(row)).map(row => row.id));
    ctx.optional = new Set([...ctx.optional].filter(id => ids.has(id)));
    if (previousState !== data.state || !ACTIVE.has(data.state)) paint(ctx);
    else paintProgress(ctx);
    if (data.state === "failed") errorMessage(ctx, data.message || (bhBuildImportText("Установка не завершена. Исправь причину и повтори попытку.")));
    else if (data.state === "cancelled") errorMessage(ctx, (bhBuildImportText("Импорт отменён. Проверенные скачанные файлы сохранены; можно повторить установку.")));
    if (data.state === "complete" && !ctx.refreshed) {
      ctx.refreshed = true;
      hideDetails(ctx);
      window.DownloadProgressUI?.clearImport(ctx.id);
      // The ordinary job completion uses the same text, allowing the existing
      // notification delivery to deduplicate a fast completion between polls.
      notice((bhBuildImportText("Сборка «")) + (data.result?.name || data.name || (bhBuildImportText("Сборка"))) + (bhBuildImportText("» импортирована.")));
      try { await refresh(); }
      catch (error) { if (alive(ctx)) notice((bhBuildImportText("Сборка создана, но список пока не обновился. ")) + error.message, true); }
      finally {
        // Completion no longer leaves a review card with a Done button. Free
        // this preview's temporary files without cancelling a finished worker
        // or disturbing a newer import that may have started during refresh.
        if (ctx.data?.state === "complete") retire(ctx);
      }
    }
  }
  function schedule(ctx, delay = 350) {
    clearTimeout(ctx.timer);
    if (!alive(ctx) || !active(ctx)) return;
    ctx.timer = setTimeout(() => poll(ctx), delay);
  }
  async function poll(ctx) {
    if (!alive(ctx)) { retire(ctx); return; }
    if (!active(ctx) || ctx.polling) return;
    ctx.polling = true;
    let delay = 1000;
    try {
      const query = new URLSearchParams({token: ctx.token, after: ctx.data?.revision ?? ""});
      const data = await api("/api/build-import/state?" + query, {signal: ctx.controller.signal});
      if (alive(ctx)) errorMessage(ctx, "");
      await accept(ctx, data);
    } catch (error) {
      if (error.name !== "AbortError" && alive(ctx)) {
        errorMessage(ctx, error.message + (bhBuildImportText(" Проверяем состояние установки повторно…")));
        delay = 2000;
      }
    } finally { ctx.polling = false; schedule(ctx, delay); }
  }
  async function install(ctx) {
    if (!alive(ctx) || active(ctx) || ctx.installFlight || ctx.manualPending || !canInstall(ctx.data, ctx.optional)) return;
    ctx.installFlight = true;
    ctx.installPending = true;
    ctx.autoStart = false;
    ctx.attempted = true;
    hideDetails(ctx);
    errorMessage(ctx, "");
    refreshButtons(ctx);
    try {
      const data = await json("install", {token: ctx.token, revision: ctx.data.revision, optional: [...ctx.optional]}, {signal: ctx.controller.signal});
      ctx.installPending = false;
      await accept(ctx, data);
    } catch (error) {
      // The request may have been accepted before the connection broke. Query
      // this token instead of resubmitting a second installation blindly.
      if (error.name !== "AbortError" && alive(ctx)) {
        errorMessage(ctx, error.message);
        try {
          const data = await api("/api/build-import/state?" + new URLSearchParams({token: ctx.token}), {signal: ctx.controller.signal});
          ctx.installPending = false;
          await accept(ctx, data);
        } catch (stateError) {
          if (stateError.name !== "AbortError") errorMessage(ctx, (bhBuildImportText("Проверяем, принята ли установка… ")) + stateError.message);
        }
      }
    } finally { ctx.installFlight = false; refreshButtons(ctx); schedule(ctx); }
  }
  async function cancel(ctx) {
    if (!alive(ctx) || !active(ctx) || ctx.cancelPending) return;
    ctx.cancelPending = true;
    ctx.autoStart = false;
    refreshButtons(ctx);
    try {
      const data = await json("cancel", {token: ctx.token}, {signal: ctx.controller.signal});
      ctx.installPending = false;
      await accept(ctx, data);
    } catch (error) { if (error.name !== "AbortError") errorMessage(ctx, error.message); }
    finally { ctx.cancelPending = false; refreshButtons(ctx); schedule(ctx); }
  }
  async function manual(ctx, id, file) {
    if (!alive(ctx) || occupied(ctx) || ctx.data?.state === "complete" || !file) return;
    const row = ctx.data.files?.find(value => value.id === id);
    if (!row || row.mode !== "manual") return;
    if (!Number.isSafeInteger(file.size) || file.size < 0 || file.size > MAX_FILE) return errorMessage(ctx, (bhBuildImportText("Выбери файл размером до 512 МБ.")));
    if (Number.isFinite(row.size) && row.size >= 0 && file.size !== row.size) return errorMessage(ctx, (bhBuildImportText("Размер выбранного файла не совпадает с указанным источником. Скачай именно нужный выпуск.")));
    ctx.manualPending = true;
    errorMessage(ctx, "");
    refreshButtons(ctx);
    ctx.host.querySelector("[data-import-message]").textContent = (bhBuildImportText("Проверяем выбранный файл…"));
    try {
      const data = await api("/api/build-import/manual?" + new URLSearchParams({token: ctx.token, file: id}), {
        method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file, signal: ctx.controller.signal,
      });
      await accept(ctx, data);
    } catch (error) { if (error.name !== "AbortError") errorMessage(ctx, error.message); }
    finally { ctx.manualPending = false; paintProgress(ctx); startWhenReady(ctx); }
  }
  function startWhenReady(ctx) {
    if (!alive(ctx) || occupied(ctx) || !ctx.autoStart || ctx.data?.state !== "preview" || !canInstall(ctx.data, ctx.optional)) return;
    // Only the first ready preview, or its verified manual-file continuation,
    // starts automatically. Failed/cancelled operations require explicit retry.
    install(ctx);
  }
  async function open(file) {
    if (!file || !file.size || file.size > MAX_ARCHIVE) {
      notice((bhBuildImportText("Выбери ZIP или .mrpack размером до 8 ГБ.")), true);
      return;
    }
    if (current && occupied(current)) {
      notice((bhBuildImportText("Сначала дождись завершения текущего импорта или отмени его в нижней панели.")), true);
      return;
    }
    if (current) retire(current);
    const host = document.createElement("section");
    host.className = "build-import";
    host.setAttribute("aria-label", (bhBuildImportText("Импорт сборки")));
    host.innerHTML = (bhBuildImportHtml)`
      <div class="build-import-heading"><h3 data-import-name>Загрузка сборки</h3><p data-import-meta>${esc(file.name)}</p></div>
      <p class="note" data-import-loading role="status">Читаем описание архива ${esc(file.name)}…</p>
      <div data-import-content hidden>
        <div class="build-import-progress" data-import-progress hidden><progress aria-label="Подготовка сборки"></progress></div>
        <p class="note" data-import-message role="status" aria-live="polite"></p>
        <div class="build-import-warnings" data-import-warnings></div>
        <p class="note" data-import-hint></p>
        <div class="build-import-scan" data-import-scan><strong></strong><span></span></div>
        <details class="build-import-details" data-import-details>
          <summary>Файлы и подробности проверки</summary>
          <p class="build-import-totals" data-import-totals></p>
          <label class="build-import-search">Файлы сборки<input type="search" class="field" data-import-search maxlength="120" placeholder="Найти файл по названию или пути" autocomplete="off"></label>
          <div class="build-import-files" data-import-files></div>
          <button class="btn build-import-more" type="button" data-import-more hidden></button>
          <p class="note build-import-integrity">Контрольная сумма подтверждает ожидаемый файл. Проверка на угрозы выполняется локально; файлы модов никуда не отправляются.</p>
        </details>
      </div>
      <p class="build-import-error" data-import-error role="alert" hidden></p>
      <div class="build-import-actions"><button class="btn" type="button" data-import-close>Закрыть</button><button class="btn" type="button" data-import-cancel hidden>Отменить установку</button><button class="btn main" type="button" data-import-install disabled hidden>Повторить установку</button></div>
      <input type="file" data-import-manual hidden>
    `;
    const ctx = {id: "build-import:" + (++sequence), host, error: "", token: null, data: null, optional: new Set(), controller: new AbortController(), closed: false, timer: null,
      visible: PAGE_SIZE, query: "", preparing: true, autoStart: true, attempted: false, installPending: false, installFlight: false, manualPending: false, cancelPending: false, polling: false, refreshed: false, manualId: null};
    current = ctx;
    publishProgress(ctx);
    host.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button || button.disabled) return;
      if (button.hasAttribute("data-import-close")) close(ctx);
      else if (button.hasAttribute("data-import-install")) install(ctx);
      else if (button.hasAttribute("data-import-cancel")) cancel(ctx);
      else if (button.hasAttribute("data-import-more")) { ctx.visible += PAGE_SIZE; paintFiles(ctx); }
      else if (button.hasAttribute("data-import-file")) {
        ctx.manualId = button.dataset.importFile;
        host.querySelector("[data-import-manual]").click();
      }
    });
    host.addEventListener("input", event => {
      if (!event.target.matches("[data-import-search]")) return;
      ctx.query = event.target.value.trim().toLocaleLowerCase("ru-RU");
      ctx.visible = PAGE_SIZE;
      paintFiles(ctx);
    });
    host.addEventListener("change", event => {
      const target = event.target;
      if (target.matches("[data-import-optional]")) {
        if (occupied(ctx) || ctx.data?.state === "complete") return;
        target.checked ? ctx.optional.add(target.dataset.importOptional) : ctx.optional.delete(target.dataset.importOptional);
        target.closest(".build-import-file")?.classList.toggle("is-skipped", !target.checked);
        refreshButtons(ctx);
        startWhenReady(ctx);
      } else if (target.matches("[data-import-manual]")) {
        const file = target.files?.[0], id = ctx.manualId;
        target.value = "";
        ctx.manualId = null;
        if (file && id) manual(ctx, id, file);
      }
    });
    try {
      const data = await api("/api/build-import/preview", {
        method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file, signal: ctx.controller.signal,
      });
      ctx.preparing = false;
      await accept(ctx, data);
      startWhenReady(ctx);
    } catch (error) {
      if (error.name !== "AbortError" && alive(ctx)) {
        host.querySelector("[data-import-loading]").textContent = (bhBuildImportText("Архив не удалось подготовить."));
        errorMessage(ctx, error.message);
      }
    } finally { ctx.preparing = false; refreshButtons(ctx); }
  }
  window.BuildImportUI = {open, openDetails};
})();
