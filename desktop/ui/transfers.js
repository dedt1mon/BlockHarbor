"use strict";

// Local history is for display only. The native updater remains the only
// authority on the active version, available packages and rollback target.
const UpdateHistory = (() => {
  const prefix = "bh4:transfers:";
  const stable = v => typeof v === "string" && v.length <= 64 && /^4\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/.test(v);
  const recent = new Intl.Collator("en", {numeric:true});
  const sorted = versions => [...new Set(versions)].sort((a,b) => recent.compare(b,a));
  function read(name) {
    try {
      const values = JSON.parse(localStorage.getItem(prefix + name));
      if (Array.isArray(values)) return new Set(values.filter(stable));
    } catch { /* Corrupt or unavailable storage must not block startup. */ }
    return new Set();
  }
  function save(name, versions) {
    try { localStorage.setItem(prefix + name, JSON.stringify([...versions])); }
    catch { /* Keep this window's history. */ }
  }
  const received = read("versions");
  const hidden = read("hidden");
  // Up to 4.0.7 Clear recorded just the current version. Do not resurrect
  // entries from that release or earlier when importing older signed slots.
  let previousClear;
  try { previousClear = localStorage.getItem(prefix + "cleared"); } catch {}
  function record(state) {
    if (!stable(state?.version)) return false;
    const before = received.size;
    const history = Array.isArray(state.history) ? state.history : [];
    const staged = !state.pending?.rollback && state.pending?.version;
    for (const v of [state.version, state.previous, staged, ...history]) {
      if (stable(v)) received.add(v);
    }
    if (received.size === before) return false;
    save("versions", received);
    return true;
  }
  function downloads(exclude) {
    return sorted(received).filter(v => !exclude.includes(v) && !hidden.has(v) &&
      !(stable(previousClear) && recent.compare(v,previousClear) <= 0));
  }
  function clear(versions) {
    for (const v of versions) hidden.add(v);
    save("hidden", hidden);
  }
  function changed(key) {
    if (key !== prefix + "versions" && key !== prefix + "hidden") return false;
    for (const v of read("versions")) received.add(v);
    for (const v of read("hidden")) hidden.add(v);
    return true;
  }
  return {record, downloads, clear, changed, all:() => [...received], sorted};
})();

// Only the Rust updater can identify an update. Never infer it from a download
// name (even a mod may call itself BlockHarbor or end with .bhupdate).
const TransferHistory = (() => {
  const list = document.querySelector("#transferList");
  const clear = document.querySelector("#clearTransfers");
  const toast = document.querySelector("#updateStart");
  const labels = {
    queued:"В очереди", downloading:"Загрузка…", verifying:"Проверка",
    done:"Готово", failed:"Ошибка", cancelled:"Отменено"
  };
  let last, files = [], downloading = "", toastTimer;
  let active = false, clearing = false, revision = 0, timer;
  function completed() {
    if (!last) return [];
    return UpdateHistory.downloads([downloading, last?.pending?.version, last?.available?.version]);
  }
  function draw() {
    if (!active) return;
    const rows = [];
    function row(name, label, fileState) {
      const item = document.createElement("article");
      item.className = "transfer-row transfer-" + (fileState || "done");
      const title = document.createElement(fileState ? "bdi" : "strong");
      title.dir = fileState ? "auto" : "ltr";
      title.textContent = fileState ? name : "BlockHarbor " + name;
      const status = document.createElement("span");
      status.className = "pill";
      status.textContent = label;
      item.append(title, status);
      rows.push(item);
    }
    const target = last?.pending, available = last?.available;
    if (target) row(target.version, target.rollback ? "Откат после перезапуска" : "Установится после перезапуска");
    if (downloading && downloading !== target?.version) row(downloading, labels.downloading);
    if (available && available.version !== target?.version && available.version !== downloading)
      row(available.version, "Пакет проверен");
    const history = completed();
    for (const v of history) row(v, v === last?.version ? "Установлено" : "Ранее получено");
    for (const file of files) row(file.title, labels[file.state], file.state);
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "История загрузок пуста.";
      rows.push(empty);
    }
    clear.disabled = clearing || !(history.length || files.some(f => ["done","failed","cancelled"].includes(f.state)));
    list.replaceChildren(...rows);
  }
  function show(state) {
    UpdateHistory.record(state);
    last = state;
    draw();
  }

  // Read only the session-local file list, and only while Downloads is visible.
  // Clearing supersedes any in-flight read. It never edits the updater journal.
  function visible() {
    return active && !document.hidden && !window.__BH_PARKED;
  }
  async function read(reset = false) {
    clearTimeout(timer);
    if (clearing || !visible()) return;
    const token = ++revision;
    const snapshot = reset ? completed() : [];
    if (reset) clearing = clear.disabled = true;
    try {
      const data = await invoke("hub", {op:{kind:reset ? "clearTransfers" : "transfers"}});
      if (token !== revision) return;
      if (reset) UpdateHistory.clear(snapshot);
      // Byte counts may change without affecting the displayed file rows.
      const next = data.map(({title, state}) => ({title, state}));
      if (JSON.stringify(files) !== JSON.stringify(next)) {
        files = next;
        if (!reset) draw();
      }
    } catch {
      if (reset) report("Не удалось очистить историю загрузок.");
    } finally {
      if (reset) {
        clearing = false;
        draw();
      }
      if (token === revision && visible()) timer = setTimeout(read, 2000);
    }
  }
  function embed(value) {
    active = value;
    read();
  }
  clear.onclick = () => read(true);
  window.addEventListener("storage", event => {
    if (UpdateHistory.changed(event.key)) draw();
  });
  document.addEventListener("visibilitychange", () => read());
  window.addEventListener("bh-tray-state", () => read());

  window.addEventListener("bh-update-start", event => {
    const version = event.detail?.version;
    if (typeof version !== "string" || version === downloading ||
        (version && !/^\d+\.\d+\.\d+$/.test(version))) return;
    downloading = version;
    clearTimeout(toastTimer);
    toast.hidden = !version;
    if (version) {
      toast.querySelector("bdi").textContent = "BlockHarbor " + version;
      toastTimer = setTimeout(() => { toast.hidden = true; }, 4500);
    }
    draw();
  });
  window.addEventListener("bh-update-ready", event => {
    if (event.detail?.version === downloading) downloading = "";
  });
  return {show, embed};
})();

