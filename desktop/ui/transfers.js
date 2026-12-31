"use strict";

// Only the Rust updater can identify an update. Never infer it from a download
// name (even a mod may call itself BlockHarbor or end with .bhupdate).
const TransferHistory = (() => {
  const list = document.querySelector("#transferList");
  const clear = document.querySelector("#clearTransfers");
  const toast = document.querySelector("#updateStart");
  const storageKey = "bh4:transfers:cleared";
  const labels = {
    queued:"В очереди", downloading:"Загрузка…", verifying:"Проверка",
    done:"Готово", failed:"Ошибка", cancelled:"Отменено"
  };
  let last, cleared, files = [], downloading = "", toastTimer;
  let active = false, clearing = false, revision = 0, timer;
  try { cleared = localStorage.getItem(storageKey); } catch { /* Per-window fallback */ }

  function installed() {
    return last?.previous && last.version !== cleared ? last.version : "";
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
    if (installed()) row(last.version, "Установлено");
    for (const file of files) row(file.title, labels[file.state], file.state);
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "empty";
      empty.textContent = "История загрузок пуста.";
      rows.push(empty);
    }
    clear.disabled = clearing || !(installed() || files.some(f => ["done","failed","cancelled"].includes(f.state)));
    list.replaceChildren(...rows);
  }
  function show(state) {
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
    const version = installed();
    if (reset) clearing = clear.disabled = true;
    try {
      const data = await invoke("hub", {op:{kind:reset ? "clearTransfers" : "transfers"}});
      if (token !== revision) return;
      if (reset && version) {
        cleared = version;
        try { localStorage.setItem(storageKey, version); } catch { /* Per-window fallback */ }
      }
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
    if (event.key !== storageKey) return;
    cleared = event.newValue;
    draw();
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
    key:"4.0.6", version:"4.0.6", status:"Установлено",
    notes:[
      "BlockHarbor проверяет обновления при запуске и каждые пять минут, пока открыт.",
      "Лаунчер сам скачает и проверит обновление. После завершения игры и загрузок он перезапустится.",
      "Кнопка «Очистить» убирает историю загрузок. Активные задачи и скачанные файлы остаются на месте."
    ]
  };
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
      if (entry !== installed) lines.setAttribute("data-user-text","");
      for (const line of entry.notes) lines.append(item("li",line));
      article.append(lines);
    }
    return article;
  }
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
    return [offered,installed].filter(x => x && get("cleared:" + x.key) !== "1");
  }
  function render(open = inbox.open) {
    const entries = visible();
    if (open) {
      for (const entry of entries) mark("read:" + entry.key, "1");
      list.replaceChildren(...entries.length ? entries.map(card) : [item("p","Здесь появятся обновления BlockHarbor.")]);
      clear.hidden = !entries.length;
    }
    badge.hidden = !entries.some(entry => get("read:" + entry.key) !== "1");
  }
  function sync(state) {
    ++revision;
    watch(state);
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
    }
    if (JSON.stringify(previous) !== JSON.stringify(offered)) render();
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
