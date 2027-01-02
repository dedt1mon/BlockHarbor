"use strict";

const $ = selector => document.querySelector(selector);
// Tauri 2.12.7 injects its core IPC before our initialization script.
// Avoid loading the complete global API to call four window commands.
// The target label and commands are fixed, as in capabilities/main.json.
const invoke = (command, args) => window.__TAURI_INTERNALS__.invoke(command, args);
const mainWindow = Object.freeze({
  isMaximized: () => invoke("plugin:window|is_maximized", {label:"main"}),
  minimize: () => invoke("plugin:window|minimize", {label:"main"}),
  toggleMaximize: () => invoke("plugin:window|toggle_maximize", {label:"main"}),
  close: () => invoke("plugin:window|close", {label:"main"}),
});
const loaders = Object.fromEntries([...$("#loader").options].map(option => [option.value, option.text]));
// Home is a saved preference. Library tools and Steam can work with another
// profile without changing it. Keep the origin through nested add-on tabs.
let toolsFromHome = false, pendingHome;
const workingProfile = () => model?.profiles.find(p => p.id === model.active);
const homeId = () => pendingHome?.id ?? model?.home ?? model?.active;
const homeProfile = () => model?.profiles.find(p => p.id === homeId());
const profileSource = () => page === "home" || toolsFromHome ? homeProfile : workingProfile;
const active = () => profileSource()();
let model, page = "home", job;
// An observed JVM is not a foreground writer. Preserve its identity even
// while the download panel belongs to a different instance.
const gameSession = () => job?.session || (job?.playing && job.kind === "launch" ? job : null);
const gameFor = id => {
  const game = gameSession();
  return game?.id === id ? game : game?.otherGames?.find(g=>g.id===id);
};
const busy = () => !!job && (!job.playing || job.preparingWindow || job.kind !== "launch");
const backgroundJob = () => !!job && ["install","mods","visual","worlds","packs","diagnostics"].includes(job.kind) && !job.playing;
const interfaceLocked = () => busy() && !backgroundJob() && !job.finishing;
const canCreate = () => !interfaceLocked();
const needsProfile = () => !model.nickname;
let sequence = Promise.resolve(), pendingSelections = 0;

// The state returned by a write already contains the updated profiles.
// Serialize it with refreshes so a slow IPC response cannot undo a later edit.
function update(op) {
  // The select element shows the new option before Rust confirms the
  // active build. Hold launch/install actions for the entire queued write.
  if (op?.action === "select" || op?.action === "selectContext") {
    pendingSelections++;
    syncBuildActions();
    return commit("apply", {op}).finally(() => {
      pendingSelections--;
      syncBuildActions();
    });
  }
  return op ? commit("apply", {op}) : commit("state");
}
function commit(command, args) {
  const request = sequence.then(async () => {
    const next = await invoke(command, args);
    // Read the position at commit time. The user may have scrolled or left
    // the library while the filesystem operation was pending.
    const preserveList = page === "builds" && !$("#packLibrary").hidden &&
      ["delete", "trashSelected", "trashAll"].includes(args?.op?.action);
    const top = preserveList ? $("#buildListScroll").scrollTop : 0;
    const themeChanged = model?.season !== next.season;
    if (model?.active!==next.active || args?.op) AddonInventory.reset();
    model = next;
    // An older database reply must not repaint over a newer click.
    if (!previewSeason && (themeChanged || args?.op?.action === "season")) theme();
    render();
    if (preserveList && page === "builds") $("#buildListScroll").scrollTop = top;
    if (window.__BH_DESK) Authors.activate(active());
    return next;
  });
  sequence = request.catch(() => {});
  return request;
}

function notify(message, error = false) {
  $("#message").textContent = String(message);
  if (error) DownloadDock.arrive(message);
}
function report(error) {
  if (["mods","worlds","visual","packs"].includes(job?.kind)) return LocalTransfer.issue(error);
  notify(error?.message || error, true);
}
const maximize = $('[data-native-window="maximize"]');
let resizeTimer;
async function windowMode() {
  try {
    const full = await mainWindow.isMaximized();
    document.getElementById("windowBar").toggleAttribute("data-maximized", Boolean(full));
    maximize.setAttribute("aria-label", full ? "Восстановить размер" : "Развернуть");
    maximize.querySelector("path").setAttribute("d",
      full ? "M3 5h8v8H3z M5 5V3h8v8h-2" : "M3.5 3.5h9v9h-9z");
  } catch (error) { report(error); }
}
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(windowMode, 55);
});
let closingWindow = false;
let handingOff = false, updateStarted = -Infinity;
window.addEventListener("bh-update-progress", ({detail})=>{
  if (detail?.stage==="read" && !detail.done) updateStarted=performance.now();
});
window.addEventListener("bh-update-start", event => {
  updateStarted = event.detail?.version ? performance.now() : -Infinity;
});
// The worker repeats ready until the handoff succeeds. Keep pending edits
// and gameplay intact, even if they start while preferences are flushing.
function mayRestart() {
  return model && !closingWindow && !job && !pendingSelections && !pendingHome &&
    !saving && !savingStarter && !playRequests.size && !editor.open &&
    !document.querySelector("dialog[open]:not(#inbox):has(input,textarea,select)") &&
    !document.activeElement?.matches('input:not([type]),input[type="text"],textarea,[contenteditable=true]');
}
window.addEventListener("bh-update-ready", async event => {
  if (!window.__BH_DESK || !event.detail?.version || handingOff || !mayRestart()) return;
  handingOff = true;
  let accepted = false;
  try {
    const delay = updateStarted + 1800 - performance.now();
    if (delay > 0) await new Promise(done => setTimeout(done, delay));
    await sequence;
    await finishSeason();
    if (mayRestart() && !savingSeason && !publishingIcon) {
      // No path, version or command comes from the webview.
      accepted = await invoke("desk", {op:{kind:"restartUpdate"}}) === true;
    }
  } catch (error) {
    DownloadDock.warn(String(error?.message||error),"launcherUpdate");
  }
  finally { handingOff = accepted; }
});
const thisBarControls = $("#windowBar .window-controls");
$("#windowBar").onclick = async event => {
  const control = event.target.closest("button[data-native-window]");
  if (!control || control.parentElement !== thisBarControls || control.disabled) return;
  // The compositor can deliver the click queued just before a maximize/DPI
  // change. Use the current rect in CSS pixels. Keyboard activation has no XY.
  if (event.detail > 0) {
    const r = control.getBoundingClientRect();
    if (event.clientX < r.left || event.clientX >= r.right ||
        event.clientY < r.top || event.clientY >= r.bottom) return;
  }
  const action = control.dataset.nativeWindow;
  try {
    const current = mainWindow;
    if (action === "minimize") await current.minimize();
    if (action === "maximize") await current.toggleMaximize();
    if (action === "close" && !closingWindow) {
      closingWindow = true;
      try {
        if (pendingHome) await sequence;
        await finishSeason();
        await current.close();
      }
      finally { closingWindow = false; }
    }
  } catch (error) { report(error); }
};
document.addEventListener("contextmenu", event => {
  if (!event.target.closest("input,textarea")) event.preventDefault();
});
document.addEventListener("keydown", event => {
  if (["F5", "F12"].includes(event.key) ||
      (event.ctrlKey && ["r", "+", "=", "-", "0"].includes(event.key.toLowerCase()))) event.preventDefault();
});
window.addEventListener("wheel", event => {
  if (event.ctrlKey) event.preventDefault();
}, {passive: false});

// Keep model.season authoritative until SQLite commits. The caption,
// native window and scene can already display the user's latest choice.
let previewSeason, themeQueued = false;
const displaySeason = () => previewSeason || model?.season || "auto";

