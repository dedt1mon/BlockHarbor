"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhModConflictsText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
/* On-demand mod advice. File changes remain in the ordinary content manager. */
"use strict";
(() => {
  const rows = value => Array.isArray(value) ? value : [];
  const number = value => Number.isSafeInteger(value) && value >= 0;
  const string = (value, max = 4096) => typeof value === "string" && value.length <= max;
  const escapeText = value => String(value ?? "").replace(/[&<>"']/g,
    char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
  const titles = {
    get "declared-conflict"() { return bhModConflictsText("Заявленная несовместимость модов"); }, get "duplicate-id"() { return bhModConflictsText("Повтор одного мода"); },
    get "missing-dependency"() { return bhModConflictsText("Не хватает обязательного мода"); }, get "dependency-version"() { return bhModConflictsText("Неподходящая версия зависимости"); },
    get "dependency-unverified"() { return bhModConflictsText("Версия зависимости не подтверждена"); }, get "game-version"() { return bhModConflictsText("Другая версия Minecraft"); },
    get "platform-version"() { return bhModConflictsText("Неподходящая версия Java или загрузчика"); }, get "platform-unverified"() { return bhModConflictsText("Компонент игры не проверен"); },
    get "platform-conflict"() { return bhModConflictsText("Несовместимость с компонентом игры"); }, get "wrong-loader"() { return bhModConflictsText("Мод для другого загрузчика"); },
    get "server-only"() { return bhModConflictsText("Серверный мод в клиентской сборке"); }, get "metadata-unreadable"() { return bhModConflictsText("Описание мода недоступно"); },
    get "incomplete-analysis"() { return bhModConflictsText("Проверка неполная"); },
  };
  function validIdentity(item) {
    return item === null || Boolean(item && typeof item === "object" &&
      ["file", "id", "name", "version"].every(key => string(item[key], 1024)) &&
      Array.isArray(item.ids) && item.ids.length <= 16 && item.ids.every(id => string(id, 128)));
  }
  function validFinding(item) {
    return Boolean(item && typeof item === "object" && string(item.code, 80) &&
      ["conflict", "warning", "unknown"].includes(item.severity) &&
      ["confirmed", "declared", "unknown"].includes(item.confidence) &&
      validIdentity(item.source) && validIdentity(item.target) &&
      Array.isArray(item.related) && item.related.length <= 8 && item.related.every(value => value && validIdentity(value)) &&
      number(item.relatedTotal) && item.relatedTotal >= item.related.length &&
      string(item.constraint) && string(item.reason) && string(item.recommendation) &&
      (item.search === null || item.search && string(item.search.query, 240) && item.search.query.length > 0 && string(item.search.label, 100)));
  }
  function hasIssues(report) {
    return Boolean(report && (report.unavailable || rows(report.findings).length || rows(report.conflicts).length ||
      rows(report.warnings).length || rows(report.required).some(row => !row.installed) ||
      report.summary?.unknown || report.summary?.partial));
  }
  function validReport(report, pid) {
    const summary = report?.summary;
    return Boolean(report && report.profile?.id === pid && string(report.revision, 64) &&
      /^[a-f0-9]{64}$/.test(report.revision) && summary && typeof summary === "object" &&
      !Array.isArray(summary) && typeof summary.partial === "boolean" &&
      ["active", "disabled", "checked", "described", "unknown", "missing", "conflicts", "warnings"].every(key => number(summary[key])) &&
      summary.checked <= summary.active && summary.described <= summary.checked && summary.unknown === summary.active - summary.described &&
      Array.isArray(report.conflicts) && report.conflicts.length <= 512 && report.conflicts.every(value => string(value, 8192)) &&
      Array.isArray(report.warnings) && report.warnings.length <= 512 && report.warnings.every(value => string(value, 8192)) &&
      Array.isArray(report.required) && report.required.length <= 4096 && report.required.every(row => row && typeof row === "object" && typeof row.installed === "boolean") &&
      summary.conflicts === report.conflicts.length && summary.warnings === report.warnings.length &&
      summary.missing === report.required.filter(row => !row.installed).length &&
      string(report.notice) && Array.isArray(report.findings) && report.findings.length <= 257 && report.findings.every(validFinding) &&
      (!hasIssues(report) || report.findings.length > 0));
  }
  function filesFor(finding) {
    return [...new Set([finding.source, finding.target, ...rows(finding.related)].map(item => item?.file).filter(Boolean))].slice(0, 8);
  }
  function identityMarkup(item) {
    if (!item) return "";
    return '<div class="mod-conflict-identity"><strong>' + escapeText(item.name || item.id || item.file || (bhModConflictsText("Компонент"))) + "</strong>" +
      (item.version ? (bhModConflictsText("<span>Версия: ")) + escapeText(item.version) + "</span>" : "") +
      (item.id ? "<small>ID: " + escapeText(item.id) + "</small>" : item.ids.length ? (bhModConflictsText("<small>ID в файле: ")) + item.ids.map(escapeText).join(", ") + "</small>" : "") +
      (item.file ? (bhModConflictsText('<code title="Имя файла">')) + escapeText(item.file) + "</code>" : "") + "</div>";
  }
  function findingMarkup(finding, index) {
    const files = filesFor(finding);
    const confidence = {confirmed: (bhModConflictsText("По метаданным")), declared: (bhModConflictsText("Возможная причина")), unknown: (bhModConflictsText("Нужно уточнить"))}[finding.confidence];
    const others = rows(finding.related).filter(item => ![finding.source?.file, finding.target?.file].includes(item.file));
    return '<article class="mod-conflict-finding" data-severity="' + escapeText(finding.severity) + '">' +
      '<div class="mod-conflict-title"><h3>' + escapeText(titles[finding.code] || (bhModConflictsText("Проверка совместимости"))) + '</h3><span class="pill">' + confidence + "</span></div>" +
      '<div class="mod-conflict-pair">' + identityMarkup(finding.source) + identityMarkup(finding.target) + "</div>" +
      (others.length ? (bhModConflictsText('<p class="mod-conflict-others">Также: ')) + others.map(item => escapeText(item.file)).join(", ") + "</p>" : "") +
      (finding.relatedTotal > rows(finding.related).length ? (bhModConflictsText('<p class="mod-conflict-others">Ещё файлов с этим ID: ')) + (finding.relatedTotal - finding.related.length) + ".</p>" : "") +
      (bhModConflictsText('<p class="mod-conflict-reason"><strong>Причина.</strong> ')) + escapeText(finding.reason) + "</p>" +
      (finding.constraint ? (bhModConflictsText('<p class="mod-conflict-range">Условие автора: <code>')) + escapeText(finding.constraint) + "</code></p>" : "") +
      (bhModConflictsText('<div class="mod-conflict-advice"><strong>Что можно сделать</strong><p>')) + escapeText(finding.recommendation) + "</p></div>" +
      '<div class="actions mod-conflict-actions">' + files.map((file, position) => '<button type="button" class="btn" data-mod-conflicts-action="file" data-finding="' + index + '" data-file="' + position + (bhModConflictsText('">Показать ')) + escapeText(file) + "</button>").join("") +
      (finding.search ? '<button type="button" class="btn" data-mod-conflicts-action="catalog" data-finding="' + index + '">' + escapeText(finding.search.label) + "</button>" : "") + "</div></article>";
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {hasIssues, validReport, validFinding, filesFor, findingMarkup};
  if (typeof window === "undefined") return;

  let session = null;
  const signature = pid => {
    const profile = state?.profiles?.find(item => item.id === pid);
    return JSON.stringify([profile?.name, profile?.version, profile?.loader, state?.active === pid ? rows(state.contents?.mods).map(row => [row.name, row.size]) : null]);
  };
  const current = value => Boolean(value && session === value && value.scope.isConnected &&
    document.querySelector("[data-mod-conflicts-dialog]") === value.scope && document.querySelector("#dialog")?.open && state?.active === value.pid);
  function dispose(value = session) {
    value?.controller?.abort();
    if (session === value) session = null;
  }
  function paint(value) {
    if (!current(value)) return;
    const report = value.report, loading = Boolean(value.controller);
    const head = '<div class="mod-conflicts-toolbar"><p>' + escapeText(value.profile.name) + ' · ' + escapeText(value.profile.version) +
      '</p><button type="button" class="btn" data-mod-conflicts-action="refresh"' + (loading ? " disabled" : "") + (bhModConflictsText('>Повторить проверку</button></div>'));
    if (!report) {
      value.scope.innerHTML = head + (bhModConflictsText('<p class="mod-conflicts-status" role="status">Проверяем включённые моды и их зависимости…</p>'));
      value.scope.dataset.status = "loading";
      return;
    }
    if (report.unavailable) {
      value.scope.dataset.status = "unknown";
      value.scope.innerHTML = head + (bhModConflictsText('<div class="mod-conflicts-empty" role="status"><h3>Проверка модов недоступна</h3><p>Не удалось получить полный результат. Повтори проверку. Совместимость модов пока неизвестна.</p></div>'));
      return;
    }
    const summary = report.summary, findings = report.findings;
    value.scope.dataset.status = summary.partial ? "unknown" : hasIssues(report) ? "issues" : "clear";
    value.scope.innerHTML = head + (bhModConflictsText('<p class="mod-conflicts-totals" role="status">Проверено активных JAR: ')) + summary.checked + (bhModConflictsText(" из ")) + summary.active +
      (summary.disabled ? (bhModConflictsText(" · Отключено: ")) + summary.disabled : "") + "</p>" +
      (summary.partial ? (bhModConflictsText('<p class="mod-conflicts-partial">Проверка неполная. Без подтверждённых метаданных: ')) + summary.unknown + ".</p>" : "") +
      '<div class="mod-conflicts-findings">' + (findings.length ? findings.slice(0, 80).map(findingMarkup).join("") :
        '<div class="mod-conflicts-empty"><h3>' + (hasIssues(report) ? (bhModConflictsText("Результат требует проверки")) : (bhModConflictsText("Заявленных конфликтов не найдено"))) + "</h3></div>") + "</div>" +
      (findings.length > 80 ? (bhModConflictsText('<p class="mod-conflicts-partial">Ещё замечаний: ')) + (findings.length - 80) + (bhModConflictsText(". Исправь показанные проблемы и повтори проверку.</p>")) : "") +
      '<p class="mod-conflicts-notice">' + escapeText(report.notice || (bhModConflictsText("Проверка основана на метаданных модов. Конфликты поведения могут проявиться только в игре."))) + "</p>";
  }
  async function load(value) {
    if (!current(value)) return null;
    value.controller?.abort();
    const controller = new AbortController(), sequence = ++value.sequence, sig = signature(value.pid);
    value.profile = {...state.profiles.find(item => item.id === value.pid)};
    value.controller = controller;
    value.signature = sig;
    value.report = null;
    paint(value);
    try {
      const report = await api("/api/mod-conflicts?" + new URLSearchParams({id: value.pid, refresh: "1"}), {signal: controller.signal});
      if (!validReport(report, value.pid) || report.profile.version !== value.profile.version ||
          report.profile.loader !== value.profile.loader) throw Error("Unexpected mod report");
      if (!current(value) || sequence !== value.sequence || signature(value.pid) !== sig) return null;
      value.report = report;
      return report;
    } catch (error) {
      if (error.name !== "AbortError" && current(value) && sequence === value.sequence && signature(value.pid) === sig) value.report = {unavailable: true};
      return null;
    } finally {
      if (value.controller === controller) value.controller = null;
      if (current(value) && sequence === value.sequence && signature(value.pid) === sig) paint(value);
    }
  }
  function open(pid) {
    const profile = state?.profiles?.find(item => item.id === pid);
    if (!profile || state.active !== pid) return Promise.resolve(null);
    dispose();
    modal((bhModConflictsText("Конфликты модов")), (bhModConflictsText('<section class="mod-conflicts-dialog" data-mod-conflicts-dialog aria-label="Результат проверки модов"></section>')), {size: "large"});
    const value = {pid, profile: {...profile}, scope: document.querySelector("[data-mod-conflicts-dialog]"), sequence: 0, report: null, controller: null};
    session = value;
    whenDialogClosed(document.querySelector("#dialog"), value.scope, () => dispose(value));
    return load(value);
  }
  function button(profile) {
    return profile ? '<button type="button" class="btn" data-mod-conflicts-open="' + escapeText(profile.id) + '">' + ic("layers") + (bhModConflictsText("Конфликты модов</button>")) : "";
  }
  function mount() {
    if (!session) return;
    if (!current(session)) {
      if (session.scope.isConnected && document.querySelector("[data-mod-conflicts-dialog]") === session.scope &&
          document.querySelector("#dialog")?.open && state?.active !== session.pid) closeDialog();
      return dispose();
    }
    if (session.signature !== signature(session.pid)) load(session).catch(() => {});
  }
  function invalidate(pid) {
    if (session?.pid !== pid) return;
    if (!current(session)) return dispose();
    load(session).catch(() => {});
  }
  async function showFile(pid, file) {
    closeDialog();
    kind = "mods";
    if (await navigateFresh("addons") !== true) return;
    if (state?.active !== pid || view !== "addons" || kind !== "mods") return;
    const input = document.querySelector("[data-care-search]");
    if (!input) return;
    input.value = file;
    input.dispatchEvent(new Event("input", {bubbles: true}));
    input.focus();
  }
  async function action(element) {
    const value = session;
    if (!current(value) || element.closest("[data-mod-conflicts-dialog]") !== value.scope) return;
    if (element.dataset.modConflictsAction === "refresh") return load(value);
    if (value.controller || !value.report || value.report.unavailable) return;
    if (value.signature !== signature(value.pid)) return load(value);
    const index = Number(element.dataset.finding);
    if (!Number.isSafeInteger(index) || index < 0 || index >= 80) return;
    const finding = value.report.findings[index];
    if (!finding) return;
    if (element.dataset.modConflictsAction === "file") {
      const position = Number(element.dataset.file), files = filesFor(finding);
      if (!Number.isSafeInteger(position) || position < 0 || position >= files.length) return;
      return showFile(value.pid, files[position]);
    }
    if (element.dataset.modConflictsAction === "catalog" && finding.search) {
      const profile = state.profiles.find(item => item.id === value.pid);
      dispose(value);
      openModrinth(profile, "mods");
      const form = document.querySelector("#dialog .catalog-search"), input = form?.querySelector("input[type=search]");
      if (input) { input.value = finding.search.query.slice(0, 120); form.requestSubmit(); }
    }
  }
  document.addEventListener("click", event => {
    const element = event.target.closest?.("[data-mod-conflicts-open], [data-mod-conflicts-action]");
    if (!element || element.disabled) return;
    event.preventDefault();
    const result = element.dataset.modConflictsOpen ? open(element.dataset.modConflictsOpen) : action(element);
    Promise.resolve(result).catch(error => notice(error.message, true));
  });
  window.ModConflictsUI = {button, open, mount, invalidate};
})();
