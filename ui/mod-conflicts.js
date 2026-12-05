/* Local metadata advice. It never disables or removes a player's mods. */
"use strict";
(() => {
  const rows = value => Array.isArray(value) ? value : [];
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : 0;
  function hasIssues(report) {
    return Boolean(report && (report.unavailable || rows(report.conflicts).length ||
      rows(report.warnings).length || rows(report.required).some(row => !row.installed) ||
      count(report.summary?.unknown) || report.summary?.partial));
  }
  function validReport(report, pid) {
    const summary = report?.summary;
    return Boolean(report && report.profile?.id === pid && typeof report.revision === "string" &&
      /^[a-f0-9]{64}$/.test(report.revision) && summary && typeof summary === "object" &&
      !Array.isArray(summary) && typeof summary.partial === "boolean" &&
      ["active", "disabled", "checked", "described", "unknown", "missing", "conflicts", "warnings"]
        .every(key => Number.isSafeInteger(summary[key]) && summary[key] >= 0) &&
      summary.checked <= summary.active && summary.described <= summary.checked &&
      summary.unknown === summary.active - summary.described &&
      Array.isArray(report.conflicts) && report.conflicts.every(value => typeof value === "string") &&
      Array.isArray(report.warnings) && report.warnings.every(value => typeof value === "string") &&
      Array.isArray(report.required) && report.required.every(row => row && typeof row === "object" &&
        typeof row.installed === "boolean") &&
      summary.conflicts === report.conflicts.length && summary.warnings === report.warnings.length &&
      summary.missing === report.required.filter(row => !row.installed).length);
  }
  if (typeof module !== "undefined" && module.exports) module.exports = {hasIssues, validReport};
  if (typeof window === "undefined") return;

  const cache = new Map(), requests = new Map(), generations = new Map(), accepted = new Map();
  const review = new Set();
  let refreshTimer;
  const text = value => esc(value ?? "");
  function signature(pid) {
    const profile = state?.profiles?.find(row => row.id === pid);
    return JSON.stringify([profile?.version, profile?.loader,
      state?.active === pid ? rows(state.contents?.mods).map(row => [row.name, row.size]) : null]);
  }
  function slots(pid) {
    return [...document.querySelectorAll("[data-mod-conflicts]")]
      .filter(node => node.dataset.modConflicts === pid);
  }
  function remember(pid, value) {
    cache.delete(pid);
    cache.set(pid, value);
    while (cache.size > 24) {
      const oldest = cache.keys().next().value;
      cache.delete(oldest);
      accepted.delete(oldest);
      review.delete(oldest);
    }
  }
  function failure(pid) {
    return {profile: {id: pid}, revision: "unavailable:" + signature(pid), unavailable: true,
      conflicts: [], required: [], warnings: ["Не удалось проверить состав модов. Можно повторить проверку или запустить сборку, учитывая возможные конфликты."],
      summary: {}, notice: "Результат проверки пока неизвестен."};
  }
  function group(title, values) {
    const items = rows(values);
    if (!items.length) return "";
    return '<div class="mod-conflicts-group"><strong>' + text(title) + "</strong><ul>" +
      items.slice(0, 40).map(value => "<li>" + text(value) + "</li>").join("") + "</ul>" +
      (items.length > 40 ? "<p>Ещё записей: " + (items.length - 40) + ".</p>" : "") + "</div>";
  }
  function paint(pid) {
    const cached = cache.get(pid);
    const entry = cached?.signature === signature(pid) ? cached : null;
    for (const node of slots(pid)) {
      const compact = node.dataset.modConflictsCompact === "1";
      if (!entry) {
        node.hidden = compact;
        node.innerHTML = '<p class="mod-conflicts-loading" role="status">Проверяем состав модов…</p>';
        continue;
      }
      const data = entry.report, issues = hasIssues(data), summary = data.summary || {};
      node.hidden = compact && !issues;
      node.dataset.status = data.unavailable ? "unknown" : rows(data.conflicts).length || count(summary.missing) ? "conflicts" : issues ? "warnings" : "clear";
      const reviewing = review.has(pid) && issues;
      const title = data.unavailable ? "Проверка модов недоступна"
        : issues ? "Возможны конфликты модов" : "Заявленных конфликтов не найдено";
      const totals = data.unavailable ? "" : "Проверено активных JAR: " + count(summary.checked) +
        (count(summary.disabled) ? " · Отключено: " + count(summary.disabled) : "") +
        (count(summary.unknown) ? " · Без подтверждённых метаданных: " + count(summary.unknown) : "");
      const pending = rows(data.required).filter(row => !row.installed)
        .map(row => [row.name || row.id || row.filename, row.version].filter(Boolean).join(" · "));
      const wasOpen = node.querySelector("details")?.open;
      const details = group("Заявленные несовместимости", data.conflicts) +
        group("Не хватает зависимостей", pending) + group("Предупреждения", data.warnings);
      node.innerHTML = '<div class="mod-conflicts-heading"><strong>' + text(title) + "</strong>" +
        '<button type="button" class="btn" data-mod-conflicts-action="refresh">Проверить</button></div>' +
        (totals ? "<p>" + text(totals) + "</p>" : "") +
        (details ? "<details" + (reviewing || wasOpen ? " open" : "") +
          '><summary>Показать подробности</summary>' + details + "</details>" : "") +
        (reviewing ? '<p class="mod-conflicts-review">Проверь предупреждения перед запуском. Игра может не запуститься или работать нестабильно.</p>' : "") +
        '<p class="mod-conflicts-notice">' + text(data.notice || "Проверка учитывает метаданные модов. Конфликты поведения могут проявиться только в игре.") + "</p>" +
        (compact && issues ? '<div class="actions"><button type="button" class="btn" data-mod-conflicts-action="mods">Открыть моды</button>' +
          (reviewing ? '<button type="button" class="btn" data-mod-conflicts-action="continue">Запустить с предупреждениями</button>' : "") + "</div>" : "");
      const check = node.querySelector('[data-mod-conflicts-action="refresh"]');
      if (check) check.disabled = requests.has(pid);
    }
  }
  async function load(pid, refresh = false) {
    const sig = signature(pid), cached = cache.get(pid);
    if (!refresh && cached?.signature === sig) return cached.report;
    if (!refresh && requests.get(pid)?.signature === sig) return requests.get(pid).promise;
    requests.get(pid)?.controller.abort();
    const generation = (generations.get(pid) || 0) + 1;
    generations.set(pid, generation);
    const controller = new AbortController();
    const request = {controller, promise: null, signature: sig};
    request.promise = (async () => {
      let report;
      try {
        report = await api("/api/mod-conflicts?" + new URLSearchParams({id: pid, refresh: refresh ? "1" : "0"}), {signal: controller.signal});
        if (!validReport(report, pid)) throw Error("Unexpected mod report");
      } catch (error) {
        if (error.name === "AbortError") return null;
        report = failure(pid);
      }
      if (generations.get(pid) !== generation || signature(pid) !== sig) return null;
      remember(pid, {signature: sig, report});
      return report;
    })().finally(() => {
      if (requests.get(pid) === request) requests.delete(pid);
      paint(pid);
    });
    requests.set(pid, request);
    paint(pid);
    return request.promise;
  }
  function render(profile, compact = false) {
    if (!profile || ["vanilla", "bta"].includes(profile.loader)) return "";
    return '<section class="mod-conflicts" data-mod-conflicts="' + text(profile.id) +
      '" data-mod-conflicts-compact="' + (compact ? "1" : "0") + '"' +
      (compact ? " hidden" : "") + ' aria-label="Совместимость модов" aria-live="polite"></section>';
  }
  function mount() {
    const ids = new Set([...document.querySelectorAll("[data-mod-conflicts]")].map(node => node.dataset.modConflicts));
    for (const pid of ids) {
      paint(pid);
      load(pid).catch(() => {});
    }
  }
  function invalidate(pid) {
    cache.delete(pid);
    accepted.delete(pid);
    review.delete(pid);
    generations.set(pid, (generations.get(pid) || 0) + 1);
    requests.get(pid)?.controller.abort();
    requests.delete(pid);
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(mount, 150);
  }
  async function beforePlay(pid, isCurrent) {
    const profile = state?.profiles?.find(row => row.id === pid);
    if (!profile || ["vanilla", "bta"].includes(profile.loader)) return isCurrent();
    const report = await load(pid, true);
    if (!report || !isCurrent()) return false;
    if (!hasIssues(report) || accepted.get(pid) === report.revision) {
      review.delete(pid);
      paint(pid);
      return true;
    }
    review.add(pid);
    paint(pid);
    const node = slots(pid).find(node => node.dataset.modConflictsCompact === "1");
    node?.scrollIntoView?.({block: "nearest", behavior: "smooth"});
    node?.querySelector('[data-mod-conflicts-action="continue"]')?.focus({preventScroll: true});
    return false;
  }
  document.addEventListener("click", event => {
    const button = event.target.closest?.("[data-mod-conflicts-action]");
    if (!button || button.disabled) return;
    const pid = button.closest("[data-mod-conflicts]")?.dataset.modConflicts;
    if (!pid || state?.active !== pid) return;
    const action = button.dataset.modConflictsAction;
    if (action === "refresh") {
      load(pid, true).catch(() => {});
    } else if (action === "mods") {
      kind = "mods";
      navigateFresh("addons").catch(error => notice(error.message, true));
    } else if (action === "continue" && view === "home" && review.has(pid)) {
      const report = cache.get(pid)?.report;
      if (!report || !hasIssues(report)) return;
      accepted.set(pid, report.revision);
      dispatch("play").catch(error => notice(error.message, true));
    }
  });
  window.ModConflictsUI = {render, mount, invalidate, beforePlay};
})();