function drawHarbor(canvas, size) {
  if (!canvas) return;
  // The resize notification already contains the final box after the
  // welcome panel, selected build, font and language have been applied.
  const width = size?.width ?? canvas.clientWidth;
  const height = size?.height ?? canvas.clientHeight;
  if (!width || !height) return;
  // Preserve the logical pixel-art scene, but paint directly to physical
  // pixels. Bound the animation's final blit on very large monitors.
  const scale = Math.min(window.devicePixelRatio || 1, 4096 / width, 2048 / height);
  const w = Math.max(1, Math.round(width * scale));
  const h = Math.max(1, Math.round(height * scale));
  const season = HarborSeasons.current(displaySeason());
  if (canvas.width === w && canvas.height === h && canvas.dataset.panorama === season) return;
  const resized=canvas.width!==w || canvas.height!==h;
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
  if (HarborArt.draw(canvas, season, false, resized)===false) {
    canvas.dataset.pendingScene=season;
    return;
  }
  delete canvas.dataset.pendingScene;
  canvas.dataset.panorama = season;
}
// Keep at most one IPC in flight and only the newest successor. The native
// acknowledgement is for the window update, independent of Explorer's I/O.
let publishingIcon = false, pendingIcon, requestedIcon, iconFrame;
function previewLogo() {
  if (iconFrame || !window.__BH_DESK) return;
  iconFrame = requestAnimationFrame(() => publishIcon({preview:true}));
}
async function publishIcon({preview=false, force=false} = {}) {
  if (iconFrame) cancelAnimationFrame(iconFrame);
  iconFrame = undefined;
  // Initial state and saved appearance arrive independently. Keep the native
  // startup icon until both are ready instead of briefly publishing defaults.
  if (!model || !window.__BH_DESK || !window.Classic?.logoReady) return;
  const season = displaySeason();
  const logo = AppearanceColors.normalizeHex(Classic.pref.detailColors?.logo) || undefined;
  if (!force && requestedIcon?.season === season && requestedIcon.logo === logo &&
      (preview || !requestedIcon.preview)) return;
  const op = {kind:"icon", season};
  if (logo) op.logo = logo;
  if (preview) op.preview = true;
  requestedIcon = pendingIcon = op;
  if (publishingIcon) return;
  publishingIcon = true;
  try {
    while (pendingIcon) {
      const op = pendingIcon;
      pendingIcon = undefined;
      try { await invoke("desk", {op}); }
      catch (error) {
        if (!pendingIcon) {
          requestedIcon = undefined;
          if (!op.preview) report(error);
        }
      }
    }
  } finally { publishingIcon = false; }
}
function theme() {
  const season = displaySeason();
  // Also refresh a newly pinned shortcut on a repeated click, or the
  // effective calendar season when "auto" remains selected.
  publishIcon({force:true});
  if (window.Classic) Classic.colors();
  else AppearanceColors.apply(HarborSeasons.palette({season}));
  HarborSeasons.sync(season, theme);
}
// The settings markup is not needed to paint the seasonal canvas. An
// immediate settings click mounts it synchronously, even in a hidden WebView.
function ensureBackdrop() {
  if ($("#themes").childElementCount || !window.mountBackdrop) return;
  $("#themes").innerHTML = HarborSeasons.panel();
  window.mountBackdrop();
  if (model) HarborSeasons.sync(displaySeason(), theme);
}
function fitTitle() {
  const title = $("#heroTitle");
  if (page !== "home" || !active()) return;
  title.classList.remove("fit-title", "compact-title");
  const width = title.clientWidth;
  if (!width) return;
  const natural = title.scrollWidth;
  if (natural <= width + 1) return;
  // Scale a slightly oversize title just enough. Very long names still
  // have two readable lines within the same reserved block height.
  const scale = (width - 2) / natural;
  if (scale > .5) {
    title.style.setProperty("--fit-scale", String(scale));
    title.classList.add("fit-title");
  } else title.classList.add("compact-title");
}
new ResizeObserver(fitTitle).observe($("#heroTitle"));
// Read the title before the canvas observer writes width and height.
const panoramaObserver = new ResizeObserver(([entry]) => {
  if (model && page==="home") drawHarbor(entry.target, entry.contentRect);
});
panoramaObserver.observe($("#harborScene"));
window.addEventListener("harbor-pixel-ratio", () => {
  panoramaObserver.disconnect();
  panoramaObserver.observe($("#harborScene"));
});
const isVanilla18 = p => p?.loader === "vanilla" && p.version === "1.8";
function versionForPlay(p) {
  if (!isVanilla18(p)) return p.version;
  // Steam can connect after the game was started. For a live process only
  // Rust knows which client is actually running.
  const game = gameFor(p.id);
  const patch = game?.id === p.id ? game.lanPatch : Coop.connected();
  return patch ? "1.8 → 1.8.9 · Steam" : p.version;
}
function refreshSteamVersion() {
  if (page !== "home" || !model) return;
  const p = active();
  if (isVanilla18(p)) renderHomeTags(p);
  if (!pendingSelections && !$("#homeBuild").hidden && model.profiles.some(isVanilla18))
    updatePicker(model.profiles);
}
function updatePicker(profiles) {
  const select = $("#homeBuild");
  const details = profiles.map(p => ` · ${loaders[p.loader]} · ${versionForPlay(p)}`);
  const labels = profiles.map((p,i) => p.name + details[i]);
  if (select.options.length !== profiles.length || profiles.some((p,i) =>
      select.options[i].value !== p.id || select.options[i].textContent !== labels[i])) {
    const rich = "HTMLSelectedContentElement" in window;
    select.replaceChildren(...profiles.map((p,i) => {
      const option = new Option(labels[i],p.id);
      if (rich) {
        // selectedcontent mirrors the option. Only the name scrolls, so
        // the version, checkmark and disclosure arrow keep their positions.
        const clip = document.createElement("span"), text = document.createElement("span");
        const meta = document.createElement("span");
        clip.className = "home-choice";
        text.textContent = p.name;
        clip.append(text);
        meta.className = "home-meta";
        meta.textContent = details[i];
        option.setAttribute("aria-label",labels[i]);
        option.replaceChildren(clip,meta);
      }
      return option;
    }));
    if (rich) {
      const display = document.createElement("button");
      display.type = "button";
      display.dataset.userText = "";
      display.append(document.createElement("selectedcontent"));
      select.prepend(display);
    }
  }
  if (select.value !== homeId()) select.value = homeId();
  select.title = active()?.name || "";
}
// Keep changes in the global settings write order. Collapse intermediate
// choices only while a previous write is outstanding, even for A → B → A.
let savingSeason = false, pendingSeason, lastIconWrite = -Infinity;
async function finishSeason() {
  // Close immediately for ordinary sessions. If the user closes the title
  // bar directly after a burst, let the newest preference reach the DB and
  // give the native writer a bounded chance to finish the matching links.
  // Never race a user-initiated SQLite commit against a shell icon timeout.
  // Keep the deadline for the native icon notifications only.
  await window.Classic?.flushAppearance();
  const deadline = performance.now() + 1000;
  // An import may publish a new icon only after the settings commit.
  if (!savingSeason && !publishingIcon && performance.now() - lastIconWrite > 1500) return;
  while ((savingSeason || publishingIcon) && performance.now() < deadline)
    await new Promise(done => setTimeout(done, 10));
  if (window.__BH_DESK && !savingSeason && !publishingIcon)
    await Promise.race([invoke("desk", {op:{kind:"finishIcons"}}).catch(()=>{}),
      new Promise(done => setTimeout(done, 850))]);
}
$("#themes").onclick = event => chooseSeason(event.target.closest("[data-season-choice]")?.dataset.seasonChoice);
async function chooseSeason(choice) {
  if (!choice || closingWindow) return;
  previewSeason = pendingSeason = choice;
  // Redraw before the next frame, without waiting for the global write
  // queue. Collapse synchronous bursts and still refresh a repeated pick.
  if (!themeQueued) {
    themeQueued = true;
    queueMicrotask(() => {
      themeQueued = false;
      if (previewSeason) theme();
    });
  }
  if (savingSeason) return;
  savingSeason = true;
  try {
    while (pendingSeason) {
      const season = pendingSeason;
      pendingSeason = undefined;
      try { await update({action: "season", season}); }
      catch (error) { if (!pendingSeason) report(error); }
    }
  } finally {
    const selected = previewSeason;
    previewSeason = undefined;
    lastIconWrite = performance.now();
    savingSeason = false;
    // The final write failed or was normalized. Restore the newest
    // committed palette and republish its icon, even in automatic mode.
    if (model.season !== selected) theme();
  }
}

