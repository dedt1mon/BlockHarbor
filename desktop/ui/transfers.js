"use strict";

// Only the Rust updater can identify an update. Never infer it from a download
// name (even a mod may call itself BlockHarbor or end with .bhupdate).
const TransferHistory = (() => {
  const list = document.querySelector("#transferList");
  let last;
  function show(state) {
    last = state;
    const rows = [];
    function row(version,label) {
      const item = document.createElement("article");
      item.className = "transfer-row transfer-done";
      const title = document.createElement("strong"), status = document.createElement("span");
      title.dir="ltr";
      title.textContent="BlockHarbor " + version;
      status.className="pill";
      status.textContent=label;
      item.append(title,status);
      rows.push(item);
    }
    const target = state?.pending;
    if (target) row(target.version, target.rollback ? "Откат после перезапуска" : "Установится после перезапуска");
    const available = state?.available;
    if (available && available.version!==target?.version) row(available.version, "Пакет проверен");
    if (state?.previous) row(state.version, "Установлено");
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className="empty";
      empty.textContent=state ? "Здесь появятся обновления BlockHarbor." : "Нет данных об обновлениях.";
      rows.push(empty);
    }
    list.replaceChildren(...rows);
  }
  window.addEventListener("bhLanguage",()=>show(last));
  return {show};
})();

// The bell is a release feed. Its sources are the packaged changelog and
// verified updater metadata. Local activity, arbitrary URLs and logs never enter it.
const ReleaseNews = (() => {
  const byId = id => document.getElementById(id);
  const inbox = byId("inbox"), badge = byId("alerts").querySelector("span");
  const list = byId("notices"), clear = byId("clearAlerts");
  const installed = {
    key:"4.0.5", version:"4.0.5", status:"Установлено",
    notes:[
      "Нажми на тонкий ползунок у края меню BlockHarbor или потяни его. Всплывающие подсказки убраны.",
      "В модах, шейдерах, ресурс-паках и картах теперь один фон. У полос прокрутки больше нет стрелок.",
      "Цветные сообщения о совместимости убраны из списков. Между строками остались тонкие разделители."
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
  let offered, revision = 0, timer;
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
    const version = target?.version || available?.version;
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
