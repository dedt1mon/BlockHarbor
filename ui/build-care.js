"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhBuildCareText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhBuildCareHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}
/* Build recovery and installed-content manager. Uses the authenticated local API. */
"use strict";
window.BuildCareUI = (() => {
  const cache = new Map(), pending = new Map(), selected = new Map(), queries = new Map();
  const removals = new Set(), toggling = new Set(), revisions = new Map();
  let worldsRequest = 0;
  const text = (v) => esc(v ?? "");
  const date = (v) => new Date(v * 1000).toLocaleString(globalThis.BlockHarborI18n?.locale || "ru-RU", {dateStyle: "medium", timeStyle: "short"});
  const idFor = (pid, category) => pid + ":" + category;
  const chosen = (pid, category) => {
    const key = idFor(pid, category);
    if (!selected.has(key)) selected.set(key, new Set());
    return selected.get(key);
  };
  const signature = () => JSON.stringify([state?.active, state?.contents, state?.job?.id, state?.job?.busy]);
  const feature = (action, data) => api("/api/feature?" + new URLSearchParams({action, ...data}));
  const actionButton = (action, label, icon, extra = "") => `<button type="button" class="btn" data-care="${action}" ${extra}>${icon ? ic(icon) : ""}${label}</button>`;
  async function load(pid, force = false) {
    const sig = signature();
    if (!force && cache.get(pid)?.signature === sig) return cache.get(pid).data;
    if (pending.has(pid)) return pending.get(pid);
    const revision = revisions.get(pid) || 0;
    const request = feature("careState", {id: pid}).then(data => {
      if (revision !== (revisions.get(pid) || 0)) return null;
      cache.set(pid, {data, signature: sig});
      return data;
    }).finally(() => pending.delete(pid));
    pending.set(pid, request);
    return request;
  }
  function rowMarkup(row, pid, category) {
    const key = idFor(pid, category), selectedNames = chosen(pid, category);
    const query = (queries.get(key) || "").toLocaleLowerCase("ru-RU");
    const match = !query || [row.title, row.name, row.description, row.version].join(" ").toLocaleLowerCase("ru-RU").includes(query);
    const enabled = row.enabled !== false;
    const busy = toggling.has(key + ":" + row.name.replace(/\.disabled$/i, ""));
    return (bhBuildCareHtml)`<div class="care-row ${enabled ? "" : "is-disabled"}" data-care-row="${text(row.name)}" ${match ? "" : "hidden"} ${busy ? 'aria-busy="true"' : ""}>
      <input type="checkbox" class="care-select" aria-label="Выбрать ${text(row.title || row.name)}" data-care-select="${text(row.name)}" ${selectedNames.has(row.name) ? "checked" : ""} ${row.managed ? "disabled" : ""}/>
      <span class="installed-icon" aria-hidden="true" data-image="${text(row.icon || "")}">${ic(kinds[category]?.[1] || "cube")}</span>
      <button type="button" class="care-title" data-care-detail="${text(row.name)}"><strong>${text(row.title || row.name)}</strong><span>${text(row.description || row.filename || row.name)}</span></button>
      <span class="care-version">${text(row.version || (bhBuildCareText("Локальный файл")))}${row.pinned ? (bhBuildCareText('<small title="Пропускается при обновлении">Версия закреплена</small>')) : ""}</span>
      <span class="care-size">${fmt(row.size)}</span>
      <div class="care-row-actions">${row.managed ? (bhBuildCareText('<span class="pill">Встроено</span>')) : (bhBuildCareHtml)`<label class="care-switch" title="${enabled ? (bhBuildCareText("Отключить")) : (bhBuildCareText("Включить"))} ${text(row.title || row.name)}"><input type="checkbox" role="switch" aria-label="${enabled ? (bhBuildCareText("Отключить")) : (bhBuildCareText("Включить"))} ${text(row.title || row.name)}" data-care-toggle="${text(row.name)}" ${enabled ? "checked" : ""} ${busy ? "disabled" : ""}/><span aria-hidden="true"></span><b class="sr-only">${enabled ? (bhBuildCareText("Включён")) : (bhBuildCareText("Отключён"))}</b></label><button type="button" class="btn care-item-delete" data-care-remove="${text(row.name)}" aria-label="Удалить ${text(row.title || row.name)}" title="Удалить" ${removals.has(key) || busy ? "disabled" : ""}>${ic("trash")}</button>`}</div>
    </div>`;
  }
  function content(profile, category, fallbackRows = []) {
    const data = cache.get(profile.id)?.data;
    const rows = data?.contents[category] || fallbackRows.map(r => ({...r, enabled: true, title: r.name}));
    const key = idFor(profile.id, category), query = queries.get(key) || "";
    return (bhBuildCareHtml)`<section class="care-content" data-care-content data-care-pid="${text(profile.id)}" data-care-kind="${text(category)}">
      <div class="care-content-head"><label class="care-search">${ic("search")}<input class="field" type="search" data-care-search placeholder="Найти среди установленных…" value="${text(query)}" aria-label="Найти установленное дополнение"/></label></div>
      <div class="care-bulk"><label><input type="checkbox" data-care-all/> Выбрать видимые</label><div class="care-bulk-actions"><span data-care-count>${chosen(profile.id, category).size} выбрано</span>
      ${actionButton("enable", (bhBuildCareText("Включить")), "check")}${actionButton("disable", (bhBuildCareText("Отключить")), "close")}${actionButton("remove", (bhBuildCareText("Удалить")), "trash", removals.has(key) ? "disabled" : "")}</div></div>
      <div class="care-list">${rows.map(r => rowMarkup(r, profile.id, category)).join("") || (bhBuildCareText('<div class="empty">Пока нет установленных дополнений.</div>'))}</div>
    </section>`;
  }
  function context(element) {
    const scope = element.closest("[data-care-pid]");
    return {pid: scope?.dataset.carePid || active()?.id, category: scope?.dataset.careKind || kind};
  }
  async function repaint(pid) {
    cache.delete(pid);
    await load(pid, true);
    await refresh();
    if (active()?.id === pid) render();
  }
  function patchToggle(pid, category, changes) {
    revisions.set(pid, (revisions.get(pid) || 0) + 1);
    const cached = cache.get(pid);
    if (cached) {
      const replaced = new Set(changes.flatMap(change => [change.previousName, change.name]));
      const rows = (cached.data.contents[category] || []).filter(row => !replaced.has(row.name));
      rows.push(...changes.map(change => ({...change})));
      rows.sort((a, b) => String(a.title).localeCompare(String(b.title), "ru") || a.name.localeCompare(b.name, "ru"));
      cached.data.contents[category] = rows;
    }
    // Also fences off any older full-state request in the main application.
    applyContentChanges(pid, category, changes);
    if (cached) cached.signature = signature();
    const container = document.querySelector("[data-care-content]");
    if (container?.dataset.carePid !== pid || container.dataset.careKind !== category) return;
    const visible = new Map([...container.querySelectorAll("[data-care-row]")].map(row => [row.dataset.careRow, row]));
    for (const change of changes) {
      const row = visible.get(change.previousName) || visible.get(change.name);
      if (!row) continue;
      row.dataset.careRow = change.name;
      row.classList.toggle("is-disabled", !change.enabled);
      for (const [selector, key] of [["[data-care-select]", "careSelect"], ["[data-care-detail]", "careDetail"],
                                    ["[data-care-toggle]", "careToggle"], ["[data-care-remove]", "careRemove"]]) {
        const control = row.querySelector(selector);
        if (control) control.dataset[key] = change.name;
      }
      const toggle = row.querySelector("[data-care-toggle]");
      if (toggle) {
        const label = (change.enabled ? (bhBuildCareText("Отключить")) : (bhBuildCareText("Включить"))) + " " + (change.title || change.name);
        toggle.checked = change.enabled;
        toggle.indeterminate = false;
        delete toggle.dataset.careUnknown;
        toggle.setAttribute("aria-label", label);
        const control = toggle.closest(".care-switch");
        control.title = label;
        control.querySelector(".sr-only").textContent = change.enabled ? (bhBuildCareText("Включён")) : (bhBuildCareText("Отключён"));
      }
    }
    for (const input of container.querySelectorAll("[data-care-select], [data-care-all]")) input.checked = false;
    const count = container.querySelector("[data-care-count]");
    if (count) count.textContent = (bhBuildCareText("0 выбрано"));
    if (!cached) {
      // A very early click may beat the first inventory response. Discard that
      // old response, then load once; ordinary clicks never reload the page.
      load(pid, true).then(data => data || load(pid, true)).then(data => {
        if (data && document.querySelector("[data-care-content]") === container) render();
      }).catch(error => notice(error.message, true));
    }
  }
  async function reconcileToggle(pid, category, names) {
    const data = await feature("careState", {id: pid});
    const rows = data.contents?.[category] || [];
    const base = name => name.replace(/\.disabled$/i, "");
    const changes = names.map(name => {
      const row = rows.find(item => item.name === name) || rows.find(item => base(item.name) === base(name));
      if (!row) throw new Error((bhBuildCareText("Файл больше не найден в списке дополнений.")));
      return {...row, previousName: name};
    });
    // Other switches may have succeeded while this request was failing. Apply
    // only these rows, never replace their newer state with the full inventory.
    patchToggle(pid, category, changes);
    return changes;
  }
  function markToggleUnknown(pid, category, names) {
    cache.delete(pid);
    revisions.set(pid, (revisions.get(pid) || 0) + 1);
    const container = document.querySelector("[data-care-content]");
    if (container?.dataset.carePid !== pid || container.dataset.careKind !== category) return;
    for (const toggle of container.querySelectorAll("[data-care-toggle]")) {
      if (!names.includes(toggle.dataset.careToggle)) continue;
      toggle.dataset.careUnknown = "1";
      toggle.indeterminate = true;
      toggle.setAttribute("aria-label", (bhBuildCareText("Состояние не подтверждено. Открой вкладку дополнений заново.")));
      toggle.closest(".care-switch").title = (bhBuildCareText("Состояние не подтверждено. Открой вкладку дополнений заново."));
    }
  }
  function setToggleBusy(pid, category, names, busy) {
    const key = idFor(pid, category);
    const base = name => name.replace(/\.disabled$/i, "");
    for (const name of names) {
      if (busy) toggling.add(key + ":" + base(name)); else toggling.delete(key + ":" + base(name));
    }
    const container = document.querySelector("[data-care-content]");
    if (container?.dataset.carePid !== pid || container.dataset.careKind !== category) return;
    const affected = new Set(names.map(base));
    for (const row of container.querySelectorAll("[data-care-row]")) {
      if (!affected.has(base(row.dataset.careRow))) continue;
      for (const control of row.querySelectorAll("[data-care-toggle], [data-care-remove]")) {
        control.disabled = busy || control.dataset.careUnknown === "1" || (Boolean(control.dataset.careRemove) && removals.has(key));
      }
      if (busy) row.setAttribute("aria-busy", "true"); else row.removeAttribute("aria-busy");
    }
  }
  async function waitJob(action, data, after) {
    await runJob(action, data);
    const expected = lastJob;
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 750));
      const job = await api("/api/job");
      if (job.id !== expected) break;
      if (!job.busy) {
        if (!job.ok) throw new Error(job.message || (bhBuildCareText("Операция не удалась.")));
        await repaint(data.id);
        if (after) await after();
        return;
      }
    }
  }
  async function change(pid, category, names, mode, force = false) {
    if (!names.length) throw new Error((bhBuildCareText("Сначала выбери дополнения.")));
    const isToggle = mode !== "remove";
    if (names.some(name => toggling.has(idFor(pid, category) + ":" + name.replace(/\.disabled$/i, "")))) return false;
    if (isToggle) setToggleBusy(pid, category, names, true);
    try {
      const action = mode === "remove" ? "careRemove" : "careToggle";
      const payload = {id: pid, kind: category, names, enabled: mode === "enable", force};
      const result = await act(action, payload);
      if (result.review) {
        modal((bhBuildCareText("Проверка зависимостей")), `<p>${text(result.message)}</p><ul class="care-warnings">${[...(result.dependents || []).map(v => (bhBuildCareText("Зависит от выбранных файлов: ")) + v), ...(result.warnings || [])].map(v => `<li>${text(v)}</li>`).join("")}</ul><div class="actions">${actionButton("cancel", (bhBuildCareText("Отмена")))}${actionButton("confirm-change", (bhBuildCareText("Всё равно продолжить")), "check")}</div>`);
        document.querySelector('[data-care="confirm-change"]').onclick = async event => {
          try {
            closeDialog();
            if (mode === "remove") await removeContent(pid, category, names, event.currentTarget, true);
            else await change(pid, category, names, mode, true);
          } catch (error) { notice(error.message, true); }
        };
        return false;
      }
      chosen(pid, category).clear();
      notice(result.message || (bhBuildCareText("Изменения сохранены.")));
      if (isToggle && Array.isArray(result.changes)) patchToggle(pid, category, result.changes);
      else await repaint(pid);
      return true;
    } catch (error) {
      if (isToggle) {
        try {
          const actual = await reconcileToggle(pid, category, names);
          chosen(pid, category).clear();
          error.contentReconciled = true;
          if (actual.every(row => row.enabled === (mode === "enable"))) {
            notice((bhBuildCareText("Изменения сохранены. Состояние дополнений проверено.")));
            return true;
          }
        } catch (_) {
          markToggleUnknown(pid, category, names);
          error.contentUnknown = true;
          error.message += (bhBuildCareText(" Состояние дополнений не подтверждено. Открой вкладку дополнений заново."));
        }
      }
      throw error;
    } finally {
      if (isToggle) setToggleBusy(pid, category, names, false);
    }
  }
  async function details(pid, category, name) {
    const data = await feature("careDetails", {id: pid, kind: category, name});
    modal(data.title, (bhBuildCareHtml)`<div class="care-detail"><p>${text(data.description || (bhBuildCareText("Автор не добавил описание в локальный файл.")))}</p>
      <dl><dt>Файл</dt><dd>${text(data.name)}</dd><dt>Версия</dt><dd>${text(data.version || (bhBuildCareText("Не указана")))}</dd><dt>Состояние</dt><dd>${data.enabled ? (bhBuildCareText("Включён")) : (bhBuildCareText("Отключён"))}${data.pinned ? (bhBuildCareText(" · закреплён")) : ""}</dd><dt>Размер</dt><dd>${fmt(data.size)}</dd></dl>
      <h3>Зависимости</h3>${data.requires.length ? `<ul>${data.requires.map(d => `<li><strong>${text(d.id)}</strong> ${text(d.versions.join(" / "))}<span class="care-detail-hint">${d.platform ? (bhBuildCareText("Компонент игры / загрузчика")) : d.installed.length ? (bhBuildCareText("Найдено: ")) + text(d.installed.join(", ")) : d.relation === "required" ? (bhBuildCareText("Обязательный компонент не найден")) : (bhBuildCareText("Необязательный компонент"))}</span></li>`).join("")}</ul>` : (bhBuildCareText('<p class="muted">В метаданных файла зависимости не указаны.</p>'))}
      <h3>Используется другими модами</h3><p>${data.dependents.length ? data.dependents.map(d => text(d.title)).join(", ") : (bhBuildCareText("Обязательных зависимостей от этого файла не найдено."))}</p>
      <p class="care-footnote">Проверка основана на метаданных автора. Отсутствие предупреждений не гарантирует совместимость каждого сочетания модов.</p></div>`);
  }
  const snapshotDeletes = new Set();
  async function deleteSnapshot(pid, sid, element) {
    const key = pid + "/" + sid;
    if (snapshotDeletes.has(key)) return;
    const host = element.closest(".care-recovery"), row = element.closest(".care-point");
    snapshotDeletes.add(key);
    for (const control of row.querySelectorAll("button")) control.disabled = true;
    try {
      const result = await act("careDeleteSnapshot", {id: pid, snapshot: sid});
      cache.delete(pid);
      if (host.isConnected && document.querySelector("#dialog").open) {
        await history(pid, host.dataset.careWorldFilter || "", host);
      }
      notice(result.message);
    } finally {
      snapshotDeletes.delete(key);
      if (row.isConnected) for (const control of row.querySelectorAll("button")) control.disabled = false;
    }
  }
  async function history(pid, world = "", expectedHost = null) {
    const data = await load(pid, true);
    if (expectedHost && (!expectedHost.isConnected || !document.querySelector("#dialog").open)) return;
    const points = data.snapshots.filter(s => !world || s.world === world);
    modal(world ? (bhBuildCareText("Копии мира · ")) + world : (bhBuildCareText("Восстановление сборки")), (bhBuildCareHtml)`<div data-care-pid="${text(pid)}" class="care-recovery" data-care-world-filter="${text(world)}">
      <p>Точка сборки сохраняет дополнения, конфигурацию и настройки. Резервные копии миров хранятся отдельно. Перед откатом текущее состояние тоже сохраняется.</p>
      <div class="care-points" tabindex="0" aria-label="Точки восстановления">${points.length ? points.map(s => (bhBuildCareHtml)`<article class="care-point"><div><strong>${text(s.label)}</strong><span>${s.scope === "world" ? (bhBuildCareText("Мир · ")) + text(s.world) : (bhBuildCareText("Сборка"))} · ${date(s.created)} · ${fmt(s.size)}</span></div><div class="care-point-actions"><button type="button" class="btn" data-care-restore="${text(s.id)}" data-care-scope="${text(s.scope)}" data-care-world="${text(s.world)}" ${snapshotDeletes.has(pid + "/" + s.id) ? "disabled" : ""}>Восстановить</button><button type="button" class="btn care-point-delete" data-care-delete-snapshot="${text(s.id)}" title="Удалить копию" aria-label="Удалить копию ${text(s.label)} от ${date(s.created)}" ${snapshotDeletes.has(pid + "/" + s.id) ? "disabled" : ""}>${ic("trash")}</button></div></article>`).join("") : (bhBuildCareText('<div class="empty">Копий пока нет. Они появятся перед установкой, удалением или обновлением файлов.</div>'))}</div>
      <details class="care-history"><summary>История изменений</summary>${data.history.map(h => `<p><strong>${text(h.action)}</strong><time>${date(h.created)}</time><span>${text(h.detail)}</span></p>`).join("") || (bhBuildCareText('<p>История пока пуста.</p>'))}</details>
      <details class="care-retention"><summary>Хранение копий · занято ${fmt(data.recoveryBytes)}</summary><p>Сохранять последние копии отдельно для сборки и каждого мира. Общий лимит применяется ко всем сборкам; старые точки удаляются автоматически.</p><div class="care-retention-fields"><label>Копий в истории<input class="field" type="number" min="1" max="100" data-care-retention-count value="${data.retention.count}"/></label><label>Общий лимит, МБ<input class="field" type="number" min="128" max="102400" data-care-retention-budget value="${data.retention.budgetMiB}"/></label>${actionButton("retention", (bhBuildCareText("Сохранить лимиты")), "check")}</div><p class="care-footnote">Только что созданная копия сохраняется, даже если сама превышает лимит.</p></details>
    </div>`, {headerActions: actionButton("snapshot", (bhBuildCareText("Создать точку")), "plus", `data-care-pid="${text(pid)}"`)});
  }
  function worlds(profile = active()) {
    if (!profile) return (bhBuildCareText('<div class="empty">Создай сборку, чтобы управлять её мирами.</div>'));
    return (bhBuildCareHtml)`<section class="care-worlds" data-care-pid="${text(profile.id)}" data-care-worlds><div class="care-worlds-head"><div><h2>Миры · ${text(profile.name)}</h2></div><div class="actions"><button type="button" class="btn" data-build-datapacks>${ic("layers")}Датапаки</button>${actionButton("backup-all", (bhBuildCareText("Скопировать все миры")), "copy")}${actionButton("history", (bhBuildCareText("Все копии")), "refresh")}</div></div><div data-care-world-list><div class="empty">Читаем список миров…</div></div></section>`;
  }
  async function mountWorlds(container) {
    const pid = container.dataset.carePid, request = ++worldsRequest;
    const [data, care] = await Promise.all([feature("careWorlds", {id: pid}), load(pid)]);
    if (request !== worldsRequest || !container.isConnected) return;
    container.querySelector("[data-care-world-list]").innerHTML = data.worlds.map(w => {
      const copies = care.snapshots.filter(s => s.scope === "world" && s.world === w.name);
      return (bhBuildCareHtml)`<article class="care-world"><div>${ic("layers")}<strong>${text(w.name)}</strong><span>${fmt(w.size)} · ${date(w.lastPlayed)}</span><small>${copies.length ? (bhBuildCareText("Копий: ")) + copies.length + (bhBuildCareText(" · последняя ")) + date(copies[0].created) : (bhBuildCareText("Резервных копий пока нет"))}</small></div><div class="actions"><button type="button" class="btn" data-care-backup-world="${text(w.name)}">${ic("plus")}Создать копию</button><button type="button" class="btn" data-care-world-history="${text(w.name)}" ${copies.length ? "" : "disabled"}>Восстановить</button></div></article>`;
    }).join("") || (bhBuildCareText('<div class="empty">Сохранённых миров пока нет. Здесь появятся миры, созданные в этой сборке.</div>'));
  }
  function mount() {
    const container = document.querySelector("[data-care-content]");
    if (container) {
      const pid = container.dataset.carePid;
      if (cache.get(pid)?.signature !== signature() && !pending.has(pid)) {
        load(pid).then(data => { if (data && document.querySelector('[data-care-content]')?.dataset.carePid === pid) render(); }).catch(error => notice(error.message, true));
      }
    }
    for (const world of document.querySelectorAll("[data-care-worlds]")) {
      if (!world.dataset.loading) {
        world.dataset.loading = "1";
        mountWorlds(world).catch(error => { if (world.isConnected) world.querySelector("[data-care-world-list]").textContent = error.message; });
      }
    }
  }
  async function handle(action, element) {
    const {pid, category} = context(element);
    if (action === "cancel") return closeDialog();
    if (!pid) throw new Error((bhBuildCareText("Сначала выбери сборку.")));
    if (action === "history") return history(pid);
    if (action === "snapshot") { closeDialog(); return waitJob("careSnapshot", {id: pid}, () => history(pid)); }
    if (action === "backup-all") { closeDialog(); return waitJob("careBackupWorlds", {id: pid}); }
    if (action === "retention") {
      const result = await act("careRetention", {id: pid, count: Number(document.querySelector("[data-care-retention-count]").value), budgetMiB: Number(document.querySelector("[data-care-retention-budget]").value)});
      notice(result.message); return history(pid);
    }
    if (["enable", "disable", "remove"].includes(action)) {
      const names = [...chosen(pid, category)];
      if (!names.length) throw new Error((bhBuildCareText("Сначала выбери дополнения.")));
      if (action === "remove") {
        return removeContent(pid, category, names, element);
      }
      return change(pid, category, names, action);
    }
  }
  async function removeContent(pid, category, names, button, force = false) {
    const key = idFor(pid, category);
    if (removals.has(key) || names.some(name => toggling.has(key + ":" + name.replace(/\.disabled$/i, "")))) return;
    removals.add(key);
    button.disabled = true;
    const setBusy = busy => {
      for (const control of document.querySelectorAll('[data-care-remove], [data-care="remove"]')) {
        const scope = context(control);
        if (scope.pid !== pid || scope.category !== category) continue;
        control.disabled = busy || (control.dataset.careRemove
          ? toggling.has(key + ":" + control.dataset.careRemove.replace(/\.disabled$/i, ""))
          : [...toggling].some(value => value.startsWith(key + ":")));
        if (busy) control.setAttribute("aria-busy", "true");
        else control.removeAttribute("aria-busy");
      }
    };
    setBusy(true);
    try { return await change(pid, category, names, "remove", force); }
    finally {
      removals.delete(key);
      setBusy(false);
      if (button.isConnected) button.disabled = false;
    }
  }
  document.addEventListener("input", event => {
    if (!event.target.matches("[data-care-search]")) return;
    const {pid, category} = context(event.target), query = event.target.value.toLocaleLowerCase("ru-RU");
    queries.set(idFor(pid, category), event.target.value);
    const data = cache.get(pid)?.data?.contents[category] || [];
    for (const row of document.querySelectorAll("[data-care-row]")) {
      const item = data.find(v => v.name === row.dataset.careRow);
      row.hidden = ![item?.title, item?.name, item?.description, item?.version, row.textContent].join(" ").toLocaleLowerCase("ru-RU").includes(query);
    }
  });
  document.addEventListener("change", async event => {
    const target = event.target;
    if (!target.matches("[data-care-select], [data-care-all], [data-care-toggle]")) return;
    const {pid, category} = context(target), selection = chosen(pid, category);
    if (target.matches("[data-care-toggle]")) {
      target.disabled = true;
      try { if (!await change(pid, category, [target.dataset.careToggle], target.checked ? "enable" : "disable")) target.checked = !target.checked; }
      catch (error) {
        if (!error.contentReconciled && !error.contentUnknown) target.checked = !target.checked;
        notice(error.message, true);
      }
      finally { target.disabled = target.dataset.careUnknown === "1"; }
      return;
    }
    const inputs = target.matches("[data-care-all]") ? [...document.querySelectorAll("[data-care-row]:not([hidden]) [data-care-select]:not(:disabled)")] : [target];
    for (const input of inputs) {
      input.checked = target.checked;
      if (target.checked) selection.add(input.dataset.careSelect); else selection.delete(input.dataset.careSelect);
    }
    const count = document.querySelector("[data-care-count]");
    if (count) count.textContent = selection.size + (bhBuildCareText(" выбрано"));
  });
  document.addEventListener("click", async event => {
    const element = event.target.closest("[data-care], [data-care-detail], [data-care-remove], [data-care-restore], [data-care-delete-snapshot], [data-care-backup-world], [data-care-world-history]");
    if (!element || element.disabled || element.dataset.care === "confirm-change") return;
    event.preventDefault();
    const {pid, category} = context(element);
    try {
      if (element.dataset.care) await handle(element.dataset.care, element);
      else if (element.hasAttribute("data-care-detail")) await details(pid, category, element.dataset.careDetail);
      else if (element.hasAttribute("data-care-remove")) await removeContent(pid, category, [element.dataset.careRemove], element);
      else if (element.hasAttribute("data-care-backup-world")) { closeDialog(); await waitJob("careWorldBackup", {id: pid, world: element.dataset.careBackupWorld}); }
      else if (element.hasAttribute("data-care-world-history")) await history(pid, element.dataset.careWorldHistory);
      else if (element.hasAttribute("data-care-delete-snapshot")) await deleteSnapshot(pid, element.dataset.careDeleteSnapshot, element);
      else if (element.hasAttribute("data-care-restore")) {
        const sid = element.dataset.careRestore, world = element.dataset.careWorld;
        modal((bhBuildCareText("Восстановить ")) + (world ? (bhBuildCareText("мир?")) : (bhBuildCareText("сборку?"))), (bhBuildCareHtml)`<p>${world ? (bhBuildCareText("Содержимое мира «")) + text(world) + (bhBuildCareText("» будет заменено выбранной копией.")) : (bhBuildCareText("Будут восстановлены дополнения, конфигурация и настройки запуска. Миры не меняются."))} Текущее состояние будет сохранено перед заменой.</p>`, {
          headerActions: (bhBuildCareText('<button type="button" class="btn main" id="careConfirmRestore">Восстановить</button>')),
          contentSized: true,
        });
        document.querySelector("#careConfirmRestore").onclick = async () => { try { closeDialog(); await waitJob("careRestore", {id: pid, snapshot: sid}); } catch(error) { notice(error.message, true); } };
      }
    } catch (error) { notice(error.message, true); }
  });
  return {content, mount, worlds, invalidate(pid) { cache.delete(pid); }, dispatch: async () => false};
})();