// Only the packed build splits these panels into a second local asset.
// An immediate first click joins that read. Never navigate to a stale build
// or undo a later sidebar choice when the script finishes.
let toolsReady=false, toolsRead, navigation=0;
function connectBuildTools() {
  Mods.connect();
  Maps.connect();
  Worlds.connect();
  Visual.connect();
  toolsReady=true;
}
function loadBuildTools() {
  if (toolsReady) return Promise.resolve();
  if (toolsRead) return toolsRead;
  const node=document.createElement("script");
  node.src="build-tools.js";
  toolsRead=new Promise((resolve,reject)=>{
    node.onload=()=>{
      node.remove();
      try { connectBuildTools(); resolve(); }
      catch(error) { reject(error); }
    };
    node.onerror=()=>{
      node.remove();
      toolsRead=undefined;
      reject(new Error("Не удалось загрузить инструменты сборки."));
    };
    document.head.append(node);
  });
  return toolsRead;
}
function useBuildTools(action) {
  if (toolsReady) return action();
  const ticket=++navigation, id=active()?.id;
  return loadBuildTools().then(()=>{
    if (ticket===navigation && id===active()?.id) action();
  }).catch(report);
}
function show(view) {
  if (!model) return;
  ++navigation;
  if (!toolsReady && buildTools.has(view) && view!=="diagnostics")
    return useBuildTools(()=>show(view));
  if (view==="mods" && active()?.loader==="vanilla") return Visual.openInstalled("resource");
  if (view !== page) DownloadDock.arrive();
  if (view === "settings") ensureBackdrop();
  toolsFromHome = buildTools.has(view) && (page === "home" || toolsFromHome);
  if (!buildTools.has(view) || view==='diagnostics') AddonInventory.reset();
  page = view;
  $("main").scrollTop = 0;
  render();
  // Chromium ignores scrollTop on hidden routes. Reset only after showing the inventory.
  if (page === "builds" || page === "mediaAlbum" || buildTools.has(page)) {
    for (const list of $("#"+page).querySelectorAll(".inventory-scroll")) list.scrollTop = 0;
  }
}
// Multiplayer belongs to the sidebar even before the first instance exists.
const buildTools = new Set(["mods","visual","maps","worlds","diagnostics"]);
const mainTabs = [...document.querySelectorAll("aside [data-view]")];
const screens = [...mainTabs.map(tab=>tab.dataset.view), ...buildTools, "mediaAlbum"];
for (const tab of mainTabs) tab.onclick = () => tab.dataset.view === "coop" ? Coop.openMenu() : show(tab.dataset.view);
function render() {
  const {profiles} = model;
  if (!savingStarter) starterToggle.checked = model.starterEnabled === true;
  $("#startup").hidden = true;
  if (!screens.includes(page) || (buildTools.has(page) && !active())) {
    page = "builds";
    toolsFromHome = false;
  }
  const section = buildTools.has(page) || page === "mediaAlbum" ? "builds" : page;
  // Status events must not re-toggle the active panel or restart its
  // child observers. Only the two panels actually changing need a write.
  for (const screen of screens) {
    const panel=$("#" + screen), hidden=screen!==page;
    if (panel.hidden!==hidden) panel.hidden=hidden;
  }
  for (const tab of mainTabs) {
    const selected = tab.dataset.view === section;
    tab.classList.toggle("sel", selected);
    if (selected) {
      if (tab.getAttribute("aria-current")!=="page") tab.setAttribute("aria-current", "page");
      const heading=buildTools.has(page) ? "Настройки сборки" : tab.getAttribute("aria-label");
      if ($("#crumb").textContent!==heading) $("#crumb").textContent=heading;
    } else tab.removeAttribute("aria-current");
  }
  $("#newBuild").hidden = !profiles.length || !["home", "builds"].includes(page);
  $("#homeBuild").hidden = page !== "home" || profiles.length < 2;
  if (!$("#homeBuild").hidden) {
    updatePicker(profiles);
  }
  // Do not read dimensions until all home controls have been positioned.
  if (page === "home") renderHome();
  if (page === "builds") {
    renderLibrary();
    warmVersionControls();
  }
  renderControls();
  window.Classic?.render();
  window.MediaGallery?.render();
}
function renderHome() {
  const p = active();
  $(".hero").classList.toggle("welcome", !p);
  $("#play").hidden = !p;
  const title = $("#heroTitle"), label = p?.name ?? "Добро пожаловать!";
  if (title.textContent !== label) {
    title.textContent = label;
    title.title = p?.name || "";
    title.classList.remove("fit-title", "compact-title");
    if (p && $("#harborScene").dataset.panorama) fitTitle();
  }
  if (!p) {
    $("#home .tags").removeAttribute("data-lan-patch");
    $("#home .tags").textContent = "Создай свою сборку или выбери готовую в каталоге. BlockHarbor подберёт Java и скачает файлы Minecraft.";
    return;
  }
  renderHomeTags(p);
}
function renderHomeTags(p) {
  const loader = loaders[p.loader];
  const version = versionForPlay(p);
  const tags = $("#home .tags");
  if (!tags.childElementCount || tags.firstElementChild.textContent !== loader || tags.lastElementChild.textContent !== version) {
    const versionTag = document.createElement("span"), loaderTag = document.createElement("span");
    versionTag.className = loaderTag.className = "tag";
    versionTag.textContent = version;
    tags.toggleAttribute("data-lan-patch", version !== p.version);
    if (version !== p.version) versionTag.dir = "ltr";
    loaderTag.textContent = loader;
    tags.replaceChildren(loaderTag, versionTag);
  }
}
// One request per profile, including time spent waiting for selection, a
// queued disk operation or preflight. Both Play buttons share this guard.
const playRequests = new Set();
function syncPlay(button, id, row) {
  const playing = !!gameFor(id);
  const installing = job?.kind === "install" && job.id === id;
  const launching = job?.kind === "launch" && job.id === id;
  const pending = playRequests.has(id);
  const disabled = pending || pendingSelections > 0 || interfaceLocked() || installing ||
    (playing && (Sessions.waiting() || busy()));
  if (button.disabled !== disabled) button.disabled = disabled;
  const label = playing ? (Sessions.waiting() ? "Подготовка…" : "Запустить ещё")
    : installing ? "Подготовка…" : launching ? "Запуск…"
    : pending ? (job && job.id !== id ? "В очереди" : "Подготовка…")
    : !row && interfaceLocked() ? "Подождите…" : "Играть";
  if (button.dataset.label === label) return;
  button.dataset.label = label;
  if (row) {
    button.querySelector(".play-label").textContent = label;
    button.setAttribute("aria-label", label + " · " + row.querySelector("strong").textContent);
  } else {
    button.innerHTML = '<span class="play-caption">' + ic("play") + label + '</span>';
  }
}
function syncBuildActions() {
  DownloadDock.syncRetry();
  const selecting = pendingSelections > 0;
  // Retained library rows are synchronized by render() on entry. Do not
  // traverse a hidden collection during Home or catalog activity.
  const controls = page === "builds" ? document.querySelectorAll("#homeBuild, #library button") : [$("#homeBuild")];
  for (const button of controls) {
    const row = button.closest("[data-profile]");
    const id = row?.dataset.profile;
    if (button.classList.contains("play")) {
      syncPlay(button, id, row);
      continue;
    }
    const deletingTarget=button.classList.contains("trash") && !!id &&
      (id === job?.id || !!gameFor(id) || Coop.owns(id));
    const disabled = (selecting && !(button.id === "homeBuild" && pendingHome)) ||
      interfaceLocked() || deletingTarget;
    if (button.disabled !== disabled) button.disabled = disabled;
  }
  if (page==="builds") BuildsClassic.syncBatch();
  if (Coop.selectionLocked()) $("#homeBuild").disabled = true;
  if ($("#contents").inert !== selecting) $("#contents").inert = selecting;
  if (homeId()) syncPlay($("#play"), homeId());
}
function renderControls() {
  // A download keeps the rest of the library interactive.
  for (const control of document.querySelectorAll("[data-create], [data-season-choice], #deleted button")) {
    control.disabled = control.hasAttribute("data-create") ? !canCreate() : interfaceLocked();
  }
  if ($("#goToDiagnostics").dataset.id !== active()?.id) $("#goToDiagnostics").hidden = true;
  if (toolsReady) Mods.sync();
  Packs.sync();
  if (toolsReady) {
    Maps.sync();
    Worlds.sync();
    Visual.sync();
  }
  Diagnostics.sync();
  Coop.sync();
  Skins.sync();
  const p = active();
  Sessions.sync(p);
  syncBuildActions();
  window.Preferences19?.render();
  if (!p) return;
  const playing = !!gameFor(p.id);
  $("#play").title = playing ? "Открыть ещё одно окно Minecraft с этой сборкой."
    : p.installed ? "Запустить выбранную сборку" : "Скачать файлы Minecraft, Java и запустить игру";
}
$("#homeBuild").onchange = async event => {
  const id = event.target.value;
  if (!model.profiles.some(p => p.id === id)) return;
  // Keep the latest choice visible even while older writes are in flight.
  // The write queue preserves order; a superseded response can't rewind
  // the picker, hero, cover or counters. Launch stays locked until commit.
  const choice = pendingHome = {id};
  const write = update({action:"select", id});
  render();
  try { await write; }
  catch (error) {
    if (pendingHome === choice) report(error);
  } finally {
    if (pendingHome === choice) {
      pendingHome = null;
      if (homeId() !== id) render();
      else syncBuildActions();
    }
  }
};

function buildRow(p, deleted) {
  const row = document.createElement("div");
  row.className = "build-row";
  row.dataset.profile = p.id;
  const pick = document.createElement("div");
  pick.className = "build-pick";
  const cover = document.createElement("span");
  cover.className = "mini-icon";
  BuildCovers.mount(cover,p,deleted);
  pick.innerHTML = '<span class="build-name"><strong></strong><small></small></span>';
  if (deleted) pick.prepend(cover);
  else row.append(cover);
  pick.querySelector("strong").textContent = p.name;
  pick.querySelector("small").textContent = `${loaders[p.loader]} · ${p.version}`;
  row.append(pick);
  const actions = deleted ? row : document.createElement("div");
  if (!deleted) {
    actions.className = "build-actions";
    row.append(actions);
  }
  function button(icon, label, action) {
    const control = document.createElement("button");
    control.disabled = interfaceLocked();
    control.innerHTML = ic(icon);
    control.className = "tool " + icon;
    control.setAttribute("aria-label", label + " · " + p.name);
    control.onclick = action;
    actions.append(control);
    return control;
  }
  async function change(action, data = {}) {
    try {
      await update({action, id: p.id, ...data});
      if (document.activeElement === document.body && action === "favorite") {
        BuildsClassic.focusRow(p.id, ".star");
      }
      if (action === "delete") notify(`«${p.name}» в корзине`);
      if (action === "restore") notify(`Сборка «${p.name}» восстановлена`);
    } catch (error) {
      report(error);
    }
  }
  if (deleted) {
    const restore = button("refresh", "Восстановить", () => change("restore"));
    restore.className = "btn";
    restore.append("Восстановить");
    return row;
  }
  // The row itself is not an implicit selector. Play targets its own ID.
  const rename = () => BuildsClassic.rename(p, row, pick);
  pick.querySelector("strong").ondblclick = rename;
  // F2 also works when focus is on a visible row action.
  row.onkeydown = event => {
    if (event.key === "F2" && !event.target.closest("input")) {
      event.preventDefault();
      rename();
    }
  };
  const star = button("star", p.favorite ? "Убрать из избранного" : "Добавить в избранное", async () => {
    if (star.hasAttribute("aria-busy")) return;
    star.setAttribute("aria-busy", "true");
    star.disabled = true;
    try { await change("favorite", {favorite: !p.favorite}); }
    finally {
      star.removeAttribute("aria-busy");
      star.disabled = interfaceLocked() || pendingSelections > 0;
    }
  });
  star.setAttribute("aria-pressed", p.favorite);
  const album = button("image", "Скриншоты", () => {
    if(row.isConnected && !pendingSelections) MediaGallery.open(p.id);
  });
  album.title = "Скриншоты · " + p.name;
  album.classList.replace("tool","btn");
  button("trash", "В корзину", () => change("delete"));
  {
    button("settings", "Настройки", async () => {
      try {
        if (interfaceLocked() || pendingSelections || !row.isConnected) return;
        if (p.id !== model.active) await update({action: "selectContext", id: p.id});
        if (page !== "builds" || active()?.id !== p.id || interfaceLocked()) return;
        show("mods");
      } catch (error) { report(error); }
    });
  }
  // A touch-only device needs a direct alternative to double-click and F2.
  if (matchMedia("(pointer:coarse)").matches) button("pencil", "Переименовать", rename);
  const share = button("share", "Экспортировать в ZIP", () => Packs.exportZip(p, share));
  share.title = "Экспортировать в ZIP";

  const play = button("play", "Играть", () => requestPlay(p.id, row));
  play.className = "btn main play";
  const caption=document.createElement("span"), label=document.createElement("span");
  caption.className="play-caption";
  label.className="play-label";
  caption.append(play.firstElementChild,label);
  play.append(caption);
  play.dataset.captions=$("#play").dataset.captions || "Играть\nЗапустить ещё\nПодготовка…";
  BuildsClassic.actions(row, p);
  return row;
}

