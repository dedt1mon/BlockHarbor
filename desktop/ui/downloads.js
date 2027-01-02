"use strict";

// Reuse the native Rust task. In classic mode the dock is out of the page
// grid, so receiving a progress event never moves Play or the scroll area.
const DownloadDock = (() => {
  const id = key => document.getElementById(key);
  const dock = id("task"), body = id("downloadProgressBody"), grip = id("downloadToggle");
  const title = id("downloadTitle"), percent = id("downloadPercent"), bar = id("progress");
  const notice = id("noticeActions");
  const location = document.createComment("task and notices");
  dock.before(location);
  let collapsed = false, current, previousMode;
  // The running game can temporarily yield the dock to an add-on job or
  // window preparation. Remember its own disclosure until the game exits.
  let gameFolded = true;
  // A transfer can own several native jobs (inspect, dependencies, commit).
  // Persist the deadline and the user's choice until the writer queue is idle.
  const transfers = new Set(["install","mods","visual","packs","worlds","launcherUpdate"]);
  let batch, foldTimer;
  function finishBatch() {
    clearTimeout(foldTimer);
    foldTimer = batch = undefined;
  }
  function isTransfer() {
    return current && !current.playing && transfers.has(current.kind);
  }
  function armFold() {
    if (!batch || batch.manual || batch.folded || foldTimer !== undefined ||
        !isTransfer() || current.cancelling) return;
    // Choosing a local file can take much longer than the transfer itself.
    if (!batch.until && /^(Выбери|Выбираем) /.test(current.stage)) return;
    batch.until ??= Date.now()+3000;
    const owner = batch;
    foldTimer = setTimeout(() => {
      foldTimer = undefined;
      if (batch !== owner || owner.manual || !isTransfer() || current.cancelling) return;
      // Never take the keyboard away from an actionable control.
      if (body.contains(document.activeElement) || id("cancel").matches(":hover")) {
        owner.manual = true;
        return;
      }
      owner.folded = true;
      dock.setAttribute("data-drawer-motion", "");
      collapse(true);
    }, Math.max(0, batch.until-Date.now()));
  }
  function collapse(value) {
    collapsed = value;
    dock.dataset.collapsed = String(value);
    grip.title = current?.playing ? (value ? "Развернуть" : "Свернуть")
      : value ? "Показать загрузки" : "Скрыть загрузки";
    grip.setAttribute("aria-label", grip.title);
    grip.setAttribute("aria-expanded", String(!value));
    body.inert = value;
  }
  grip.onclick = () => {
    if (previousMode === "playing") gameFolded = !collapsed;
    if (batch && isTransfer()) {
      clearTimeout(foldTimer);
      foldTimer = undefined;
      batch.manual = true;
      batch.folded = !collapsed;
    }
    dock.setAttribute("data-drawer-motion", "");
    collapse(!collapsed);
  };
  function hidePopover() {
    if (dock.hidePopover && dock.matches(":popover-open")) dock.hidePopover();
  }
  // An existing approval dialog owns focus. If it also owns the current
  // transfer, its Cancel must remain keyboard accessible, even on WebView2.
  function relocate() {
    const floating = dock.hasAttribute("data-dock") && !dock.hidden;
    const owner = floating && !dock.classList.contains("playing") &&
      [...document.querySelectorAll("dialog[open]")].at(-1);
    const parent = owner || document.body;
    if (dock.parentElement !== parent) {
      hidePopover();
      if (owner) parent.append(dock);
      else location.after(dock);
    }
    if (!floating || !owner) {
      hidePopover();
      dock.removeAttribute("popover");
    } else if (dock.showPopover && !dock.matches(":popover-open")) {
      dock.setAttribute("popover", "manual");
      try { dock.showPopover(); } catch { dock.removeAttribute("popover"); }
    }
  }
  function paint() {
    if (!current) return;
    const {kind, playing, preparingWindow, warning, stage, cancelling} = current;
    const mode = !playing ? kind : preparingWindow ? "window" : warning ? "warning" : "playing";
    dock.toggleAttribute("data-dock", true);
    grip.hidden = false;
    if (previousMode !== mode) {
      clearTimeout(foldTimer);
      foldTimer = undefined;
      if (isTransfer()) batch ??= {folded:false,manual:false};
      dock.removeAttribute("data-drawer-motion");
      collapse(mode === "playing" ? gameFolded : isTransfer() && batch.folded);
    }
    armFold();
    previousMode = mode;
    title.hidden = playing;
    const label = kind === "install" || kind === "launch" ? "Подготовка сборки"
      : kind === "mods" || kind === "visual" ? "Установка дополнений"
      : kind === "launcherUpdate" ? "Обновление BlockHarbor"
      : kind === "packs" ? "Импорт сборки"
      : kind === "worlds" ? "Миры" : kind === "diagnostics" ? "Диагностика" : "Загрузка файлов";
    if (title.dataset.label !== label) {
      title.dataset.label = label;
      title.textContent = label;
    }
    percent.hidden = playing || !bar.hasAttribute("value");
    if (!percent.hidden) {
      const n = Math.min(100, Math.max(0, Math.floor(100 * bar.value / bar.max)));
      percent.textContent = n + "%";
    }
    const metric = id("metric").textContent;
    bar.title = metric;
    id("stage").title = stage;
    id("cancel").title = cancelling ? "Отмена…" : "Отменить";
    id("cancel").setAttribute("aria-label", id("cancel").title);
    relocate();
  }
  function render(status) {
    current = status;
    paint();
  }
  // Only the native updater owns verification, installation and the idle
  // gate. Keep the latest transfer while an interactive job owns the dock.
  let update;
  const updateLabels={
    read:"Получаем пакет обновления",download:"Скачиваем обновление",
    verify:"Проверяем подпись и файлы",install:"Устанавливаем обновление",
    ready:"Ожидаем безопасного перезапуска"
  };
  function showUpdate() {
    if (!update || current && current.kind!=="launcherUpdate") return;
    const {stage,done,total,version}=update;
    dock.hidden=false;
    dock.classList.remove("playing","warning");
    id("playingHint").hidden=true;
    id("cancel").hidden=id("cancel").disabled=true;
    id("taskName").textContent=version ? "BlockHarbor "+version : "BlockHarbor";
    id("stage").textContent=updateLabels[stage];
    bar.hidden=false;
    if (total>0) {
      bar.max=total; bar.value=done;
      id("metric").textContent=(done/1048576).toFixed(1)+" / "+(total/1048576).toFixed(1)+" МиБ";
    } else {
      bar.removeAttribute("value");
      id("metric").textContent="";
    }
    render({kind:"launcherUpdate",stage:updateLabels[stage]});
  }
  function updateEvent(stage,text="",done=0,total=0) {
    if (stage==="error" || stage==="clear") {
      update=undefined;
      if (current?.kind==="launcherUpdate") {
        dock.hidden=true;
        finishBatch(); reset();
      }
      if(stage==="error") warn(text||"Не удалось проверить обновление.","launcherUpdate");
      return;
    }
    if (!Object.hasOwn(updateLabels,stage) || !Number.isSafeInteger(done) ||
        !Number.isSafeInteger(total) || done<0 || total<done) return;
    if(stage==="read" && !done || stage==="download" && !done) clearAlert("launcherUpdate");
    const version=/^4\.\d+\.\d+$/.test(text) ? text : update?.version;
    if (stage==="ready" && update?.stage===stage && version===update.version) return;
    update={stage,version,done,total};
    showUpdate();
  }
  window.addEventListener("bh-update-progress",({detail:d})=>{if(d) updateEvent(d.stage,d.text,d.done,d.total);});
  window.addEventListener("bh-update-start",({detail:d})=>{
    if(d?.version==="") updateEvent("clear");
    else if(/^4\.\d+\.\d+$/.test(d?.version)) updateEvent("download",d.version);
  });
  window.addEventListener("bh-update-ready",({detail:d})=>{
    if(/^4\.\d+\.\d+$/.test(d?.version)) updateEvent("ready",d.version);
  });
  function reset() {
    if (update) queueMicrotask(showUpdate);
    clearTimeout(foldTimer);
    foldTimer = undefined;
    current = previousMode = null;
    gameFolded = true;
    dock.removeAttribute("data-drawer-motion");
    dock.removeAttribute("data-dock");
    collapse(false);
    relocate();
  }
  // A single timed region for transient feedback. The optional recovery
  // controls stay together with the failed task. No history entry or badge.
  const issue = id("importIssue");
  notice.setAttribute("role","alert");
  notice.setAttribute("aria-atomic","true");
  issue.setAttribute("aria-atomic","true");
  document.body.append(notice);
  let visible, key, timer, expiresAt, dialogOwner;
  function alignAlert() {
    if (!visible) return;
    const height = dock.hidden || !dock.hasAttribute("data-dock") ? 0 : dock.getBoundingClientRect().height;
    visible.style.setProperty("--dock-offset", height ? Math.ceil(height+12)+"px" : "0px");
  }
  function attachAlert() {
    if (!visible) return;
    // An ordinary fixed element would be inert under showModal(). Use
    // a manual top layer popover in that dialog without taking its focus.
    const owner = dialogOwner?.isConnected && dialogOwner.open && dialogOwner;
    const parent = owner || document.body;
    if (visible.parentElement !== parent) {
      if (visible.hidePopover && visible.matches(":popover-open")) visible.hidePopover();
      parent.append(visible);
    }
    if (!owner) visible.removeAttribute("popover");
    else if (visible.showPopover && !visible.matches(":popover-open")) {
      visible.setAttribute("popover","manual");
      try { visible.showPopover(); } catch { visible.removeAttribute("popover"); }
    }
    alignAlert();
  }
  function clearAlert(source) {
    if (!visible || (source && source!==key)) return;
    clearTimeout(timer);
    if (visible.hidePopover && visible.matches(":popover-open")) visible.hidePopover();
    visible.removeAttribute("popover");
    visible.hidden = true;
    visible.removeAttribute("data-coop-alert");
    visible.removeAttribute("data-theme-success");
    if (visible.parentElement!==document.body) document.body.append(visible);
    visible = key = dialogOwner = null;
    issue.textContent = "";
    delete notice.dataset.failedBuild;
    id("goToDiagnostics").hidden = id("failedDownload").hidden = id("repeatInstall").hidden = true;
    id("operationError").textContent = "";
  }
  function display(node,reason,source) {
    const raw = String(reason?.message || reason || "");
    if (!raw) return clearAlert(source);
    const label = window.BlockHarborLanguage?.text(raw) || raw;
    if (node!==visible) clearAlert();
    key = source;
    node.toggleAttribute("data-coop-alert", source === "coop" || source === "steam" || source === "team");
    node.toggleAttribute("data-theme-success", source==="themeSuccess");
    if (node===issue) node.setAttribute("role",source==="themeSuccess"?"status":"alert");
    visible = node;
    dialogOwner = [...document.querySelectorAll("dialog[open]")].at(-1);
    const output = node===issue ? node : id("operationError");
    if (output.textContent!==label) output.textContent = label;
    node.hidden = false;
    attachAlert();
    clearTimeout(timer);
    expiresAt = Date.now()+5000;
    timer = setTimeout(()=>clearAlert(),5000);
  }
  function warn(reason, source="validation") { display(issue,reason,source); }
  function arrive(error) {
    if (!error) return clearAlert("task");
    delete notice.dataset.failedBuild;
    id("goToDiagnostics").hidden = id("failedDownload").hidden = id("repeatInstall").hidden = true;
    display(notice,error,"task");
  }
  id("dismissIssue").onclick = () => clearAlert();
  new ResizeObserver(alignAlert).observe(dock);
  document.addEventListener("visibilitychange",()=>{
    if (visible && Date.now()>=expiresAt) clearAlert();
  });
  function failed(profile) {
    if (!profile) return;
    notice.dataset.failedBuild = profile.id;
    id("failedDownload").querySelector("[data-user-text]").textContent = profile.name;
    syncRetry();
  }
  function syncRetry() {
    if (!notice.dataset.failedBuild) return;
    const same = active()?.id === notice.dataset.failedBuild;
    if (!same) return arrive();
    id("failedDownload").hidden = id("repeatInstall").hidden = false;
    id("repeatInstall").disabled = !!pendingSelections || busy();
  }
  id("repeatInstall").onclick = () => {
    if (pendingSelections || busy() || active()?.id !== notice.dataset.failedBuild) return;
    arrive();
    start("install");
  };
  new MutationObserver(() => { if (!dock.hidden) relocate(); attachAlert(); })
    .observe(document.body, {subtree:true, attributes:true, attributeFilter:["open"]});
  return {render,reset,finishBatch,arrive,failed,syncRetry,warn,clearAlert};
})();

