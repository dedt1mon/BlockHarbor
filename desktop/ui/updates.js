"use strict";

// The inventory and this panel share one profile-scoped update offer. Rust
// retains the release graph and checks every chosen file again before commit.
function createModUpdates({el, prepare, bytes, count, manage, scanUpdates, openBackups}) {
  const maxMods = 128;
  const maxBytes = 2 * 1024 ** 3;
  const ttl = 14 * 60 * 1000;
  let scan, timeout, owner, generation = 0;
  const selected = new Set();

  function heading(title, note = "") {
    $("#modUpdateTitle").textContent = title;
    const details = $("#modUpdateNote");
    details.hidden = !note;
    details.replaceChildren(note);
  }

  function reset() {
    generation++;
    clearTimeout(timeout);
    scan = null;
    selected.clear();
    $("#modUpdateRows").replaceChildren();
    $("#modUpdateResults").hidden = true;
    $("#modUpdateSkipped").open = false;
    $("#modUpdateSkipped div").replaceChildren();
    $("#modUpdateAll").checked = $("#modUpdateAll").indeterminate = false;
    $("#modUpdatePlan").disabled = $("#modUpdateEvery").disabled = true;
    $("#modUpdateCheck").disabled = false;
    heading("Обновления с Modrinth");
  }

  function receipt(value) {
    $("#modUpdateReceipt").hidden = !value?.updates?.length;
    if (value?.updates?.length)
      $("#modUpdateLast").textContent = "Последнее обновление · " + count.format(value.updates.length);
  }

  function completed(rollback) {
    reset();
    heading(rollback ? "Обновление отменено" : "Обновление установлено");
  }

  function stale() {
    reset();
    heading("Список обновлений устарел");
  }

  function limitError(n, size) {
    return n > maxMods ? "Выбери до 128 модов" : size > maxBytes ? "Выбери файлы до 2 ГиБ" : "";
  }

  function selection() {
    const n = selected.size;
    const all = $("#modUpdateAll");
    const limit = Math.min(maxMods, scan.items.length);
    all.checked = n > 0 && n === limit && scan.items.slice(0, limit).every(m => selected.has(m.file));
    all.indeterminate = n > 0 && !all.checked;
    const label = limit < scan.items.length ? "Выбрать первые " + limit : "Выбрать все";
    all.setAttribute("aria-label", label);
    $("#modUpdateSelection").textContent = n ? "Выбрано " + count.format(n) : label;
    const size = n ? scan.items.reduce((sum, item) => selected.has(item.file) ? sum + item.size : sum, 0) : scan.size;
    const warning = limitError(n || scan.items.length, size);
    $("#modUpdateSize").textContent = warning || (size ? bytes(size) : "");
    $("#modUpdateSize").toggleAttribute("data-limit", !!warning);
    // The accent follows the selection, so the primary action cannot
    // silently include extra files the player left unchecked.
    const partial = n > 0 && n < scan.items.length;
    $("#modUpdatePlan").classList.toggle("main", partial);
    $("#modUpdateEvery").classList.toggle("main", !partial);
    $("#modUpdatePlan").disabled = !n || !!warning;
    $("#modUpdateEvery").disabled = !scan.items.length || !!limitError(scan.items.length, scan.size);
  }

  function versions(from, to) {
    const line = el("span", "", "update-version");
    line.dataset.userText = "";
    line.dir = "ltr";
    const arrow = el("i");
    arrow.innerHTML = ic("arrow");
    line.append(el("span", from || "—"), arrow.firstElementChild, el("strong", to || "—"));
    return line;
  }

  function updateRow(item, dates) {
    const row = el("label", "", "panel update-row");
    const box = el("input");
    box.type = "checkbox";
    box.onchange = () => {
      if (box.checked) selected.add(item.file);
      else selected.delete(item.file);
      selection();
    };
    const info = el("span", "", "mod-info");
    info.append(el("strong", item.name || item.file), el("small", item.file, "mod-file"));
    const channel = el("span", "", "update-channel");
    const label = item.kind === "alpha" ? "Альфа" : item.kind === "beta" ? "Бета" : "Релиз";
    const date = new Date(item.date);
    const details = [item.size && bytes(item.size), !isNaN(date) && dates.format(date)].filter(Boolean);
    channel.append(el("strong", label, item.kind === "release" ? "" : "update-beta"),
      el("span", details.join(" · ")));
    row.append(box, info, versions(item.from, item.to), channel);
    return row;
  }

  function skippedRow(item) {
    const row = el("div", "", "mod-info");
    row.append(el("strong", item.name || item.file));
    if (item.name && item.file !== item.name) row.append(el("small", item.file, "mod-file"));
    row.append(el("span", item.reason, "update-skip-reason"));
    return row;
  }

  function render() {
    const {items, checked, current, skipped, disabled} = scan;
    const n = items.length;
    const stats = document.createDocumentFragment();
    function stat(name, value) {
      if (stats.childNodes.length) stats.append(" · ");
      stats.append(el("span", name), " " + count.format(value));
    }
    stat("Включено", checked);
    if (current) stat("Без обновлений", current);
    if (skipped.length) stat("Пропущено", skipped.length);
    if (disabled) stat("Выключено", disabled);
    const title = n ? "Доступно обновлений · " + count.format(n) : !checked
      ? "Нет включённых модов" : skipped.length && !current ? "Проверка не дала результатов"
      : "Подходящих обновлений нет";
    heading(title, stats);
    $("#modUpdateResults").hidden = false;
    $("#modUpdateBatch").hidden = !n;
    const dates = n && new Intl.DateTimeFormat(document.documentElement.lang || "ru", {
      day: "numeric", month: "short", year: "numeric"
    });
    $("#modUpdateRows").replaceChildren(...items.map(item => updateRow(item, dates)));
    selection();
    $("#modUpdateSkipped").hidden = !skipped.length;
    $("#modUpdateSkipped summary").textContent = "Почему пропущены файлы · " + count.format(skipped.length);
    $("#modUpdateSkipped div").replaceChildren(...skipped.map(skippedRow));
    $("#modUpdateSkipped").open = !n && !!skipped.length;
  }

  async function check(force) {
    if ($("#modUpdateView").hidden || !owner || active()?.id !== owner) return;
    reset();
    const epoch = generation;
    const id = owner;
    const channel = $("#modUpdateChannel").value;
    const isHere = () => generation === epoch && owner === id && active()?.id === id && !$("#modUpdateView").hidden;
    heading("Проверяем обновления…");
    $("#modUpdateCheck").disabled = true;
    let result;
    try {
      result = await scanUpdates(id, {beta: channel !== "release", alpha: channel === "alpha"}, force);
    } catch (error) {
      if (isHere()) heading("Не удалось проверить обновления", error?.message || String(error));
      return;
    } finally {
      if (isHere()) $("#modUpdateCheck").disabled = false;
    }
    if (!isHere()) return;
    if (!result) return heading("Не удалось проверить обновления");
    const expires = result.expires ?? Date.now() + ttl;
    if (expires <= Date.now()) return stale();
    scan = {...result, expires, size: result.items.reduce((sum, item) => sum + item.size, 0)};
    if (scan.items.length) timeout = setTimeout(stale, expires - Date.now());
    render();
  }

  function open(id) {
    if (owner !== id) $("#modUpdateChannel").value = "release";
    owner = id;
    return check(false);
  }

  function plan(all) {
    if (!scan || owner !== active()?.id || $("#modUpdateView").hidden || busy()) return;
    if (Date.now() >= scan.expires) return stale();
    const chosen = all ? scan.items : scan.items.filter(m => selected.has(m.file));
    if (!chosen.length || limitError(chosen.length, chosen.reduce((sum, item) => sum + item.size, 0))) return;
    prepare("planUpdates", {token: scan.token, files: chosen.map(item => item.file)});
  }

  function connect() {
    $("#modUpdateBack").onclick = manage;
    $("#modUpdateBackups").onclick = () => openBackups();
    $("#modUpdateCheck").onclick = () => check(true);
    $("#modUpdateChannel").onchange = () => check(true);
    $("#modUpdateAll").onchange = event => {
      if (!scan) return;
      selected.clear();
      const choose = event.target.checked;
      const boxes = $("#modUpdateRows").querySelectorAll("input");
      scan.items.forEach((item, index) => {
        boxes[index].checked = choose && index < maxMods;
        if (boxes[index].checked) selected.add(item.file);
      });
      selection();
    };
    $("#modUpdatePlan").onclick = () => plan(false);
    $("#modUpdateEvery").onclick = () => plan(true);
    $("#modUpdateUndo").onclick = () => {
      if (owner === active()?.id && !$("#modUpdateView").hidden) prepare("undo");
    };
  }

  // Group a replace + install pair under the same title, retaining every
  // extra dependency, reason, warning and optional item supplied by Rust.
  function changes(plan) {
    const replacements = new Map((plan.updates || []).map(u => [u.to, u]));
    const merged = new Set();
    const grouped = plan.changes.map(change => {
      const enable = change.action === "Включить";
      if (!enable && change.action !== "Установить") return change;
      const pair = replacements.get(enable ? change.file.replace(/\.disabled$/i, "") : change.file);
      if (!pair) return change;
      const previous = plan.changes.find(c => c.file === pair.from && c.action === "Заменить");
      if (previous) merged.add(previous);
      const reason = enable ? "Включим скачанную копию «" + change.file + "»." : change.reason;
      return {...change, action: "Обновить", version: "", file: pair.to, reason, pair};
    });
    return grouped.filter(change => !merged.has(change));
  }

  function undo(receipt, installed) {
    const names = new Map(installed.map(m => [m.file, m.name]));
    const reenabled = new Set(receipt.reenabled);
    const changes = receipt.updates.map(u => ({
      action: "Вернуть", name: names.get(u.to) || u.to, file: u.from,
      reason: reenabled.has(u.to) ? "Снова выключим скачанную копию «" + u.to + "»." : "",
      pair: {from: u.to, to: u.from, before: u.after, after: u.before}
    }));
    for (const file of receipt.added) {
      changes.push({action: "Убрать", file, name: names.get(file) || "Добавленная зависимость"});
    }
    for (const file of receipt.enabled) {
      changes.push({action: "Выключить", file, name: names.get(file) || "Включённая зависимость"});
    }
    return {changes, warnings: [], optional: []};
  }

  return {connect, open, receipt, reset, completed, changes, undo, versions};
}