function renderLibrary() { BuildsClassic.list(); }
$("#query").oninput = () => { $("#buildListScroll").scrollTop = 0; BuildsClassic.filter(); };

const editor = $("#editor");
const nameWarning = createFieldWarning("name", "Введи название сборки.");
const game = $("#game"), loader = $("#loader"), loaderVersion = $("#loaderVersion");
let games, catalogTimer, editing, lookup = 0, saving = false;

function formError(error) {
  DownloadDock.warn(error, "editor");
}
function updateGames(preferred, defer=false) {
  if (editor.classList.contains("classic-create")) {
    BuildsClassic.versionOptions(games, preferred, loader.value==="vanilla");
    if (!defer) updateLoaders();
    return;
  }
  const versions = games.filter(v => v.type === $("#versionType").value);
  game.replaceChildren(...versions.map(v => new Option(v.id, v.id)));
  if (typeof preferred === "string" && versions.some(v => v.id === preferred)) game.value = preferred;
  if (!defer) updateLoaders();
}
// The bundled catalog is indexed once. Shared Fabric arrays are not
// copied per game. Newly downloaded Mojang IDs stay unknown until verified.
let editorMatrix, editorRead;
const recentLoaders = new Map(), pendingLoaders = new Map();
function indexEditorCatalog(data) {
  const {versions, bundledCount, loaders:groups} = data;
  if (!Array.isArray(versions) || !Number.isInteger(bundledCount) ||
      bundledCount < 1 || bundledCount > versions.length) throw Error("Список версий Minecraft пуст.");
  const covered = new Set(versions.slice(-bundledCount).map(v=>v.id));
  const byEngine = new Map();
  for (const [engine,entries] of Object.entries(groups)) {
    const byGame = new Map();
    for (const {games,choices} of entries)
      for (const id of games) byGame.set(id,choices);
    if (byGame.size) byEngine.set(engine,byGame);
  }
  editorMatrix = {covered,byEngine,extra:new Map()};
  return versions;
}
// A weekly check and the local read can finish in either order. The pinned
// tail never shrinks. Keep both picks intact when new Minecraft IDs arrive.
function acceptGameVersions(catalog) {
  if (!catalog?.length || catalog.length <= (games?.length || 0)) return;
  games = catalog;
  if (!editor.open || editing || saving || !game.value ||
      !editor.classList.contains("classic-create") || $("#versions").inert) return;
  if (games.some(v=>v.id===game.value)) BuildsClassic.versionOptions(games,game.value);
}
let diskCatalogLoaded = false;
function readEditorCatalog() {
  if (diskCatalogLoaded && games?.length) return Promise.resolve(games);
  if (editorRead) return editorRead;
  // Only request the small Minecraft list if the bundled index is present.
  editorRead = invoke("versions",editorMatrix ? {} : {editor:true}).then(data => {
    const list = Array.isArray(data) ? data : indexEditorCatalog(data);
    acceptGameVersions(list);
    diskCatalogLoaded = !!list?.length;
    return games;
  }).finally(()=>{ editorRead=null; });
  return editorRead;
}
let embeddedVersions;
// Share one parse of the immutable starter catalogue. A later Rust snapshot
// still wins by identity and cancels any detached work from the older one.
function previewVersions() {
  if (!embeddedVersions && typeof bundledEditorPreview==="function")
    embeddedVersions=bundledEditorPreview();
  return embeddedVersions;
}
let versionIdle=0;
function warmVersionControls() {
  if (versionIdle || !window.requestIdleCallback || editor.open || game.options.length) return;
  function work(deadline) {
    versionIdle=0;
    if (editor.open || page!=="builds" || window.LauncherActivity.hidden || game.options.length) return;
    try {
      const catalog=games?.length ? games : previewVersions()?.versions;
      if (catalog && !BuildsClassic.prepareVersions(catalog,deadline))
        versionIdle=requestIdleCallback(work);
    } catch { /* openEditor also supports a missing or invalid bundled catalogue. */ }
  }
  versionIdle=requestIdleCallback(work);
}
function localEditorCatalog() {
  if (!editorMatrix && typeof bundledEditorPreview === "function") {
    try {
      const seed = previewVersions();
      if (seed) acceptGameVersions(indexEditorCatalog(seed));
    } catch { /* Use the Rust fallback if the UI snapshot is missing or corrupt. */ }
  }
  return editorMatrix && games?.length ? games : null;
}
function currentLoaderList(key) {
  const entry = recentLoaders.get(key);
  if (entry && performance.now()-entry.at < 300000) return entry.list;
  recentLoaders.delete(key);
}
function displayChoices(mc,engine) {
  const recent = currentLoaderList(engine+":"+mc);
  if (recent) return recent;
  const byGame = editorMatrix?.byEngine.get(engine);
  if (byGame && (editorMatrix.covered.has(mc) || editorMatrix.extra.get(engine)?.has(mc)))
    return byGame.get(mc) || [];
}
let lastCoverage = -Infinity;
function refreshCoverage() {
  const matrix = editorMatrix;
  if (!matrix || !window.__BH_DESK || performance.now()-lastCoverage < 86400000) return;
  lastCoverage = performance.now();
  // Never wait for new metadata to show the editor. Each reply is scoped to
  // one engine and the Minecraft IDs it actually covered, not the current UI.
  for (const [engine,byGame] of matrix.byEngine) {
    invoke("versions",{engine}).then(delta=>{
      if (!delta || editorMatrix!==matrix || !Array.isArray(delta.covered)) return;
      matrix.extra.set(engine,new Set(delta.covered));
      for (const group of delta.additions) for (const id of group.games) {
        if (!byGame.has(id)) byGame.set(id,group.choices);
        const key=engine+":"+id;
        if (currentLoaderList(key)?.length===0) recentLoaders.delete(key);
      }
      if (!editor.open || editing || saving) return;
      const active = engine===loader.value;
      const changed = active && !loaderVersion.value &&
        (loader.selectedOptions[0]?.disabled !== (displayChoices(game.value,engine)?.length===0) ||
         (loaderVersion.options.length===1 && byGame.has(game.value)));
      if (changed) updateLoaders();
      else labelLoaders(game.value);
    }).catch(()=>{}); // No negative conclusion from timeouts or invalid data.
  }
}
function labelLoaders(mc) {
  const selected = loader.value;
  const unavailable = window.BlockHarborLanguage?.text("Недоступно") || "Недоступно";
  for (const option of loader.options) {
    const id = option.value;
    const blocked = id!=="vanilla" && displayChoices(mc,id)?.length===0;
    const label = loaders[id] + (blocked ? " — " + unavailable : "");
    if (option.text !== label) option.text = label;
    if (option.disabled !== blocked) option.disabled = blocked;
  }
  // Do not silently substitute another engine if the new game is incompatible.
  if (loader.value !== selected) loader.value = selected;
}
window.addEventListener("bhLanguage",()=>{ if (editor.open && !editing) labelLoaders(game.value); });
function rememberLoaderList(key,list) {
  if (recentLoaders.size >= 64 && !recentLoaders.has(key))
    recentLoaders.delete(recentLoaders.keys().next().value);
  recentLoaders.set(key,{at:performance.now(),list});
}
// Keep at most one prepared set of option nodes per engine. Fabric and
// its snapshots share the same choices across many Minecraft releases. Reuse those
// nodes without cloning or looking up each option in a live collection.
const loaderRows = new Map();
function sameChoices(a,b) {
  return a===b || (a?.length===b.length && b.every((v,i)=>v===a[i]));
}
function rowsForEngine(engine,list) {
  const old = loaderRows.get(engine);
  if (old && sameChoices(old.list,list)) return old.rows;
  // Rust ranks the recommended build first. Keep the exact version as
  // the value, including when a fresh weekly list arrives before submit.
  const rows=BuildsClassic.versionBlocks(list.map((v,i)=>new Option(i===0 ? "★ "+v : v,v)));
  loaderRows.set(engine,{list,rows});
  return rows;
}
let preparingRows = false;
function prepareLoaderRows() {
  if (!editorMatrix || preparingRows) return;
  preparingRows=true;
  const entries=[...editorMatrix.byEngine].sort(([a],[b])=>
    Number(b==="forge")-Number(a==="forge"));
  function next() {
    // Never compete with a click or a visible list. Prepare the likely
    // engines in separate idle periods before filling the game picker.
    if (editor.open || window.LauncherActivity.hidden) {
      preparingRows=false;
      return;
    }
    if (!entries.length) {
      preparingRows=false;
      if (games?.length && !game.options.length)
        BuildsClassic.versionOptions(games,"1.20.1",true);
      return;
    }
    const [engine,byGame]=entries.shift();
    if (!loaderRows.has(engine)) {
      const list=byGame.get("1.20.1") || byGame.get("1.21.1");
      if (list?.length) {
        const rows=rowsForEngine(engine,list);
        // Attach the usual first choice in an idle period, before the modal
        // takes focus. No IPC or network is required for this default list.
        if (engine==="forge" && byGame.get("1.20.1")===list &&
            !loaderVersion.length && !saving) {
          loaderVersion.replaceChildren(...rows);
          loaderVersion.selectedIndex=0;
        }
      }
    }
    schedule();
  }
  function schedule() {
    if (window.requestIdleCallback) window.requestIdleCallback(next,{timeout:600});
    else setTimeout(next,32);
  }
  schedule();
}
// Persist the default in the same SQLite database as the profile list.
const starterToggle = $("#starterToggle");
let savingStarter = false;
starterToggle.onchange = async () => {
  if (savingStarter || !model) return;
  savingStarter = starterToggle.disabled = true;
  try { await update({action:"starterPreference",enabled:starterToggle.checked}); }
  catch (e) { report(e); }
  finally {
    savingStarter = starterToggle.disabled = false;
    starterToggle.checked = model.starterEnabled === true;
  }
};
let manualVersion = false;
async function updateLoaders() {
  const ticket = ++lookup;
  const mc = game.value, engine = loader.value, vanilla = engine === "vanilla";
  const key = engine+":"+mc;
  const current = () => ticket===lookup && editor.open && mc===game.value && engine===loader.value;
  formError();
  labelLoaders(mc);
  $("#buildVanillaChoice").hidden = true;
  $("#loaderField").hidden = vanilla;
  manualVersion=false;
  $("#loaderHint").textContent = "";
  loaderVersion.disabled = vanilla || !mc;

  const initial = vanilla || !mc ? undefined : displayChoices(mc,engine);
  // Commit the complete list in one mutation. A new game always resets
  // the suggested version, even when the option nodes are shared.
  if (!initial?.length) {
    loaderVersion.replaceChildren(new Option("—",""));
  }
  $("#save").disabled = !mc || saving;
  if (vanilla || !mc) return;
  function blockSelection() {
    labelLoaders(mc);
    $("#loaderHint").textContent = "Для Minecraft " + mc + " нет версий " + loaders[engine] + ".";
    $("#buildVanillaChoice").hidden = false;
    loaderVersion.disabled = true;
    $("#save").disabled = true;
  }
  function showChoices(list,reset=false) {
    if (!current() || !list?.length) return;
    const selected = reset || !manualVersion ? "" : loaderVersion.value;
    // Never lose a manual pin when a delayed or partial refresh finishes.
    if (selected && !list.includes(selected)) return;
    const rows=rowsForEngine(engine,list);
    // A Fabric version change can leave an identical list in place. Avoid
    // detaching hundreds of options, losing picker focus or triggering
    // tree-wide observers for a selection reset. Rust refreshes may return
    // an equivalent array with a new identity.
    if (loaderVersion.contains(rows[0]) && loaderVersion.length===list.length) {
      if (reset) loaderVersion.selectedIndex=0;
    } else {
      loaderVersion.replaceChildren(...rows);
      if (selected) loaderVersion.value=selected;
      else loaderVersion.selectedIndex=0;
    }
    loaderVersion.disabled = false;
  }
  if (initial?.length===0) return blockSelection();
  if (initial) showChoices(initial,true);
  if (currentLoaderList(key)) return;
  if (initial) {
    // A fast scroll through versions should not start a TLS connection per tick.
    // The local list is already rendered. Check only the final selection.
    await new Promise(resolve=>setTimeout(resolve,150));
    if (!current()) return;
  }
  // Only versions outside our snapshot require a separate disk preview.
  let finished = false, saved;
  const local = initial ? null : invoke("loaders",{game:mc,loader:engine,preview:true})
    .then(list=>{if (!finished && current() && list?.length) showChoices(saved=list);})
    .catch(()=>{});
  let pending = pendingLoaders.get(key);
  if (!pending) {
    pending = invoke("loaders",{game:mc,loader:engine}).finally(()=>pendingLoaders.delete(key));
    pendingLoaders.set(key,pending);
  }
  try {
    const list = await pending;
    if (!current()) return;
    if (!list.length) {
      // A partial response must not erase a verified local release.
      if (initial || saved) return;
      await local;
      if (!current() || saved) return;
      rememberLoaderList(key,[]);
      return blockSelection();
    }
    if (manualVersion && loaderVersion.value && !list.includes(loaderVersion.value)) return;
    rememberLoaderList(key,list);
    showChoices(list);
  } catch {
    await local;
    if (current() && !initial && !saved)
      $("#loaderHint").textContent = "Версия загрузчика будет подобрана при установке.";
  } finally { finished = true; }
}
$("#buildVanillaChoice").onclick = () => {
  loader.value = "vanilla";
  updateLoaders();
  loader.focus();
};
game.onchange = loader.onchange = updateLoaders;
$("#versionType").onchange = updateGames;