/* A local save receipt: decorative movement to Downloads, never a notification. */
(() => {
  "use strict";
  const flights = new Set(), receipts = new Map();
  const DURATION = 760, MAX_FLIGHTS = 6;
  const documentIcon = '<svg viewBox="0 0 24 26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path fill="var(--card)" d="M4 3q0-1 1-1h9l6 6v15q0 1-1 1H5q-1 0-1-1z"/><path d="M14 2v6h6M12 11v9m-4-4 4 4 4-4"/></svg>';

  function reducedMotion() {
    return document.documentElement.classList.contains("reduce-fx") || document.body.classList.contains("reduced-motion") ||
      Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  }
  function center(element) {
    if (!element?.isConnected) return null;
    const rect = element.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) return null;
    const point = {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
    return Number.isFinite(point.x) && Number.isFinite(point.y) ? point : null;
  }
  function inViewport(point) {
    return {x: Math.max(18, Math.min(window.innerWidth - 18, point.x)),
            y: Math.max(18, Math.min(window.innerHeight - 18, point.y))};
  }
  function capture(button) {
    // Keep a point in case a refresh replaces the initiating button while the
    // native writer is preparing its file. Prefer its live bounds on success.
    return {button, point: center(button)};
  }
  function receive(folder) {
    clearTimeout(receipts.get(folder));
    folder.classList.add("download-arrival-received");
    receipts.set(folder, setTimeout(() => {
      folder.classList.remove("download-arrival-received");
      receipts.delete(folder);
    }, 600));
  }
  function stop(flight, received = false) {
    cancelAnimationFrame(flight.frame);
    flight.node.remove();
    flights.delete(flight);
    if (received && flight.folder.isConnected) receive(flight.folder);
  }
  function cancelAll() {
    for (const flight of [...flights]) stop(flight);
    for (const [folder, timer] of receipts) {
      clearTimeout(timer);
      folder.classList.remove("download-arrival-received");
    }
    receipts.clear();
  }
  function complete(origin) {
    const folder = [document.getElementById("downloads"), document.querySelector(".header-downloads")].find(button => center(button));
    if (document.hidden || !folder) return false;
    let start = center(origin?.button) || origin?.point;
    if (!start || reducedMotion() || typeof requestAnimationFrame !== "function") {
      receive(folder);
      return false;
    }
    // A long export can finish after scrolling or navigation. Start inside the
    // current viewport instead of sending a file across an obsolete page.
    start = inViewport(start);
    while (flights.size >= MAX_FLIGHTS) stop(flights.values().next().value);
    const node = document.createElement("span");
    node.className = "download-arrival";
    node.setAttribute("aria-hidden", "true");
    node.innerHTML = documentIcon;
    node.style.transform = `translate3d(${start.x}px, ${start.y}px, 0) translate(-50%, -50%)`;
    document.body.append(node);
    const flight = {node, folder, frame: 0, started: null};
    flights.add(flight);
    function frame(now) {
      if (document.hidden) return stop(flight);
      const currentTarget = center(folder);
      if (!currentTarget) return stop(flight);
      // The classic header scrolls with main. A folder beyond the viewport
      // receives the flight at that edge without moving the user's page.
      const target = inViewport(currentTarget);
      if (reducedMotion()) return stop(flight, true);
      if (flight.started === null) flight.started = now;
      const progress = Math.min(1, (now - flight.started) / DURATION);
      const t = 1 - (1 - progress) ** 2;
      const control = {x: (start.x + target.x) / 2,
        y: Math.max(14, Math.min(start.y, target.y) - Math.min(100, Math.hypot(target.x - start.x, target.y - start.y) * 0.18))};
      const x = (1-t) ** 2 * start.x + 2 * (1-t) * t * control.x + t ** 2 * target.x;
      const y = (1-t) ** 2 * start.y + 2 * (1-t) * t * control.y + t ** 2 * target.y;
      node.style.transform = `translate3d(${x}px, ${y}px, 0) translate(-50%, -50%) rotate(${-12 * Math.sin(t * Math.PI)}deg) scale(${1 - t * 0.82})`;
      node.style.opacity = String(Math.min(1, (1 - progress) * 4));
      if (progress >= 1) return stop(flight, true);
      flight.frame = requestAnimationFrame(frame);
    }
    flight.frame = requestAnimationFrame(frame);
    return true;
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) cancelAll(); });
  window.addEventListener("pagehide", cancelAll);
  window.DownloadArrivalUI = Object.freeze({capture, complete});
})();