// The bell is a release feed. Its sources are the packaged changelog and
// verified updater metadata. Local activity, arbitrary URLs and logs never enter it.
const ReleaseNews = (() => {
  const byId = id => document.getElementById(id);
  const inbox = byId("inbox"), badge = byId("alerts").querySelector("span");
  const list = byId("notices"), clear = byId("clearAlerts");
  const installed = {
    key:"4.0.8", version:"4.0.8", status:"Установлено",
    notes:[
      "В истории уведомлений BlockHarbor теперь видны предыдущие выпуски. В загрузках сохраняются полученные версии.",
      "Ползунок бокового меню выровнен по центру разделителя.",
      "В списках версий, категорий и сортировки теперь тонкая полоса прокрутки без стрелок."
    ]
  };
  // Bundle past notes for offline access, even if an update was skipped.
  // Never infer that a release was downloaded from this catalogue.
  const archive = new Map([
    ["4.0.7", ["В установщике и списке приложений Windows лаунчер теперь называется BlockHarbor.", "В настройках «Загрузки» теперь находятся сразу под «Директорией».", "Кнопка «Очистить» осталась рядом с заголовком истории загрузок."]],
    ["4.0.6", ["BlockHarbor проверяет обновления при запуске и каждые пять минут, пока открыт.", "Лаунчер сам скачает и проверит обновление. После завершения игры и загрузок он перезапустится.", "Кнопка «Очистить» убирает историю загрузок. Активные задачи и скачанные файлы остаются на месте."]],
    ["4.0.5", ["Нажми на тонкий ползунок у края меню BlockHarbor или потяни его. Всплывающие подсказки убраны.", "В модах, шейдерах, ресурс-паках и картах теперь один фон. У полос прокрутки больше нет стрелок.", "Цветные сообщения о совместимости убраны из списков. Между строками остались тонкие разделители."]],
    ["4.0.4", ["Боковое меню можно свернуть до значков."]],
    ["4.0.3", ["Лаунчер загружает подписанные обновления в фоне."]],
    ["4.0.2", ["Панель действий остаётся на месте при прокрутке списка."]],
    ["4.0.1", ["Добавлен перенос сборок и настроек из версии 3.0.1."]],
    ["4.0.0", ["Лаунчер перешёл на ядро Rust."]]
  ]);
  const prefix = "bh4:releases:";
  const memory = new Map();
  function get(key) {
    try { return localStorage.getItem(prefix + key) || memory.get(key); }
    catch { return memory.get(key); }
  }
  function mark(key, value) {
    memory.set(key,value);
    try { localStorage.setItem(prefix + key, value); } catch { /* Per-window fallback */ }
  }
  function item(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
  }
  function card(entry) {
    const article = document.createElement("article"), head = document.createElement("div");
    head.className = "release-heading";
    const title = item("strong","BlockHarbor " + entry.version), status = item("span",entry.status);
    title.dir = "ltr";
    status.className = "pill";
    head.append(title,status);
    article.append(head);
    if (entry.notes.length) {
      const lines = document.createElement("ul");
      if (entry === offered) lines.setAttribute("data-user-text","");
      for (const line of entry.notes) lines.append(item("li",line));
      article.append(lines);
    }
    return article;
  }
  // Retain previously announced versions even when a new offer replaces
  // one that was never installed. Only persist the version, not package text.
  const announced = new Set();
  try {
    const stored = JSON.parse(get("announced") || "[]");
    if (Array.isArray(stored)) for (const v of stored) {
      if (typeof v === "string" && v.length <= 64 && /^4\.\d+\.\d+$/.test(v)) announced.add(v);
    }
  } catch {}
  let offered, pendingVersion, revision = 0, timer;
  // Only read the local journal. The Rust worker owns network scheduling and
  // can finish a download long after the first window becomes interactive.
  function watch(state) {
    clearTimeout(timer);
    if (!window.__BH_DESK || document.hidden || window.__BH_PARKED ||
        state?.pending || state?.automatic === false || state?.online === false) return;
    timer = setTimeout(refresh, 30000);
  }
  function visible() {
    const past = UpdateHistory.sorted([...archive.keys(), ...UpdateHistory.all(), ...announced])
      .filter(v => v !== offered?.version && v !== installed.version)
      .filter(v => get("cleared:available-" + v) !== "1" || archive.has(v))
      .map(version => ({key:version, version, status:"Выпуск", notes:archive.get(version) || [], past:true}));
    return [offered,installed,...past].filter(x => x && get("cleared:" + x.key) !== "1");
  }
  function render(open = inbox.open) {
    const entries = visible();
    if (open) {
      for (const entry of entries) if (!entry.past) mark("read:" + entry.key, "1");
      list.replaceChildren(...entries.length ? entries.map(card) : [item("p","Здесь появятся обновления BlockHarbor.")]);
      clear.hidden = !entries.length;
    }
    badge.hidden = !entries.some(entry => !entry.past && get("read:" + entry.key) !== "1");
  }
  function sync(state) {
    ++revision;
    watch(state);
    const changed = UpdateHistory.record(state);
    const target = state?.pending, available = state?.available;
    pendingVersion = target?.version;
    const version = pendingVersion || available?.version;
    const previous = offered;
    offered = null;
    if (!target?.rollback && typeof version === "string" && version !== state.version &&
        /^\d+\.\d+\.\d+(?:-(?:alpha|beta)(?:\.\d+)+)?$/.test(version) && version.length<=64) {
      const notes = available?.version === version && typeof available.notes === "string"
        ? available.notes.slice(0,2048).split(/\r?\n/).map(line=>line.trim()).filter(Boolean) : [];
      offered = {key:"available-" + version, version, notes,
        status:target ? "Установится после перезапуска" : "Пакет проверен"};
      if (/^4\.\d+\.\d+$/.test(version) && !announced.has(version)) {
        announced.add(version);
        mark("announced", JSON.stringify([...announced]));
      }
    }
    if (changed || JSON.stringify(previous) !== JSON.stringify(offered)) render();
  }
  async function refresh() {
    clearTimeout(timer);
    const token = ++revision;
    try {
      const state = await invoke("maintenance", {op:{action:"status"}});
      if (token !== revision) return;
      sync(state);
      Maintenance.receive(state);
    } catch {
      if (token === revision) watch();
    }
  }
  function resume() {
    if (!window.__BH_DESK) return;
    if (document.hidden || window.__BH_PARKED) clearTimeout(timer);
    else refresh();
  }
  window.addEventListener("bh-update-ready", event => {
    if (event.detail?.version && event.detail.version !== pendingVersion) refresh();
  });
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("bh-tray-state", resume);
  byId("alerts").onclick = () => {
    inbox.showModal();
    render(true);
    inbox.scrollTop = 0;
    if (window.__BH_DESK) refresh();
  };
  clear.onclick = () => {
    for (const entry of visible()) mark("cleared:" + entry.key, "1");
    render();
    inbox.querySelector("[data-close-box]").focus();
  };
  window.addEventListener("storage", event=>{
    if (event.key?.startsWith(prefix)) render();
  });
  render(false);
  return {sync,refresh};
})();