async function loadCatalog(preset) {
  const ticket = ++lookup;
  const fields = $("#versions");
  $("#retryCatalog").hidden = true;
  formError();
  try {
    // One lookup suffices for a preset. Avoid toggling inert twice on the
    // complete native option tree when a local selection is synchronous.
    const local = localEditorCatalog();
    let match = preset && local?.find(v=>v.id===preset.minecraft);
    const known = local && (!preset || !!match);
    let catalog = local;
    if (!known) {
      fields.inert = true;
      catalog = await readEditorCatalog();
      if (ticket !== lookup || !editor.open) return;
      match = preset && catalog?.find(v=>v.id===preset.minecraft);
    }
    if (!catalog?.length) throw new Error("Список версий Minecraft пуст.");
    games = catalog;
    setTimeout(refreshCoverage,500);
    if (match) $("#versionType").value = match.type;
    updateGames(match?.id || (!preset ? "1.20.1" : undefined), !!match);
    if (fields.inert) fields.inert = false;
    if (known && !diskCatalogLoaded) readEditorCatalog().catch(()=>{});
    if (preset) {
      if (!match || !Object.hasOwn(loaders, preset.loader)) {
        formError("Выбери другую версию. В каталоге нет " + preset.minecraft + " " + preset.loader + ".");
        return;
      }
      if (game.value !== match.id) game.value = match.id;
      if (loader.value !== preset.loader) loader.value = preset.loader;
      const name = $("#name");
      // A late catalogue response must not overwrite an already typed name.
      if (!name.value) {
        nameWarning.clear();
        name.value = [loaders[preset.loader], match.id].join(" ");
        name.setSelectionRange(0, name.value.length);
      }
      if (preset.loaderVersion) {
        const ready = updateLoaders();
        $("#save").disabled = true;
        const generation = lookup;
        if (![...loaderVersion.options].some(o=>o.value===preset.loaderVersion)) await ready;
        if (generation !== lookup || !loaderVersion.options.length || loaderVersion.disabled) return;
        manualVersion = true;
        loaderVersion.value = preset.loaderVersion;
        if (loaderVersion.value) $("#save").disabled = saving;
        else {
          formError("Нет версии загрузчика " + preset.loaderVersion + ". Выбери другую версию.");
          $("#save").disabled = true;
        }
      } else updateLoaders();
    }
  } catch (error) {
    if (ticket !== lookup || !editor.open) return;
    fields.inert = true;
    $("#save").disabled = true;
    formError(error);
    $("#retryCatalog").hidden = false;
  }
}
loaderVersion.onchange = () => {
  manualVersion=!!loaderVersion.value;
  if (!loaderVersion.disabled) {
    formError();
    $("#save").disabled = saving;
  }
};
function openEditor(profile, preset) {
  if (editor.open || saving || (profile ? interfaceLocked() : !canCreate())) return;
  ++lookup;
  nameWarning.clear();
  editing = profile;
  // Each visible field gets its value explicitly. A form reset also walks
  // every detached-picker option, even when reopening an unchanged catalog.
  $("#versionType").selectedIndex = 0;
  const name = $("#name");
  name.value = profile?.name ?? "";
  $("#editorTitle").textContent = profile ? "Переименовать сборку" : "Новая сборка";
  if (profile) $("#save").textContent = "Сохранить";
  $("#save").disabled = !profile;
  $("#versions").hidden = !!profile;
  $("#buildVanillaChoice").hidden = true;
  $("#loaderHint").textContent = "";
  $("#retryCatalog").hidden = true;
  formError();
  BuildsClassic.editor(profile, preset);
  // On a cold launch let the browser establish modal focus before it has
  // to walk hundreds of new options. The local catalog still commits in
  // this same event, before paint. An asynchronous fallback stays inert.
  $("#loaderField").hidden = loader.value==="vanilla";
  editor.showModal();
  if (!profile && editor.open) {
    $("#retryCatalog").onclick = () => loadCatalog(preset);
    loadCatalog(preset);
  }
  if (profile) name.setSelectionRange(0, name.value.length);
}
// If the user heads straight to Create, the regular background preview
// may not have started. Use available idle time only, never delay input,
// acquire a disk lock or start network traffic on hover.
let previewIdle;
function anticipateEditor() {
  if (previewIdle || editorMatrix || editorRead || editor.open || !window.requestIdleCallback) return;
  let retries=3;
  function prime(deadline) {
    previewIdle=null;
    if (editorMatrix || editorRead || editor.open || document.hidden) return;
    if (deadline.timeRemaining()<8 && retries-- > 0) {
      previewIdle=requestIdleCallback(prime);
      return;
    }
    if (localEditorCatalog()) prepareLoaderRows();
  }
  previewIdle=requestIdleCallback(prime);
}
for (const button of document.querySelectorAll("[data-create]")) {
  button.addEventListener("pointerenter",anticipateEditor);
  button.addEventListener("focus",anticipateEditor);
  button.onclick = () => openEditor();
}
for (const button of document.querySelectorAll("[data-dismiss]")) button.onclick = () => editor.close();
editor.oncancel = event => { if (saving) event.preventDefault(); };
editor.onclose = () => {
  if (!editor.open) {
    ++lookup;
    nameWarning.clear();
  }
};
$("#name").oninput = () => {
  if ($("#name").value.trim()) nameWarning.clear();
  if ($("#retryCatalog").hidden) formError();
};
$("#editor form").onsubmit = async event => {
  event.preventDefault();
  if (saving || $("#save").disabled || (!editing && loader.selectedOptions[0]?.disabled)) return;
  const name = $("#name").value.trim();
  if (Array.from(name).length > 24) return formError("Название сборки не должно превышать 24 символа.");
  if (!name) {
    if (editing) formError("Введи название сборки.");
    else nameWarning.show();
    $("#name").focus();
    return;
  }
  const op = editing ? {action: "rename", id: editing.id, expected: editing.name, name} : {
    action: "create", name, version: game.value, loader: loader.value,
    loaderVersion: loader.value === "vanilla" ? null : loaderVersion.value || null,
    optimize: loader.value !== "vanilla" && $("#starterToggle").checked
  };
  saving = true;
  $("#editor form").inert = true;
  try {
    const knownBuilds = !editing && new Set(model.profiles.map(p=>p.id));
    const result=await update(op);
    editor.close();
    if (!editing) {
      const created=result.profiles.filter(p=>!knownBuilds.has(p.id) &&
        p.version===op.version && p.loader===op.loader);
      const fresh=result.createdId ? created.find(p=>p.id===result.createdId)
        : created.length===1 ? created[0] : null;
      notify('Сборка «'+(fresh?.name || name)+'» создана');
      if (fresh && op.optimize && ["fabric","forge","neoforge"].includes(fresh.loader)) {
        const id=fresh.id;
        void submitWork(id, "starter", () => foreground("mods", id, "Подбираем оптимизацию", async()=>{
          const result=await invoke("mods",{id, op:{action:"optimize"}});
          if (result?.changed) await update();
          return result;
        }),true);
      }
      $("#query").value = "";
      BuildsClassic.clearFilter();
      show("builds");
    }
  } catch (error) { formError(error); }
  finally {
    saving = false;
    $("#editor form").inert = false;
  }
};

function editPlayer() {
  show("skins");
  ProfileClassic.promptName();
}
// A progress event still updates the session model and all transition
// handlers. Suppress only identical presentations of a running JVM.
let paintedGame;
function renderProgress(status) {
  const task=$("#task");
  const wasHidden=task.hidden;
  if (wasHidden) task.hidden=false;
  const launch = job.kind === "launch";
  const playing = !!status.playing;
  let changedGames=false;
  if (launch && status.kind==="launch") {
    const key=JSON.stringify([status.id,status.otherGames?.map(g=>[g.id,g.pid])]);
    changedGames=key!==job.gamesKey;
    job.gamesKey=key;
    job.id=status.id || job.id;
    job.session=status.session || null;
    job.otherGames=status.otherGames || [];
    if (status.failedLaunch && status.error && job.failedLaunch!==status.failedLaunch)
      launchError({...status,id:status.failedLaunch});
    job.failedLaunch=status.failedLaunch;
    if (playing) job.finishing=false;
  }
  const preparingWindow = launch && playing && !!status.running && status.id === job.id && status.kind === "launch";
  const lanPatch = !!(launch && playing && (status.lanPatch ?? job.lanPatch));
  const pid = launch && playing ? status.pid ?? job.pid : undefined;
  if (changedGames || job.playing !== playing || job.pid !== pid || job.preparingWindow !== preparingWindow || job.lanPatch !== lanPatch) {
    job.pid = pid;
    job.playing = playing;
    job.lanPatch = lanPatch;
    job.preparingWindow = preparingWindow;
    renderControls();
    if (launch) refreshSteamVersion();
    if (launch && playing && !preparingWindow) schedulePending();
  }
  if (preparingWindow) Sessions.preparation();
  const warning = playing && status.success === false;
  const stage = preparingWindow ? "Подготовка окна…" : playing ? (warning ? "Внимание" : "Игра запущена") : job.cancelling ? "Отмена…"
    : status.stage || (launch ? "Подготовка к запуску" : "Подготовка");
  const taskName = model.profiles.find(p=>p.id===job.id)?.name || "";
  const hint = warning ? status.stage : playingMessage();
  const metric = status.pid == null ? "" : "PID " + status.pid;
  if (launch && playing && !preparingWindow && !warning) {
    const previous=paintedGame;
    const language=window.BlockHarborLanguage?.code;
    if (!wasHidden && !changedGames && previous?.job===job && previous.language===language &&
        previous.id===job.id && previous.taskName===taskName && previous.hint===hint &&
        previous.metric===metric && previous.cancelling===job.cancelling &&
        task.classList.contains("playing") && task.hasAttribute("data-dock") &&
        $("#playingHint").textContent===hint) return;
    paintedGame={job,language,id:job.id,taskName,hint,metric,cancelling:job.cancelling};
  } else paintedGame=undefined;
  if ($("#stage").textContent !== stage) $("#stage").textContent = stage;
  $("#taskName").textContent = taskName;
  $("#task").classList.toggle("playing", playing);
  $("#playingHint").hidden = !playing;
  $("#playingHint").textContent = hint;
  $("#task").classList.toggle("warning", warning);
  const bar = $("#progress");
  bar.hidden = playing;
  if (playing) {
    $("#metric").textContent = metric;
  } else if (status.total > 0) {
    bar.max = status.total;
    bar.value = status.done;
    $("#metric").textContent = status.done + " / " + status.total;
  } else {
    bar.removeAttribute("value");
    $("#metric").textContent = "";
  }
  $("#cancel").hidden = playing;
  $("#cancel").disabled = !!(playing || job.starting || job.cancelling);
  DownloadDock.render({kind:job.kind,playing,preparingWindow,warning,stage,cancelling:job.cancelling});
}
// Disk actions are serialized so cancellation and one-shot verification
// tokens always belong to exactly one writer. Navigation is independent.
const pendingWork = [];
let dispatching = false, dispatchTimer;
function waitingForExit(task) {
  return !!task.afterExit && !!gameFor(task.id);
}
function playingMessage() {
  const total = pendingWork.filter(waitingForExit).length;
  return total ? "После выхода из игры · " + total : (model.profiles.find(p => p.id === gameSession()?.id)?.name || "Minecraft");
}
function queueLabel() {
  if (job?.playing && !$("#task").classList.contains("warning")) $("#playingHint").textContent = playingMessage();
  const count = $("#workCount");
  count.hidden = !pendingWork.length;
  count.textContent = pendingWork.length ? (window.BlockHarborLanguage?.text("В очереди") || "В очереди") + " · " + pendingWork.length : "";
}
function schedulePending() {
  if (!pendingWork.length || dispatching || dispatchTimer || busy()) return;
  dispatchTimer=setTimeout(() => {
    dispatchTimer=undefined;
    drainWork();
  }, 0);
}
function submitWork(id,key,run,afterExit=false) {
  if (interfaceLocked()) return Promise.resolve(null);
  if (pendingWork.some(task=>task.id===id && task.key===key)) return Promise.resolve(null);
  return new Promise(resolve=>{
    const task = {id,key,run,resolve,afterExit};
    pendingWork.push(task);
    if (waitingForExit(task)) notify((model.profiles.find(p=>p.id===id)?.name || "Minecraft") +
      " · " + (afterExit === "launch" ? "Запуск после выхода из игры" : "Изменения в очереди до выхода из игры"));
    queueLabel();
    drainWork();
  });
}
async function drainWork() {
  if (dispatching || busy() || !pendingWork.length || document.querySelector("dialog[open]")) return;
  // An in-use JAR must never stall installs into another build. Defer
  // launches until all earlier file changes have been applied.
  const index=pendingWork.findIndex(task=>!waitingForExit(task));
  if(index<0) return;
  const [task]=pendingWork.splice(index,1);
  dispatching=true;
  queueLabel();
  try {
    if (task.id && !model.profiles.some(p=>p.id===task.id)) throw Error("Сборка удалена. Действие отменено.");
    task.resolve(await task.run());
  } catch (error) {
    report(error);
    task.resolve(null);
  } finally {
    dispatching=false;
    finishTransferBatch();
    schedulePending();
  }
}
document.addEventListener("close",schedulePending,true);
function waitForDialogs() {
  const dialog=document.querySelector("dialog[open]");
  return dialog ? new Promise(done=>dialog.addEventListener("close",done,{once:true})).then(waitForDialogs) : Promise.resolve();
}
function finishTransferBatch() {
  if (!dispatching && !backgroundJob() && !pendingWork.some(task=>!waitingForExit(task)))
    DownloadDock.finishBatch();
}
function releaseTask() {
  paintedGame=undefined;
  job = null;
  $("#task").hidden = true;
  DownloadDock.reset();
  finishTransferBatch();
  renderControls();
  schedulePending();
}
// A synchronous Rust operation returns its own result. Poll for progress and
// cancellation only, never infer success from a different operation's state.
async function foreground(kind, id, stage, run, cancelled) {
  AddonInventory.reset();
  // A writer can run while Minecraft is still open. Recreate
  // the poll owner afterwards so a late launch poll cannot update twice.
  const resume = job?.playing ? {...job} : null;
  const task = job = {id, kind, starting: true, session:resume};
  renderProgress({stage});
  let timer;
  async function progress() {
    try {
      const status = await invoke("progress");
      if (job === task && status.kind === kind && status.running) {
        task.starting = false;
        renderProgress(status);
      }
    } catch { /* The owning request reports any error. */ }
    if (job === task) timer = setTimeout(progress, 250);
  }
  timer = setTimeout(progress, 100);
  try {
    const result = await run();
    if (task.cancelling && result?.token) {
      await cancelled(result.token);
      notify("Операция отменена");
      return null;
    }
    return result;
  } catch (error) {
    if (task.cancelling && /отмен/i.test(String(error))) notify("Операция отменена");
    else report(error);
    return null;
  } finally {
    clearTimeout(timer);
    AddonInventory.reset();
    if (job === task) {
      if (resume) {
        job = resume;
        renderControls();
        renderProgress({playing: true});
        poll();
        schedulePending();
      } else releaseTask();
    }
  }
}
// Launch and install diagnostics belong to their build. The native history
// persists across reloads, including while the player is in Multiplayer.
function launchError(status) {
  if (status.buildIssue === false && status.error && status.exitCode == null) {
    report(status.error);
    return;
  }
  if (page === "home" || page === "coop" || page === "diagnostics" ||
      !status.id || status.id !== active()?.id) return;
  const message = String(status.error || "Не удалось запустить Minecraft.");
  $("#message").textContent = message;
  DownloadDock.arrive(message);
  $("#goToDiagnostics").dataset.id = status.id;
  $("#goToDiagnostics").hidden = false;
}
// A hidden WebView can suspend timers. On return reconcile the live job
// now, with a short, bounded retry window if the JVM watcher won the
// race with cleanup. Keep one read and one timer per job, including when
// visibility and focus arrive in the same frame.
const progressReads = new WeakMap();
// Steam can start a verified guest launch while the webview is asleep.
// Adopt the native job, never ask for a second launch from JavaScript.
async function adoptGuestGame() {
  if (job?.playing) return poll(true);
  if (job || !model) return;
  const status = await invoke("progress").catch(() => null);
  if (job || status?.kind !== "launch" || !status.id) return;
  if (!status.running && !status.playing) {
    if (status.error) launchError(status);
    return;
  }
  job = {id:status.id, kind:status.kind};
  renderProgress(status);
  poll();
}
window.addEventListener("bh-guest-launched", adoptGuestGame);
function resumedGame() {
  if (!window.LauncherActivity.hidden && job?.kind === "launch" && !job.starting) poll(true);
}
// The native game handle still wakes the launcher on exit. A download,
// install or launch in progress must be allowed to finish and drain its queue.
function parkedGame(current) {
  return window.LauncherActivity.hidden && current?.kind==="launch" && current.playing &&
    !current.preparingWindow && !current.finishing && !pendingWork.length;
}
window.addEventListener("bh-activity", ({detail:hidden}) => {
  if (!hidden) return resumedGame();
  if (!parkedGame(job)) return;
  const read=progressReads.get(job);
  if (read) { clearTimeout(read.timer); read.retries=0; }
});
document.addEventListener("visibilitychange", resumedGame);
window.addEventListener("focus", resumedGame);
async function poll(resumed = false) {
  const current = job;
  if (!current) return;
  let read = progressReads.get(current);
  if (!read) {
    read = {pending:false, timer:null, retries:0};
    progressReads.set(current,read);
  }
  if (resumed) {
    if (read.retries) return;
    read.retries = 4;
  }
  if (read.pending) return;
  clearTimeout(read.timer);
  read.pending = true;
  try {
    let status = await invoke("progress");
    if (current !== job) return;
    if (current.kind === "launch" && status.kind === "coop" && status.session) status=status.session;
    if (current.kind !== "launch" && status.kind === "launch" && current.session && status.id === current.session.id) {
      job = current.session;
      renderControls();
      return poll(true);
    }
    if (current.playing && !status.playing && status.kind==="launch") {
      current.finishing=true;
    }
    if (!status.running && !status.playing) {
      current.playing = false;
      try {
        await update();
        // A pending Play owns the transition, ahead of any automatic scans
        // that would otherwise acquire the job when the task is released.
        if (current.launchAfter && current.source()?.id === current.launchAfter && !current.cancelling &&
            !status.cancelled && !status.error && status.success && !needsProfile() &&
            (current.kind === "install" && current.source().installed) &&
            page !== "home" && !backgroundJob()) show("home");
      }
      finally {
        if (current === job) {
          if (page === "diagnostics" && ["install", "launch"].includes(current.kind) &&
              !status.cancelled && (status.error || !status.success || status.exitCode)) Diagnostics.openHistory();
          releaseTask();
          if (current.kind === "launch" && page === "worlds") Worlds.reloadTargets(current.id);
        }
      }
      if (current.kind === "launch") {
        if (status.cancelled) notify("Запуск отменён");
        else if (status.error || !status.success || (status.exitCode != null && status.exitCode !== 0)) launchError(status);
        else if (status.warning) report(status.warning);
      } else if (current.kind === "visual") {
        if (status.error) report(status.error);
        else notify("Проверь список на вкладке «Графика».");
      } else if (current.kind === "worlds") {
        if (status.error) report(status.error);
        else notify("Операция завершена. Проверь список миров.");
      } else if (current.kind === "mods") {
        if (status.error) report(status.error);
        else notify("Операция с модами завершена. Проверь список модов.");
      } else if (current.kind === "packs") {
        notify("Операция со сборкой завершена. Проверь список сборок.");
      } else if (status.cancelled) notify("Установка отменена");
      else if (status.success && !status.error) {
        if (current.kind === "install" && current.launchAfter && !current.cancelling &&
            status.kind === "install" && status.id === current.id && current.launchAfter === current.id &&
            current.source()?.id === current.id && current.source().installed && !needsProfile()) {
          // Reuse manual Play's destination and confirmation after installation.
          if (pendingWork.length || document.querySelector("dialog[open]")) {
            submitWork(current.id,"play",()=>playSelected(current.id, current.source));
          } else playSelected(current.id, current.source);
        } else notify("Файлы сборки готовы");
      }
      else if (status.buildIssue) launchError(status);
      else {
        report(status.error || "Не удалось установить файлы сборки.");
        if (current.kind === "install" && active()?.id === current.id) DownloadDock.failed(active());
      }
      return;
    }
    renderProgress(status);
  } catch (error) {
    report(error);
  } finally {
    read.pending = false;
  }
  if (current === job && !parkedGame(current)) {
    const delay = read.retries ? [110, 50, 25, 16][--read.retries] : current.playing ? 1200 : 350;
    read.timer = setTimeout(() => { if (job === current) poll(); }, delay);
  }
}

// Capture the originating selector before preflight. A page transition
// should not cancel a lobby launch, but changing the target still should.
async function start(kind, source = profileSource(), launchAfter, join) {
  if (pendingSelections || busy() || !source()) return;
  const id = source()?.id;
  if (gameSession() && kind === "install") {
    if (!gameFor(id)) {
      const ok=await foreground("install",id,"Подготовка сборки", async()=>{
        await invoke("install",{id,beside:true});
        return true;
      });
      await update();
      if (ok && launchAfter===id && source()?.id===id && source().installed && !needsProfile()) {
        return start("launch",source,undefined,join);
      }
      if(ok) notify("Файлы сборки готовы");
    }
    return;
  }
  const payload = {id};
  // All launch routes retain the same taskbar window and Steam connection.
  // The native watcher parks the window only once a game window is ready.
  if (kind === "launch" && source().loader !== "vanilla") {
    const decision = await Diagnostics.check(source(), source);
    if (!decision || busy() || pendingSelections || source()?.id !== id || !source().installed || needsProfile()) return;
    if (decision.approval) payload.approval = decision.approval;
  }
  if (kind === "launch" && join) payload.join = join;
  const resume=gameSession();
  job = {id, kind, starting: true, launchAfter, source, session:resume};
  renderProgress({});
  try {
    await invoke(kind, payload);
    job.starting = false;
    poll();
  } catch (error) {
    if (resume) {
      job=resume;
      renderProgress({playing:true});
      renderControls();
      poll(true);
    } else releaseTask();
    if (kind === "launch") launchError({id, buildIssue:false, error: error?.message || error});
    else if (kind === "install" && source()?.id === id) {
      report(error);
      DownloadDock.failed(source());
    } else report(error);
  }
}

function playSelected(id, source = active) {
  AddonInventory.reset();
  const p = source();
  if (!p || p.id !== id || pendingSelections || busy()) return;
  if (needsProfile()) editPlayer();
  else if (!p.installed) return start("install", source, p.id);
  else return start("launch", source);
}
async function requestPlay(id, row, source = row ? workingProfile : profileSource()) {
  if (!id || pendingSelections || interfaceLocked() || playRequests.has(id)) return;
  if (row && (!row.isConnected || page !== "builds" || Coop.selectionLocked())) return;
  playRequests.add(id);
  try {
    if (row && source()?.id !== id) await update({action:"selectContext", id});
    else {
      syncBuildActions();
      await sequence;
    }
    if (pendingSelections || interfaceLocked() || source()?.id !== id ||
        (row && (page !== "builds" || Coop.selectionLocked()))) return;
    if (needsProfile()) return editPlayer();
    if (gameFor(id)) {
      if (!busy()) await Sessions.more(id);
      return;
    }
    // If selection changes during a queued write, playSelected cancels
    // instead of launching whichever profile is active at dispatch time.
    await submitWork(id, "play", () => playSelected(id, source), source().installed ? "launch" : false);
  } catch (error) { report(error); }
  finally {
    playRequests.delete(id);
    syncBuildActions();
  }
}
$("#play").onclick = () => requestPlay(active()?.id);
$("#cancel").onclick = async () => {
  const current = job;
  if (!current || current.playing || current.cancelling || current.starting) return;
  current.cancelling = true;
  $("#cancel").disabled = true;
  $("#stage").textContent = "Отмена…";
  try { await invoke("cancel"); }
  catch (error) {
    if (current !== job) return;
    current.cancelling = false;
    $("#cancel").disabled = false;
    report(error);
  }
};

function refreshGameCatalog() {
  invoke("versions",{refresh:true}).then(catalog=>{
    acceptGameVersions(catalog);
  }).catch(()=>{});
}
// WebView creation and the splash do not imply input readiness. The native
// host reports a visible HWND. A later frame and queued task must still see
// the rendered home, an enabled, hit-testable command and the selected locale.
function sampleOpening(data,controls) {
  if (!window.__BH_DESK || data==null) return;
  function sample() {
    const end=performance.now()+10000;
    function check() {
      const frame=Math.round(performance.now());
      setTimeout(()=>{
        if (page!=="home" || !model || performance.now()>end) return;
        const command=active() && !job ? $("#play") : $("aside [data-view=builds]");
        const rect=command?.getBoundingClientRect();
        if (document.hidden || !rect?.width || !rect.height || command.disabled ||
            !command.contains(document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2)) ||
            !$("#startup").hidden || (active() && !$("#heroTitle").textContent.trim())) {
          requestAnimationFrame(check);
          return;
        }
        const turn=Math.round(performance.now());
        invoke("desk",{op:{kind:"interactive",data,controls,frame,turn}}).catch(()=>{});
      },0);
    }
    requestAnimationFrame(check);
  }
  if (window.__BH_DISPLAYED) sample();
  else window.addEventListener("bh-displayed",sample,{once:true});
}
async function init() {
  $("#retry").hidden = true;
  let loaded = false, dataReady, controlsReady;
  try {
    // Progress and the initial snapshot are read-only, independent IPCs.
    const early=window.__BH_OPENING;
    const snapshotRead=early?.state;
    const progressRead=early?.progress;
    if (early) {
      delete early.state;
      delete early.progress;
    }
    // Never resurrect an old job or trust status after a slow WebView load.
    // The native manager still serializes all writes and launches.
    // Recheck the age *after* both reads. A fast idle reply may have
    // expired while waiting for a slow library on a loaded machine.
    const [progress, snapshot] = await Promise.all([
      progressRead || invoke("progress"),
      snapshotRead ? snapshotRead.then(reply=>reply?.value ?? invoke("state")) : invoke("state")
    ]);
    let status = progressRead ? progress?.value : progress;
    if (progressRead && (!status || status.running || status.playing || status.session ||
        !(performance.now()-early.requestedAt < 100))) status = await invoke("progress");
    job = status.running || status.playing ? {id: status.id, kind: status.kind,session:status.session} : null;
    dataReady=Math.round(performance.now());
    // Start building real controls while the image decoder is working.
    // Only drawing the panorama/shore depends on its result.
    const art = HarborArt.opening(HarborSeasons.current(snapshot.season));
    model = snapshot;
    theme();
    render();
    if (job) {
      renderProgress(status);
      poll();
    }
    controlsReady=Math.round(performance.now());
    if (art) await art;
    loaded = true;
  } catch (error) {
    $("#startup p").textContent = error?.message || error;
    $("#retry").hidden = false;
  } finally {
    // Avoid flashing fallback captions while the selected local language
    // loads. A failed WebView asset or IPC must not strand the splash.
    if (window.__BH_DESK) {
      if (window.BlockHarborLanguage?.ready) {
        let timeout;
        try {
          await Promise.race([BlockHarborLanguage.ready, new Promise(done=>{timeout=setTimeout(done,350);})]);
        } catch { /* The original source text remains available. */ }
        finally { clearTimeout(timeout); }
      }
    }
    // A hidden WebView need not receive a ResizeObserver or animation
    // callback. Commit the actual home canvas before asking Windows to
    // reveal it. Use the final box after font, language and build selection.
    // Never wait on a browser frame while the native window is invisible.
    try {
      if (loaded && page==="home") {
        const scene=$("#harborScene");
        if (!scene.dataset.panorama) drawHarbor(scene);
      }
    } catch(error) {
      // The original observer can retry if the graphics context was lost.
      console.warn("Home canvas could not be initialized", error);
    } finally {
      if (window.__BH_DESK) invoke("desk", {op:{kind:"ready"}}).catch(report);
    }
  }
  if (!loaded) return;
  Promise.resolve(window.BlockHarborLanguage?.ready).then(()=>sampleOpening(dataReady,controlsReady)).catch(()=>{});
  // Only a functioning window with loaded Rust data can confirm a trial.
  const ready = window.__BH_ACK ? invoke("maintenance", {op:{action:"ready"}}).catch(report) : Promise.resolve();
  // The panorama and native reveal have priority. The optional hub
  // request runs on the Rust worker, so fast counters needn't wait
  // for a second frame. Raw development scripts can arrive out of order.
  // A native reveal need not coincide with the next rendering opportunity.
  // Leave that frame to Home. The timeout covers hidden WebViews without RAF.
  let started=false;
  function afterHome() {
    if (started) return;
    started=true;
    clearTimeout(fallback);
    window.Classic?.homeVisible();
    window.dispatchEvent(new Event("bh-home-painted"));
    warmBackground(ready);
  }
  const fallback=setTimeout(afterHome,160);
  requestAnimationFrame(()=>setTimeout(afterHome,0));
}
function warmBackground(ready) {
  windowMode();
  ensureBackdrop();
  if (!toolsReady) {
    // Leave the renderer a complete turn for its first paint. An early
    // user action still starts the same read immediately via useBuildTools.
    const preload=()=>{ if (!toolsReady && !toolsRead) loadBuildTools().catch(()=>{}); };
    if (window.requestIdleCallback) requestIdleCallback(preload,{timeout:90});
    else setTimeout(preload,16);
  }
  if (window.__BH_DESK) ready.then(() => ReleaseNews.refresh());
  if (window.__BH_DESK) {
    const prepare=()=>Authors.activate(active());
    if (window.requestIdleCallback) requestIdleCallback(prepare,{timeout:800});
    else setTimeout(prepare,120);
  }
  if (!catalogTimer) {
    // No HTTP requests on the path from process start to an interactive window.
    setTimeout(() => {
      if (window.__BH_DESK) {
        localEditorCatalog();
        prepareLoaderRows();
        readEditorCatalog().catch(()=>{});
        setTimeout(refreshCoverage, 200);
      }
      refreshGameCatalog();
    }, 40);
    catalogTimer=setInterval(refreshGameCatalog,24*60*60*1000);
  }
}
$("#retry").onclick = init;
Packs.connect();
Diagnostics.connect();
if (!document.documentElement.hasAttribute("data-split-tools")) connectBuildTools();
init();
