"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhAppText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhAppHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}

const $ = (s) => document.querySelector(s);
const tokens = location.hash.slice(1);
if (tokens) {
  sessionStorage.setItem("blockharbor-key", tokens);
  history.replaceState(null, "", location.pathname);
}
const key = sessionStorage.getItem("blockharbor-key") || "";
const paths = {
  home: "M3 10 12 3l9 7v10H15v-6H9v6H3z",
  pencil: "M4 16 16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1z M14.5 5.5l4 4",
  layers: "m3 8 9-5 9 5-9 5z M3 12l9 5 9-5 M3 16l9 5 9-5",
  users:
    "M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2 M14 4a4 4 0 0 1 0 8 M19 15a4 4 0 0 1 3 4v2 M13 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  user: "M20 21v-2a5 5 0 0 0-5-5H9a5 5 0 0 0-5 5v2 M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  settings:
    "M4 7h8m4 0h4M4 17h3m4 0h9 M16 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
  cube: "m3 7 9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10",
  play: "m7 3 14 9-14 9z",
  plus: "M12 4v16M4 12h16",
  arrow: "M4 12h15m-6-6 6 6-6 6",
  gear: "m9.5 3-.6 2.2-1.4.8-2.2-.6-2.4 4.2 1.6 1.6v1.6l-1.6 1.6 2.4 4.2 2.2-.6 1.4.8.6 2.2h5l.6-2.2 1.4-.8 2.2.6 2.4-4.2-1.6-1.6v-1.6l1.6-1.6-2.4-4.2-2.2.6-1.4-.8-.6-2.2z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  star: "M12 3 14.8 8.7 21.1 9.6 16.5 14.1 17.6 20.4 12 17.4 6.4 20.4 7.5 14.1 2.9 9.6 9.2 8.7Z",
  download: "M12 3v12m-5-5 5 5 5-5 M4 16v4h16v-4",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6",
  upload: "M12 15V3m-5 5 5-5 5 5 M4 15v5h16v-5",
  trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
  close: "m5 5 14 14M19 5 5 19",
  folder: "M3 6h7l2 3h9v11H3z",
  bell: "M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9 M10 21h4 M12 2V1",
  link: "M8 12l7-7m-5-2h8v8 M9 5H4v15h15v-5",
  plug: "M8 3v5m8-5v5 M5 8h14v2a7 7 0 0 1-14 0z M12 17v5",
  sun: "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M12 1v3m0 16v3M1 12h3m16 0h3 M4 4l2 2m12 12 2 2M20 4l-2 2M6 18l-2 2",
  texture: "M3 3h18v18H3z M3 9h18M3 15h18M9 3v6m6 0v6m-6 0v6",
  share: "M8 11l8-5M8 13l8 5 M8 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  copy: "M8 8h12v13H8z M16 8V3H3v13h5",
  down: "m6 9 6 6 6-6",
  check: "m3 12 6 6L21 6",
  refresh: "M20 8a8 8 0 1 0 1 7 M20 3v5h-5",
  back: "M20 12H4m6-6-6 6 6 6",
  image: "M3 4h18v16H3z M3 17l6-6 4 4 3-4 5 5",
  monitor: "M3 3h18v13H3z M12 16v4m-5 1h10",
  game: "M6 7h12l3 10q0 4-4 2l-3-3h-4l-3 3q-4 2-4-2z M7 10v4m-2-2h4m7 1h.1m2-3h.1",
};
const ic = (n) =>
  '<i aria-hidden="true"' + (["back", "arrow"].includes(n) ? ' class="directional-icon"' : '') + '><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" shape-rendering="geometricPrecision"><path d="' +
  (paths[n] || paths.cube) +
  '"' + (n === "check" ? ' stroke-width="2.5"' : "") + '/></svg></i>';
document
  .querySelectorAll("[data-icon]")
  .forEach((el) => (el.outerHTML = ic(el.dataset.icon)));
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const btn = (id, label, icon, cls = "") =>
  '<button type="button" class="btn ' +
  cls +
  '" data-act="' +
  id +
  '">' +
  (icon ? ic(icon) : "") +
  label +
  "</button>";
const names = {
  get home() { return (bhAppText("Главная")); },
  get builds() { return (bhAppText("Сборки")); },
  get addons() { return (bhAppText("Настройки сборки")); },
  get profile() { return (bhAppText("Профиль")); },
  get settings() { return (bhAppText("Настройки")); },
  get gallery() { return (bhAppText("Скриншоты")); },
};
const loaders = {
  forge: "Forge",
  fabric: "Fabric",
  neoforge: "NeoForge",
  quilt: "Quilt",
  vanilla: "Vanilla",
  bta: "Better than Adventure",
  get cleanroom() { return (bhAppText("Cleanroom · экспериментально")); },
};
const kinds = {
  get mods() { return [(bhAppText("Моды")), "plug", ""]; },
  get shaderpacks() { return [(bhAppText("Шейдеры")), "sun", "purple"]; },
  get resourcepacks() { return [(bhAppText("Ресурс-паки")), "texture", "blue"]; },
};
const pages = {
  steamInstall: "https://store.steampowered.com/about/",
};
let state,
  view = "home",
  settingsSection = "general",
  kind = "mods",
  lastJob = "",
  acceptedJobGeneration = 0,
  appRequestSequence = 0,
  appliedAppSequence = 0,
  lastPlayJob = "",
  shownExit = "",
  activePoll = false,
  pollTimer = 0,
  refreshAfterPlay = false,
  pollError = "",
  selectingBuild = false,
  buildSelectionIntent = 0,
  playSubmission = false,
  pendingPlayJob = "",
  navigationRequest = 0,
  loadedSkin = 0;
const runWorldObservationLifetime = 5000;
let runWorldObservationEpoch = 0,
  runWorldObservationRequest = 0,
  runWorldObservationLease = null,
  runWorldObservationTimer = 0,
  runSnapshotComparisonRefresh = null;
const active = () => state.profiles.find((p) => p.id === state.active);
// A confirmed file mutation supersedes any full snapshot requested before it.
// Keep the other rows (and their decoded artwork) in place while toggling mods.
function applyContentChanges(profileId, category, changes) {
  if (!state || state.active !== profileId || !Array.isArray(changes) ||
      !Object.hasOwn(kinds, category) || !Array.isArray(state.contents?.[category])) return false;
  appliedAppSequence = ++appRequestSequence;
  const rows = new Map(state.contents[category].map(row => [row.name, row]));
  for (const change of changes) {
    rows.delete(change.previousName);
    rows.delete(change.name);
    if (change.enabled) rows.set(change.name, {
      name: change.name, size: change.size, icon: change.icon || "", managed: Boolean(change.managed),
    });
  }
  state.contents[category] = [...rows.values()].sort((a, b) =>
    a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
  const tab = document.querySelector(`.tabs [data-kind="${category}"]`);
  if (tab) tab.textContent = kinds[category][0] + " · " + state.contents[category].length;
  return true;
}
const favoriteRequests = new Set();
const buildRequests = new Set();
const buildPurgeJobs = new Map();
function setBuildBusy(id, busy) {
  busy = busy || buildRequests.has(id) || buildPurgeJobs.has(id);
  const selector = ["export", "remove", "restore", "purge"].map(action =>
    `[data-${action}-build="${CSS.escape(id)}"]`).join(",");
  const archived = state?.deletedProfiles?.find(build => build.id === id);
  for (const button of document.querySelectorAll(selector)) {
    button.disabled = busy || Boolean(button.dataset.restoreBuild && archived?.purging);
    if (busy) button.setAttribute("aria-busy", "true");
    else button.removeAttribute("aria-busy");
  }
}
async function withBuildRequest(id, task) {
  if (buildRequests.has(id) || buildPurgeJobs.has(id)) return;
  buildRequests.add(id);
  setBuildBusy(id, true);
  try { return await task(); }
  finally {
    buildRequests.delete(id);
    setBuildBusy(id, false);
  }
}
function observeBuildRequests(job) {
  if (!job?.id) return;
  for (const [id, jobId] of buildPurgeJobs) {
    if (job.id === jobId && job.busy) continue;
    buildPurgeJobs.delete(id);
    setBuildBusy(id, false);
  }
}
// Results stay in the bell history. Active downloads have their own persistent panel.
const deliveredBackgroundNotices = new Set();
const pendingNotices = [];
const recentNotices = new Map();
const noticeSession = "ui:" + Date.now().toString(36) + ":" + Math.random().toString(36).slice(2);
let noticeSequence = 0, savingNotice = false, noticeRetryAt = 0;
function moveNotice() {
  const box = $("#notice");
  if (box) { box.hidden = true; box.replaceChildren(); }
}
function clearNotice() { moveNotice(); }
function notice(msg, bad = false, busy = false, owner = "") {
  moveNotice();
  if (!msg || busy) return;
  const message = String(msg).slice(0, 1000), signature = (bad ? "error:" : "success:") + message;
  const now = Date.now();
  if (now - (recentNotices.get(signature) || 0) < 4000) return;
  recentNotices.set(signature, now);
  if (recentNotices.size > 100) recentNotices.delete(recentNotices.keys().next().value);
  pendingNotices.push({message, level: bad ? "error" : "success", eventKey: noticeSession + ":" + (++noticeSequence)});
  if (pendingNotices.length > 200) pendingNotices.shift();
  flushBackgroundNotices();
}
function rememberBackgroundNotice(item) {
  deliveredBackgroundNotices.add(item.key);
  if (deliveredBackgroundNotices.size > 100) deliveredBackgroundNotices.delete(deliveredBackgroundNotices.values().next().value);
  if (item.persist) {
    try {
      const previous = JSON.parse(sessionStorage.getItem("blockharbor-seen-notices") || "[]");
      sessionStorage.setItem("blockharbor-seen-notices", JSON.stringify([...previous.filter(key => key !== item.key).slice(-29), item.key]));
    } catch { /* History delivery does not require session storage. */ }
  }
}
function backgroundNotice(source, event) {
  if (!event?.message || event.busy) return;
  const key = source + ":" + event.id;
  if (deliveredBackgroundNotices.has(key)) return;
  if (event.persist) {
    try { if (JSON.parse(sessionStorage.getItem("blockharbor-seen-notices") || "[]").includes(key)) return; }
    catch { /* Fall back to this window's delivery set. */ }
  }
  rememberBackgroundNotice({...event, key});
  notice(event.message, Boolean(event.bad));
}
async function flushBackgroundNotices() {
  if (savingNotice || !pendingNotices.length || Date.now() < noticeRetryAt) return;
  savingNotice = true;
  try {
    while (pendingNotices.length) {
      const item = pendingNotices[0];
      const result = await act("experienceNotify", item);
      if (pendingNotices[0] === item) pendingNotices.shift();
      window.ExperienceUI?.observeNotifications(result.unread, result.latest);
    }
    noticeRetryAt = 0;
  } catch {
    // Retry from the existing app heartbeat after a brief local connection loss.
    noticeRetryAt = Date.now() + 5000;
  } finally { savingNotice = false; }
}
function observeProgress(job) {
  observeModExchange?.(job);
  observeBuildRequests(job);
  updateRunSnapshotRecoveryState(job);
  updateRunSnapshotPreparationState(job);
  updateRunGuestPreparationsState(job);
  updateRoomExchangeState();
  updateRoomJoinState();
  finishRoomExchangeSearch(job);
  if (pendingRunGuestPreparation && job?.id && job.id !== pendingRunGuestPreparation.id) pendingRunGuestPreparation = null;
  if (pendingRunSnapshotCopy && job?.id && job.id !== pendingRunSnapshotCopy.id) {
    const previous = pendingRunSnapshotCopy;
    pendingRunSnapshotCopy = null;
    if (previous.operation === "search") previous.finish(null, previous).catch(() => {});
  }
  if (pendingRunSnapshotPreparation && job?.id && job.id !== pendingRunSnapshotPreparation.id) pendingRunSnapshotPreparation = null;
  if (pendingRunSnapshotCandidateRecheck && job?.id && job.id !== pendingRunSnapshotCandidateRecheck.id) {
    const previous = pendingRunSnapshotCandidateRecheck;
    pendingRunSnapshotCandidateRecheck = null;
    previous.finish(null, previous).catch(() => {});
    releaseRunSnapshotCandidateRecheckForm(previous);
  }
  if (pendingRunSnapshotCandidates && job?.id && job.id !== pendingRunSnapshotCandidates.id) {
    const previous = pendingRunSnapshotCandidates;
    pendingRunSnapshotCandidates = null;
    previous.finish(null);
  }
  updateRunSnapshotCopyButtons();
  window.DownloadProgressUI?.observe(job);
  // A completed app update already includes preparing its embedded components.
  const startup = job.updater?.startupResult ? null : job.startupNotice;
  backgroundNotice("bootstrap", startup ? {...startup, persist: true} : null);
  window.UpdatesUI?.observe(job.updater);
  window.ExperienceUI?.observeNotifications(job.notificationUnread, job.notificationLatest);
}
function head(title, actions = "", sub = "", icon = "", renameId = "") {
  return (
    '<div class="page-head"><div><h1' + (icon ? ' class="game-panel-title"' : "") + '>' +
    (icon ? ic(icon) : "") + (renameId
      ? '<span tabindex="0" data-rename-title="' + esc(renameId) + '" aria-keyshortcuts="F2 Enter">' + esc(title) + '</span>'
      : esc(title)) +
    "</h1>" +
    (sub ? "<p>" + sub + "</p>" : "") +
    '</div><div class="actions">' +
    actions +
    "</div></div>"
  );
}
function titleRow(title, extra = "") {
  return '<div class="section-head"><h2>' + title + "</h2>" + extra + "</div>";
}
function fmt(size) {
  return size >= 1048576
    ? (globalThis.BlockHarborI18n?.number(size / 1048576, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (size / 1048576).toFixed(1)) + (bhAppText(" МБ"))
    : Math.max(1, Math.round(size / 1024)) + (bhAppText(" КБ"));
}
async function api(path, opt = {}, {withHeaders = false} = {}) {
  const headers = { ...opt.headers, Authorization: "Bearer " + key };
  const consume = async response => ({response, data:
    ["/api/preview", "/api/skin-preview", "/api/skin.png"].includes(path.split("?")[0]) && response.ok
      ? await response.blob() : await response.json()});
  let result;
  try {
    result = window.DesktopUI?.request
      ? await window.DesktopUI.request(path, { ...opt, headers }, consume)
      : await consume(await fetch(path, { ...opt, headers }));
  } catch (error) {
    if (error?.name === "AbortError" || opt.signal?.aborted || error?.connection) throw error;
    const failure = Error((bhAppText("Нет ответа от приложения. Повторяем подключение…")));
    failure.connection = true;
    throw failure;
  }
  if (!result.response.ok) throw Error(result.data.error || (bhAppText("Операция не удалась.")));
  return withHeaders ? {data: result.data, headers: result.response.headers} : result.data;
}
const act = (action, data = {}) =>
  api("/api/action", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, ...data }),
  });
globalThis.RoomTcpUI?.configure({
  act, notice, getExchange: () => roomExchangeValue(), schedule: schedulePoll,
  onExchange: reply => acceptRoomExchangeState(reply, performance.now()),
});
async function updateAppState(isCurrent = () => true) {
  const request = ++appRequestSequence;
  const generation = acceptedJobGeneration;
  const worldRequest = beginRunWorldObservationRequest();
  const joinRequest = beginRoomJoinStateRequest();
  const appearanceRequest = beginRoomAppearanceStateRequest();
  const tcpRequest = globalThis.RoomTcpUI?.begin();
  const mayApply = () => generation === acceptedJobGeneration && request >= appliedAppSequence && isCurrent();
  try {
    const current = await api("/api/state");
    if (!mayApply()) return false;
    appliedAppSequence = request;
    // The full state reads this count after collecting the embedded job. Keep
    // both views coherent, including an event that arrived during that read.
    state = current.job && Number.isFinite(current.notificationUnread)
      ? {...current, job: {...current.job, notificationUnread: current.notificationUnread,
          ...(Object.hasOwn(current, "notificationLatest") ? {notificationLatest: current.notificationLatest} : {})}}
      : current;
    globalThis.BlockHarborI18n?.setLanguage(state.language || "ru");
    acceptRunWorldObservations(current, request, generation, worldRequest);
    acceptRoomExchangeState(current, worldRequest.started);
    acceptRoomJoinState(current, joinRequest);
    acceptRoomAppearanceState(current, appearanceRequest);
    acceptRoomTcpState(current, tcpRequest);
    return true;
  } catch (error) {
    // An obsolete full-state request must not replace a newer operation's
    // notice. Current failures still reach the caller's ordinary error UI.
    if (!mayApply()) return false;
    failRunWorldObservations(request, generation, worldRequest);
    invalidateRoomExchange();
    failRoomJoinState(joinRequest);
    failRoomAppearanceState(appearanceRequest);
    globalThis.RoomTcpUI?.invalidate(tcpRequest);
    throw error;
  }
}
async function refresh() {
  if (await updateAppState()) render();
}
function navigate(v) {
  if (v === "friends") return; // The launcher exchange is paused.
  window.SettingsUI?.flushPending();
  window.ProfileUI?.flushPending();
  navigationRequest++;
  if (v === "downloads") return showSettingsSection("downloads");
  if (v === "packs") return window.PackHubUI?.openCatalog();
  if (v === "worlds") { kind = "worlds"; v = "addons"; }
  view = v;
  render();
  $("main").scrollTop = 0;
  window.scrollTo(0, 0);
}
async function navigateFresh(v, section = null) {
  window.SettingsUI?.flushPending();
  window.ProfileUI?.flushPending();
  const request = ++navigationRequest;
  await updateAppState(() => request === navigationRequest);
  if (request !== navigationRequest) return false;
  // A job or newer refresh can supersede the fetched snapshot without
  // cancelling the user's still-current choice of destination.
  if (section !== null) settingsSection = ["downloads", "support"].includes(section) ? section : "general";
  navigate(v);
  return true;
}
function showSettingsSection(section) {
  window.SettingsUI?.flushPending();
  settingsSection = ["downloads", "support"].includes(section) ? section : "general";
  navigate("settings");
}
function selectInfo(p, inline = false) {
  return (
    '<span class="tag">' +
    esc(p.version) +
    '</span><span class="tag">' +
    (inline ? '<span aria-hidden="true">·</span>' : '<em></em>') +
    esc(loaders[p.loader]) +
    "</span>"
  );
}
function localMode() {
  return state.mode === "local";
}
function profileRunCount(id) {
  if (state.runningCounts && typeof state.runningCounts === "object" && !Array.isArray(state.runningCounts)) {
    const count = state.runningCounts[id] ?? 0;
    return Number.isSafeInteger(count) && count >= 0 ? count : 0;
  }
  if (Array.isArray(state.runningProfiles)) return state.runningProfiles.includes(id) ? 1 : 0;
  return id === state.active && state.gameRunning ? 1 : 0;
}
function updateRunCounts() {
  // A confirmed second JVM means its separate files exist. Retain this local
  // availability hint until the next full state refresh checks the folders.
  for (const profile of state.profiles || []) {
    if (profileRunCount(profile.id) > 1) profile.extraGameFolders = true;
  }
  document.querySelectorAll('[data-act="gameRunsFolder"]').forEach((button) => {
    button.hidden = !active()?.extraGameFolders;
    button.disabled = selectingBuild;
  });
}
function playControls() {
  return (
    '<div class="play-controls">' +
    btn("play", (bhAppText("Играть")), "play", "main") +
    (state.buildProfile === "development" && localMode() && state.steam?.vanilla18Guest === true
      && active()?.version === "1.8" && active()?.loader === "vanilla"
      ? btn("vanilla18Guest", bhAppText("К другу · 1.8.9"), "users", "secondary") : "") +
    "</div>"
  );
}
function updatePlayButtons() {
  const running = profileRunCount(state.active) > 0;
  const building = state.active && state.job?.builds?.some(row => row.busy && row.profileId === state.active);
  const preparing = building || Array.isArray(state.preparingProfiles) && state.preparingProfiles.includes(state.active);
  const claimed = running || preparing || state.runningProfiles?.includes(state.active);
  const unavailable = Boolean(
    selectingBuild || playSubmission || pendingPlayJob || preparing || state.job?.busy,
  );
  const enableSteam = document.querySelector('[data-act="enableSteam"]');
  if (enableSteam) enableSteam.disabled = unavailable || claimed;
  const guest18 = document.querySelector('[data-act="vanilla18Guest"]');
  if (guest18) {
    guest18.disabled = unavailable || claimed;
    guest18.title = bhAppText("Войти в мир 1.8 через отдельный сетевой клиент 1.8.9");
  }
  document.querySelectorAll('[data-act="play"]').forEach((button) => {
    if (button.disabled !== unavailable) button.disabled = unavailable;
    button.title = unavailable
      ? preparing ? (bhAppText("Дождись завершения подготовки этой сборки.")) : (bhAppText("Дождись завершения текущей операции."))
      : running ? (bhAppText("Открыть ещё одно окно Minecraft с этой сборкой.")) : (bhAppText("Запустить выбранную сборку"));
    const label = building ? bhAppText("Подготовка…") : unavailable ? (bhAppText("Подождите…")) : running ? (bhAppText("Запустить ещё")) : (bhAppText("Играть"));
    if (button.dataset.label !== label) {
      button.innerHTML = ic("play") + label;
      button.dataset.label = label;
    }
  });
  updateRunCounts();
  document.querySelectorAll('[data-act="enableFabricSkin"], [data-act="saveWithFabric"]').forEach((button) => {
    button.disabled = Boolean(profileJob || profileSubmission);
  });
}
function homeBuildPicker() {
  if (state.profiles.length < 2) return "";
  const options = state.profiles.map(
    (p) =>
      '<option value="' +
      esc(p.id) +
      '"' +
      (p.id === state.active ? " selected" : "") +
      ">" +
      esc(p.name) +
      " · " +
      esc(p.version) +
      " · " +
      esc(loaders[p.loader]) +
      "</option>",
  );
  return (
    (bhAppText('<label class="build-picker"><select id="homeBuild" aria-label="Активная сборка" title="')) + esc(active()?.name || "") + '">' +
    options.join("") +
    "</select></label>"
  );
}
function home() {
  const p = active();
  if (!p)
    return head((bhAppText("Игровая панель"))) + (bhAppText('<section class="welcome-panel" aria-labelledby="welcomeTitle"><h2 id="welcomeTitle">Привет!</h2><p>BlockHarbor — это лаунчер, который берёт подготовку на себя: версии Minecraft, моды и нужные компоненты собираются в одном месте. Без рекламы, десятка лишних окон и квеста «а куда это всё положить».</p><p>Меньше возни с настройкой — больше времени на то, ради чего ты запускаешь Minecraft.</p><p>Загляни в <strong>Сборки</strong> и нажми <strong>Новая сборка</strong>. А захочешь сразу в путь — выбирай готовую в <strong>Каталоге сборок</strong>.</p><p class="welcome-signoff">Удачи!</p></section>'));
  return (
    head(
      (bhAppText("Игровая панель")),
      homeBuildPicker() + btn("create", (bhAppText("Новая сборка")), "plus"),
    ) +
    (bhAppText('<div class="hero"><canvas id="harborScene" aria-hidden="true"></canvas><div class="hero-body"><div class="eyebrow">Активная сборка</div><h2>')) +
    esc(p.name) +
    '</h2><div class="tags">' +
    selectInfo(p, true) +
    '</div><div class="actions">' +
    playControls() +
    (window.PlayActivityUI?.render(state.playActivity) || "") +
    (bhAppText('<button type="button" class="btn secondary" data-act="gameRunsFolder" title="Миры, снимки и настройки дополнительных окон Minecraft"')) +
    (p.extraGameFolders || profileRunCount(p.id) > 1 ? "" : " hidden") + '>' +
    ic("folder") + (bhAppText("Папки окон</button>")) +
    "</div></div></div>" +
    titleRow(bhAppText("Дополнения сборки")) +
    '<div class="tiles">' +
    Object.entries(kinds)
      .map(
        ([k, [name, icon, col]]) =>
          '<button class="tile" data-kind="' +
          k +
          '"><span class="tile-icon ' +
          col +
          '">' +
          ic(icon) +
          "</span><small>" +
          String(state.contents[k].length).padStart(2, "0") +
          "</small><h3>" +
          name +
          "</h3></button>",
      )
      .join("") +
    "</div>"
  );
}
function buildIdentity(p) {
  if (p.cover && window.ExperienceUI?.media(p.cover)) return `<img class="build-cover" src="${ExperienceUI.media(p.cover)}" alt=""><span class="build-name"><strong>${esc(p.name)}</strong><small>${esc(loaders[p.loader])} · ${esc(p.version)}${p.group_name?" · "+esc(p.group_name):""}</small>${p.description?`<small class="build-description">${esc(p.description)}</small>`:""}</span>`;
  return (
    '<span class="mini-icon">' +
    ic("cube") +
    '</span><span class="build-name"><strong>' +
    esc(p.name) +
    "</strong><small>" +
    esc(loaders[p.loader]) +
    " · " +
    esc(p.version) +
    "</small></span>"
  );
}
function buildRows(profiles) {
  return profiles
    .map((p) => {
      const selected = p.id === state.active;
      const favorite = Boolean(p.favorite);
      const favoriteLabel = favorite ? (bhAppText("Убрать из избранного")) : (bhAppText("Добавить в избранное"));
      return (
        '<div data-profile="' + esc(p.id) + '" class="build-row build-color-' + esc(p.color || 'green') + ' ' +
        (selected ? " active" : "") +
        '">' +
        '<button type="button" class="build-pick" aria-pressed="' +
        selected +
        '" data-pick="' +
        esc(p.id) +
        (bhAppText('" title="Выбрать сборку «')) +
        esc(p.name) +
        '»">' +
        buildIdentity(p) +
        "</button>" +
        '<button type="button" class="btn build-favorite-toggle" data-favorite-build="' +
        esc(p.id) + '" aria-pressed="' + favorite + '" aria-label="' +
        favoriteLabel + ' · ' + esc(p.name) + '" title="' + favoriteLabel + '"' +
        (favoriteRequests.has(p.id) ? ' disabled aria-busy="true"' : "") + '>' +
        ic("star") + "</button>" +
        '<button type="button" class="btn build-settings" data-build-settings="' +
        esc(p.id) +
        (bhAppText('" aria-label="Настройки сборки «')) +
        esc(p.name) +
        (bhAppText('»" title="Настройки сборки">')) +
        ic("gear") +
        (bhAppText("<span>Настройки</span></button>")) +
        '<button type="button" class="btn build-settings" data-export-build="' +
        esc(p.id) +
        (bhAppText('" title="Выгрузить сборку в ZIP" aria-label="Выгрузить сборку «')) +
        esc(p.name) +
        '»">' +
        ic("upload") +
        (bhAppText("<span>Выгрузить</span></button>")) +
        (state.capabilities?.communitySharing === true ? `<button type="button" class="btn build-settings${window.PackHubUI?.isPublished(p.id) ? " is-published" : ""}" data-pack-share="${esc(p.id)}" title="${window.PackHubUI?.isPublished(p.id) ? (bhAppText("Управление публикацией")) : (bhAppText("Поделиться сборкой"))}" aria-label="${window.PackHubUI?.isPublished(p.id) ? (bhAppText("Опубликовано")) : (bhAppText("Поделиться сборкой"))} «${esc(p.name)}»">${ic(window.PackHubUI?.isPublished(p.id) ? "check" : "share")}<span>${window.PackHubUI?.isPublished(p.id) ? (bhAppText("Опубликовано")) : (bhAppText("Поделиться"))}</span></button>` : "") +
        '<button type="button" class="btn danger build-remove" data-remove-build="' +
        esc(p.id) +
        (bhAppText('" aria-label="Удалить сборку «')) +
        esc(p.name) +
        (bhAppText('»" title="Удалить сборку">')) +
        ic("trash") +
        (bhAppText("<span>Удалить</span></button></div>"))
      );
    })
    .join("");
}
function deletedBuilds() {
  const profiles = state.deletedProfiles || [];
  if (!profiles.length) return "";
  return (
    (bhAppText('<details class="deleted-builds"><summary>Удалённые сборки <span>')) +
    profiles.length +
    "</span></summary>" +
    profiles
      .map(
        (p) =>
          '<div class="build-row archived-build">' +
          buildIdentity(p) +
          '<div class="archive-actions"><button type="button" class="btn" data-restore-build="' +
          esc(p.id) +
          '"' +
          (p.purging ? (bhAppText(' disabled title="Удаление файлов уже началось"')) : "") +
          (bhAppText(' aria-label="Восстановить сборку «')) +
          esc(p.name) +
          '»">' +
          ic("refresh") +
          (bhAppText("Восстановить</button>")) +
          '<button type="button" class="build-remove" data-purge-build="' +
          esc(p.id) +
          (bhAppText('" aria-label="Удалить сборку «')) +
          esc(p.name) +
          (bhAppText('» с диска">')) +
          ic("trash") +
          (p.purging ? (bhAppText("Продолжить удаление")) : (bhAppText("Удалить с диска"))) +
          "</button></div></div>",
      )
      .join("") +
    "</details>"
  );
}
function builds() {
  return (
    head(
      (bhAppText("Мои сборки")),
      btn("packCatalog", (bhAppText("Каталог сборок")), "search") +
      btn("importBuild", (bhAppText("Загрузить сборку")), "download") +
        btn("create", (bhAppText("Новая сборка")), "plus", "main"),
    ) +
    (window.ExperienceUI?.filterBar() || "") +
    (state.profiles.length
      ? buildRows(window.ExperienceUI ? ExperienceUI.sortedProfiles(state.profiles) : state.profiles)
      : (bhAppText('<div class="empty">Сборок пока нет.</div>'))) +
    deletedBuilds()
  );
}
function emptyBuildView(title, message) {
  const restore = state.deletedProfiles?.length
    ? (bhAppText('<button type="button" class="btn" data-view="builds">К списку сборок</button>'))
    : "";
  return (
    head(title) +
    '<section class="panel"><p>' +
    message +
    '</p><div class="actions">' +
    btn("create", (bhAppText("Новая сборка")), "plus", "main") +
    btn("importBuild", (bhAppText("Загрузить сборку")), "download") +
    restore +
    "</div></section>"
  );
}
// Reuse decoded images when tabs/state rebuild the list, without an unbounded cache.
const installedIconImages = new Map();
function installedIcon(file) {
  return (
    '<span class="installed-icon" aria-hidden="true" data-image="' +
    esc(file.icon) +
    '">' +
    ic(kinds[kind][1]) +
    "</span>"
  );
}
function mountInstalledIcons() {
  for (const slot of document.querySelectorAll("#view .installed-icon")) {
    const url = slot.dataset.image;
    if (!/^\/api\/content-icon\/[a-f0-9]{64}\.png$/.test(url)) continue;
    const cached = installedIconImages.get(url);
    if (cached && !cached.isConnected) {
      slot.append(cached);
      slot.dataset.loaded = "";
      installedIconImages.delete(url);
      installedIconImages.set(url, cached);
      continue;
    }
    const image = new Image(52, 52);
    image.alt = "";
    image.loading = "lazy";
    image.decoding = "async";
    image.onload = async () => {
      image.onload = image.onerror = null;
      try {
        await image.decode();
      } catch {
        image.remove();
        return;
      }
      slot.dataset.loaded = "";
      installedIconImages.delete(url);
      installedIconImages.set(url, image);
      if (installedIconImages.size > 128) {
        installedIconImages.delete(installedIconImages.keys().next().value);
      }
    };
    image.onerror = () => {
      image.onload = image.onerror = null;
      image.remove();
    };
    slot.append(image);
    image.src = url;
  }
}
function addons() {
  const p = active();
  if (!p) return builds();
  return head(p.name, "", esc(p.description || ""), "", p.id) +
    '<div class="build-settings-bar"><div class="tags build-settings-info">' + selectInfo(p) +
    (bhAppText('</div><div class="build-settings-actions" role="group" aria-label="Действия сборки">')) +
    btn("folder", (bhAppText("Папка сборки")), "folder") +
    (p.version === "1.12.2" && p.loader === "forge" && state.capabilities?.cleanroom === true
      ? btn("cleanroomCopy", (bhAppText("Тестовая копия Cleanroom")), "copy") : "") +
    "</div></div>" +
    (bhAppText('<div class="tabs" aria-label="Содержимое сборки">')) + Object.entries(kinds).map(([k,[v]]) => '<button class="' + (k === kind ? "on" : "") + '" data-kind="' + k + '">' + v + ' · ' + state.contents[k].length + '</button>').join("") + '<button class="' + (kind === "worlds" ? "on" : "") + '" data-kind="worlds">' + esc(bhAppText("Датапаки")) + '</button><button class="'  + (kind === "errors" ? "on" : "") + (bhAppText('" data-kind="errors">Ошибки сборки</button></div>')) +
    (kind === "errors"
      ? '<section class="panel" id="buildErrorsPanel"><div class="build-errors-heading"><h2>' + esc(bhAppText("Ошибки сборки")) +
        '</h2><div class="build-error-actions">' +
        (canExchangeMods() ? btn("friendPreflight", bhAppText("Доустановить моды"), "download", "main") : "") +
        '<button type="button" class="btn" data-experience="exportBuildErrors" data-experience-profile="' +
        esc(p.id) + '" title="' + esc(bhAppText("Сохранить отчёт об ошибках в папку «Загрузки»")) + '" hidden disabled>' +
        ic("upload") + esc(bhAppText("Выгрузить")) + '</button><button type="button" class="btn" data-experience="clearBuildErrors" data-experience-profile="' +
        esc(p.id) + '" disabled>' + ic("trash") + esc(bhAppText("Очистить")) + '</button></div></div><div data-error-list aria-live="polite">' +
        esc(bhAppText("Загружаем записи…")) + '</div></section>'
      : kind === "worlds"
      ? (window.DatapacksUI?.render(p) || (bhAppText('<div class="empty">Подготавливаем список миров…</div>')))
      : p.loader === "bta"
      ? (bhAppText('<section class="panel"><h2>Официальный профиль Better than Adventure</h2><p>В этой версии поддерживается готовый официальный профиль BTA. Установка дополнительных модов, шейдеров и современных ресурс-паков для него пока недоступна.</p><p>Сохранения и резервные копии доступны в разделе «Миры и копии» этой сборки.</p></section>'))
      : '<div class="splitbar addon-actions"><div class="actions">' +
        (canExchangeMods() ? btn("friendPreflight", bhAppText("Сверить моды"), "users") : "") +
        btn("add", kind === "mods" ? bhAppText("Добавить мод") : kind === "shaderpacks" ? bhAppText("Добавить шейдер") : bhAppText("Добавить ресурс-пак"), "plus") + btn("openCatalog", (bhAppText("Скачать")), "download", "main") + '</div></div>' +
        (window.BuildCareUI?.content(p, kind, state.contents[kind]) || (bhAppText('<div class="empty">Подготавливаем управление содержимым…</div>'))));
}
// Manual recovery for either kind of Steam world. Keep one-time codes out of persisted state.
let observeModExchange = null;
function canExchangeMods() {
  return (kind === "mods" || kind === "errors") && state.buildProfile === "development" && state.steam?.preflight === true;
}
function friendCode(value) {
  const text = typeof value === "string" ? value.trim() : "";
  if (!/^(?:[a-z0-9]{16}|[a-z0-9]{4}(?:-[a-z0-9]{4}){3})$/i.test(text)) return "";
  return text.replaceAll("-", "").toUpperCase().match(/.{4}/g).join("-");
}
function showModExchange() {
  const profile = active(), dialog = $("#dialog");
  if (!canExchangeMods() || view !== "addons" || !profile || dialog.open) return;
  modal(bhAppText(kind === "errors" ? "Доустановить моды" : "Сверить моды"),
    '<section id="modExchange" class="stack"><strong>' + esc(profile.name) + ' · Minecraft ' +
    esc(profile.version) + ' · ' + esc(loaders[profile.loader]) + '</strong>' +
    '<form autocomplete="off" class="stack"><p>' +
    esc(bhAppText("До запуска игры отправь другу одноразовый код или введи его код, чтобы установить недостающие моды. Версия Minecraft и загрузчик должны совпадать.")) +
    '</p><label>' + esc(bhAppText("Код друга")) +
    '<input class="field" type="text" dir="ltr" maxlength="32" placeholder="XXXX-XXXX-XXXX-XXXX" spellcheck="false" required></label>' +
    '<div class="actions"><button class="btn" type="button">' + ic("share") + esc(bhAppText("Поделиться")) +
    '</button><button class="btn main" type="submit" disabled>' + ic("download") + esc(bhAppText("Получить моды")) + '</button></div></form>' +
    '<div data-pairing hidden><label for="myFriendCode">' + esc(bhAppText("Твой одноразовый код")) +
    '</label><div class="actions"><input class="field" id="myFriendCode" dir="ltr" readonly autocomplete="off">' +
    btn("copyFriendCode", bhAppText("Копировать"), "copy") + '</div></div>' +
    '<p role="status" hidden></p><button type="button" class="btn" data-stop hidden>' +
    esc(bhAppText("Отменить")) + '</button></section>', {contentSized: true});
  const panel = $("#modExchange"), form = panel.querySelector("form"), input = form.querySelector("input");
  const share = form.querySelector('[type="button"]'), get = form.querySelector('[type="submit"]');
  const pairing = panel.querySelector("[data-pairing]"), output = panel.querySelector("#myFriendCode");
  const status = panel.querySelector('[role="status"]'), stop = panel.querySelector("[data-stop]");
  const current = () => dialog.open && panel.isConnected && state.active === profile.id && canExchangeMods();
  let jobId = "", submitting = false;
  const cancel = id => act("cancelFriendPreflight", {job: id}).catch(error => notice(error.message, true));
  function observe(job) {
    if (!jobId) return;
    if (!current()) {
      output.value = "";
      if (dialog.open && panel.isConnected) closeDialog();
      return;
    }
    const same = job?.id === jobId && job.kind === "friend-preflight" && job.profileId === profile.id;
    const active = same && job.busy;
    const code = active && !job.cancelRequested ? friendCode(job.friendCode) : "";
    pairing.hidden = !code;
    if (output.value !== code) output.value = code;
    stop.hidden = !active || !job.cancellable || job.cancelRequested === true;
    status.textContent = same ? job.message : bhAppText("Операция не удалась.");
    status.hidden = !status.textContent;
    if (!active) {
      jobId = "";
      if (same && (job.ok || job.cancelled)) closeDialog();
      else form.hidden = false;
    }
  }
  async function start(code) {
    if (!current() || submitting || jobId || form.hidden) return;
    submitting = true;
    form.hidden = true;
    status.hidden = false;
    status.textContent = bhAppText("Подготовка…");
    try {
      await runJob("friendPreflight", {id: profile.id, code}, {accepted: reply => {
        if (!current() || observeModExchange !== observe) return cancel(reply.job);
        jobId = reply.job;
        input.value = "";
        share.disabled = false;
        get.disabled = true;
      }});
    } catch (error) {
      if (current()) { status.textContent = error.message; form.hidden = false; }
    } finally { submitting = false; }
  }
  observeModExchange = observe;
  whenDialogClosed(dialog, panel, () => {
    if (observeModExchange === observe) observeModExchange = null;
    output.value = input.value = "";
    if (jobId) cancel(jobId);
  });
  input.addEventListener("input", () => {
    share.disabled = Boolean(input.value.trim());
    get.disabled = !friendCode(input.value);
  });
  share.addEventListener("click", () => start(""));
  form.addEventListener("submit", event => {
    event.preventDefault();
    const code = friendCode(input.value);
    if (code) start(code);
  });
  stop.addEventListener("click", closeDialog);
  if (state.job?.busy && state.job.kind === "friend-preflight" && state.job.profileId === profile.id) {
    form.hidden = true;
    jobId = state.job.id;
    observe(state.job);
  } else input.focus();
}
async function showSteamCheck() {
  const profile = active();
  if (!profile) return;
  modal(
    (bhAppText("Проверка игры по сети")),
    (bhAppText('<p id="steamCheckWaiting" role="status">Проверяем файлы и последний запуск…</p>')),
  );
  const pending = $("#steamCheckWaiting");
  const data = await api(
    "/api/steam/check?" + new URLSearchParams({ id: profile.id }),
  );
  if (!pending.isConnected || !$("#dialog").open || state.active !== profile.id)
    return;
  const row = (title, value) =>
    "<p><strong>" + esc(title) + "</strong><br>" + esc(value) + "</p>";
  const when = data.logTime
    ? new Date(data.logTime * 1000).toLocaleString(globalThis.BlockHarborI18n?.locale || "ru-RU")
    : "";
  const repairs = [];
  const issues = Array.isArray(data.issues) ? data.issues : [];
  if (issues.includes("host"))
    repairs.push((bhAppText("В настройках e4steam отключено открытие мира через Steam.")));
  if (issues.includes("appid"))
    repairs.push(
      (bhAppText("В файле steam_appid.txt указан другой App ID. Для этой сборки e4steam нужен 480.")),
    );
  const body = [
    row(
      data.profile,
      ["Minecraft " + data.version, data.loader, data.loaderVersion]
        .filter(Boolean)
        .join(" · "),
    ),
    row(
      (bhAppText("Компоненты Steam")),
      !data.supported
        ? (bhAppText("У этой версии и загрузчика нет встроенного комплекта."))
        : (data.ready ? (bhAppText("Установлены")) : (bhAppText("Требуется подготовка"))) +
            (data.coreVersion ? " · e4steam " + data.coreVersion : "") +
            (data.addonVersion ? " · Public Servers " + data.addonVersion : ""),
    ),
    repairs.map((text) => row((bhAppText("Настройка сборки")), text)).join(""),
    data.configNote ? row((bhAppText("Настройки")), data.configNote) : "",
    row(when ? (bhAppText("Последний журнал · ")) + when : (bhAppText("Журнал Minecraft")), data.log),
    data.modCode
      ? (bhAppText('<label for="steamModCode">Код набора модов · ')) +
        Number(data.modCount) +
        " JAR</label>" +
        '<div class="actions steam-code"><input class="field" id="steamModCode" readonly value="' +
        esc(data.modCode) +
        '">' +
        btn("copySteamCode", (bhAppText("Копировать")), "copy") +
        (bhAppText('</div><p class="note">Сравните код на обоих компьютерах. Он учитывает версию Minecraft, загрузчик и содержимое всех JAR. При расхождении сверьте моды или передайте другу ZIP сборки.</p>'))
      : row((bhAppText("Сравнение модов")), data.modNote || (bhAppText("Код набора модов пока недоступен."))),
    data.downloadProxy
      ? (bhAppText('<p class="note">Для загрузок обнаружен прокси. Игровой трафик e4steam проходит через настольный Steam.</p>'))
      : "",
    repairs.length
      ? (bhAppText('<p class="note">Исправление восстановит отмеченные параметры. Копия исходных файлов сохранится в папке сборки.</p>'))
      : "",
    '<div class="dialog-actions">' +
      (data.supported && !data.ready
        ? btn("prepareSteam", (bhAppText("Подготовить файлы Steam")), "download", "main")
        : "") +
      (data.supported && repairs.length
        ? btn("repairSteamSettings", (bhAppText("Исправить настройки Steam")), "gear")
        : "") +
      btn("openSteam", (bhAppText("Открыть Steam")), "users") +
      "</div>",
  ].join("");
  modal((bhAppText("Проверка игры по сети")), body);
}

function hasRoomFeatures() {
  if (Object.hasOwn(state || {}, "roomFeaturesEnabled")) return state.roomFeaturesEnabled === true;
  // Older Development fixtures predate the explicit backend capability.
  return state?.buildProfile === "development";
}
function acceptRoomTcpState(payload, request) {
  if (hasRoomFeatures()) globalThis.RoomTcpUI?.accept(payload, request);
  else globalThis.RoomTcpUI?.invalidate(request);
}
function hasRunSnapshots() {
  return hasRoomFeatures() && state?.runSnapshots?.phase === "M1a";
}
function runSnapshotRows() {
  if (!hasRunSnapshots() || !Array.isArray(state.runSnapshots.runs)) return [];
  const ids = new Set();
  return state.runSnapshots.runs.slice(0, 128).filter(row => {
    if (!row || !/^[a-f0-9]{32}$/.test(row.runId) || !/^[a-f0-9]{32}$/.test(row.profile) ||
        !Number.isInteger(row.slot) || row.slot < 0 || row.slot > 127 || ids.has(row.runId) ||
        !["captured-before-start", "unavailable", "preparing"].includes(row.capture)) return false;
    ids.add(row.runId);
    return true;
  });
}
function hasRunWorldObservations() {
  return hasRunSnapshots() && ["neoforge-local-world-v1", "neoforge-local-world-v2", "neoforge-local-world-v3", "neoforge-local-world-v4", "neoforge-local-world-v5"].includes(state.runSnapshots.worldObservation);
}
function runWorldObservationNow() {
  // An unavailable monotonic clock cannot establish a fresh observation.
  return globalThis.performance?.now?.() ?? NaN;
}
function beginRunWorldObservationRequest() {
  return {epoch: runWorldObservationEpoch, started: runWorldObservationNow()};
}
function decodeRunWorldObservations(value) {
  const object = item => item && typeof item === "object" && !Array.isArray(item);
  const hex = (item, size) => typeof item === "string" && new RegExp("^[a-f0-9]{" + size + "}$").test(item);
  const capability = state?.runSnapshots?.worldObservation;
  const effective = capability === "neoforge-local-world-v5";
  const configs = effective || capability === "neoforge-local-world-v4";
  const selected = configs || capability === "neoforge-local-world-v3";
  const resources = selected || capability === "neoforge-local-world-v2";
  const format = "BlockHarborWorldObservations/" + (effective ? "5" : configs ? "4" : selected ? "3" : resources ? "2" : "1");
  if (!object(value) || Object.keys(value).length !== 2 || !Object.hasOwn(value, "format") || !Object.hasOwn(value, "items") ||
      !hasRunWorldObservations() || value.format !== format ||
      !Array.isArray(value.items) || value.items.length > 128) return null;
  const items = new Map();
  for (const item of value.items) {
    if (!object(item) || Object.keys(item).length !== (effective ? 9 : configs ? 8 : resources ? 7 : 6) ||
        !["runId", "profileId", "slot", "snapshotId", "state", "worldSessionId"].every(key => Object.hasOwn(item, key)) ||
        !hex(item.runId, 32) || !hex(item.profileId, 32) ||
        !hex(item.snapshotId, 64) || !Number.isInteger(item.slot) || item.slot < 0 || item.slot > 127 ||
        !["menu", "open", "closed", "unavailable"].includes(item.state) || items.has(item.runId) ||
        (item.state === "open" ? !hex(item.worldSessionId, 32) : item.worldSessionId !== null)) return null;
    if (resources) {
      const applied = item.appliedResources;
      if (!Object.hasOwn(item, "appliedResources") || !object(applied) || Object.keys(applied).length !== (effective ? 4 : selected ? 3 : 2) ||
          !["status", "generation"].every(key => Object.hasOwn(applied, key)) ||
          !["unavailable", "pending", "applied", "failed"].includes(applied.status) ||
          (applied.status === "unavailable" ? applied.generation !== null :
            !Number.isSafeInteger(applied.generation) || applied.generation < 1) ||
          (item.state !== "open" && applied.status !== "unavailable")) return null;
      if (selected) {
        const inputs = applied.selectedInputs;
        if (!Object.hasOwn(applied, "selectedInputs") || !object(inputs) || Object.keys(inputs).length !== 4 ||
            !["status", "verifiedCount", "unverifiedPackCount", "digest"].every(key => Object.hasOwn(inputs, key)) ||
            !["unavailable", "observed"].includes(inputs.status) ||
            (inputs.status === "unavailable" ?
              inputs.verifiedCount !== null || inputs.unverifiedPackCount !== null || inputs.digest !== null :
              applied.status !== "applied" || !Number.isInteger(inputs.verifiedCount) ||
              inputs.verifiedCount < 0 || inputs.verifiedCount > 32 || !Number.isInteger(inputs.unverifiedPackCount) ||
              inputs.unverifiedPackCount < 0 || inputs.unverifiedPackCount > 128 ||
              inputs.verifiedCount + inputs.unverifiedPackCount > 128 || !hex(inputs.digest, 64))) return null;
        items.set(item.runId, {...item, appliedResources: {...applied, selectedInputs: {...inputs}}});
      } else items.set(item.runId, {...item, appliedResources: {...applied}});
    } else items.set(item.runId, {...item});
    if (effective) {
      const current = item.appliedResources.effectiveResources;
      const fields = ["status", "digest", "resourceCount", "stackCount", "providerCount", "unknownProviders"];
      const count = (value, limit) => Number.isInteger(value) && value >= 0 && value <= limit;
      if (!Object.hasOwn(item.appliedResources, "effectiveResources") || !object(current) ||
          Object.keys(current).length !== fields.length || !fields.every(key => Object.hasOwn(current, key)) ||
          !["unavailable", "observed", "partial"].includes(current.status) ||
          (current.status === "unavailable" ? fields.slice(1).some(key => current[key] !== null) :
            item.state !== "open" || item.appliedResources.status !== "applied" || !hex(current.digest, 64) ||
            !count(current.resourceCount, 32768) || !count(current.stackCount, 131072) ||
            current.stackCount < current.resourceCount || !count(current.providerCount, 256) ||
            !count(current.unknownProviders, current.providerCount) ||
            (current.status === "observed") !== (current.unknownProviders === 0) ||
            current.status === "partial" && (current.resourceCount !== 0 || current.stackCount !== 0))) return null;
      const composition = decodeRunComposition(item.composition, item);
      if (!Object.hasOwn(item, "composition") || composition === null) return null;
      items.set(item.runId, {...items.get(item.runId), composition,
        appliedResources: {...items.get(item.runId).appliedResources, effectiveResources: {...current}}});
    }
    if (configs) {
      const config = item.serverConfig;
      if (!Object.hasOwn(item, "serverConfig") || !object(config) || Object.keys(config).length !== 3 ||
          !["status", "generation", "digest"].every(key => Object.hasOwn(config, key)) ||
          !["unavailable", "observed"].includes(config.status) ||
          (config.status === "unavailable" ? config.generation !== null || config.digest !== null :
            item.state !== "open" || !Number.isSafeInteger(config.generation) || config.generation < 1 || !hex(config.digest, 64))) return null;
      items.set(item.runId, {...items.get(item.runId), serverConfig: {...config}});
    }
  }
  return items;
}
function decodeRunComposition(value, item) {
  const object = row => row && typeof row === "object" && !Array.isArray(row);
  const fields = ["format", "policy", "status", "runId", "profileId", "slot", "snapshotId", "revisionId",
    "worldSessionId", "sequence", "digest", "components", "generations", "reasons", "shareable", "compatibility"];
  const names = ["execution", "sharedConfigs", "scripts", "serverConfig", "worldResources"];
  const absent = {execution: "execution-unconfirmed", sharedConfigs: "configs-unconfirmed", scripts: "scripts-unconfirmed",
    serverConfig: "server-config-unconfirmed", worldResources: "resources-unconfirmed"};
  const exact = (row, keys) => object(row) && Object.keys(row).length === keys.length && keys.every(key => Object.hasOwn(row, key));
  if (!exact(value, fields) || value.format !== "BlockHarborRunComposition/1" ||
      value.policy !== "minecraft-1.21.1-neoforge-21.1.267-local-v1" ||
      !["unavailable", "partial", "complete"].includes(value.status) || value.shareable !== false ||
      value.compatibility !== "unconfirmed" || !exact(value.components, names) ||
      !exact(value.generations, names.slice(1)) || !Array.isArray(value.reasons) || value.reasons.length > 5) return null;
  if (value.status === "unavailable") {
    if (fields.slice(3, 11).some(key => value[key] !== null) ||
        names.some(key => value.components[key] !== "unavailable") ||
        names.slice(1).some(key => value.generations[key] !== null) ||
        value.reasons.length !== 1 || value.reasons[0] !== "world-unavailable") return null;
  } else {
    if (item.state !== "open" || ["runId", "profileId", "slot", "snapshotId", "worldSessionId"].some(key => value[key] !== item[key]) ||
        typeof value.revisionId !== "string" || !/^[a-f0-9]{64}$/.test(value.revisionId) ||
        typeof value.digest !== "string" || !/^[a-f0-9]{64}$/.test(value.digest) ||
        !Number.isSafeInteger(value.sequence) || value.sequence < 1) return null;
    const reasons = [];
    for (const name of names) {
      const status = value.components[name];
      if (!["observed", "partial", "unavailable", "not-required"].includes(status) ||
          status === "not-required" && name !== "scripts" || name === "execution" && status === "partial") return null;
      if (name !== "execution" && (status === "unavailable" ? value.generations[name] !== null :
          !Number.isSafeInteger(value.generations[name]) || value.generations[name] < 1)) return null;
      if (status === "unavailable") reasons.push(absent[name]);
      if (status === "partial") reasons.push(name + "-partial");
    }
    reasons.sort();
    if (value.status !== (reasons.length ? "partial" : "complete") ||
        value.reasons.length !== reasons.length || reasons.some((reason, index) => value.reasons[index] !== reason)) return null;
    if (value.components.serverConfig === "observed" &&
        (item.serverConfig?.status !== "observed" || value.generations.serverConfig !== item.serverConfig.generation)) return null;
    if (["observed", "partial"].includes(value.components.worldResources) &&
        (item.appliedResources.status !== "applied" || value.generations.worldResources !== item.appliedResources.generation ||
         value.components.worldResources !== item.appliedResources.effectiveResources.status)) return null;
  }
  return {...value, components: {...value.components}, generations: {...value.generations}, reasons: [...value.reasons]};
}
function clearRunWorldObservationLease() {
  clearTimeout(runWorldObservationTimer);
  runWorldObservationTimer = 0;
  runWorldObservationLease = null;
}
function invalidateRunWorldObservations() {
  // Focus/visibility changes fence requests that began in the previous view.
  runWorldObservationEpoch++;
  clearRunWorldObservationLease();
  updateRunWorldObservationLines();
}
function currentRunWorldObservationRequest(request, generation, proof) {
  return proof.epoch === runWorldObservationEpoch && generation === acceptedJobGeneration &&
    request >= appliedAppSequence && request >= runWorldObservationRequest;
}
function acceptRunWorldObservations(payload, request, generation, proof) {
  if (!currentRunWorldObservationRequest(request, generation, proof)) return;
  runWorldObservationRequest = request;
  clearRunWorldObservationLease();
  const now = runWorldObservationNow(), expires = proof.started + runWorldObservationLifetime;
  const items = decodeRunWorldObservations(payload?.worldObservations);
  if (hasRunWorldObservations() && !document.hidden && items && Number.isFinite(proof.started) &&
      Number.isFinite(now) && now >= proof.started && now < expires) {
    // The lease belongs to this request's start, never to response arrival or
    // a later render of the same state/job. Raw cached payloads cannot renew it.
    const lease = {items, started: proof.started, expires};
    runWorldObservationLease = lease;
    const expire = () => {
      if (runWorldObservationLease !== lease) return;
      const current = runWorldObservationNow(), remaining = lease.expires - current;
      if (!Number.isFinite(current) || current < lease.started || remaining <= 0) {
        clearRunWorldObservationLease();
        updateRunWorldObservationLines();
      } else runWorldObservationTimer = setTimeout(expire, remaining);
    };
    expire();
  }
  updateRunWorldObservationLines();
}
function failRunWorldObservations(request, generation, proof) {
  if (!currentRunWorldObservationRequest(request, generation, proof)) return;
  runWorldObservationRequest = request;
  clearRunWorldObservationLease();
  updateRunWorldObservationLines();
}
function runWorldObservationBinding(row) {
  return row.profile + ":" + row.slot + ":" +
    (typeof row.snapshotId === "string" && /^[a-f0-9]{64}$/.test(row.snapshotId) ? row.snapshotId : "");
}
function runWorldObservationItem(row) {
  const lease = runWorldObservationLease, now = runWorldObservationNow();
  if (!hasRunWorldObservations() || document.hidden || !row || !lease || !Number.isFinite(now) ||
      now < lease.started || now >= lease.expires || row.capture !== "captured-before-start" ||
      row.runtime?.minecraft !== "1.21.1" || row.runtime?.loader !== "neoforge" || row.runtime?.loaderVersion !== "21.1.267")
    return null;
  const item = lease.items.get(row.runId);
  if (!item || item.profileId !== row.profile || item.slot !== row.slot || item.snapshotId !== row.snapshotId) return null;
  if (state.runSnapshots.worldObservation === "neoforge-local-world-v5" &&
      item.composition.status !== "unavailable" && item.composition.components.execution === "observed" &&
      (row.execution?.status !== "isolated" || row.execution?.scope !== "classpath-java-mods" ||
       row.execution?.revisionId !== item.composition.revisionId)) return null;
  return item;
}
function runWorldObservationState(row) {
  return runWorldObservationItem(row)?.state ?? "unavailable";
}
function runWorldAppliedResourcesState(row) {
  if (!["neoforge-local-world-v2", "neoforge-local-world-v3", "neoforge-local-world-v4", "neoforge-local-world-v5"].includes(state?.runSnapshots?.worldObservation)) return null;
  const item = runWorldObservationItem(row);
  return item?.state === "open" ? item.appliedResources?.status ?? "unavailable" : null;
}
function runWorldAppliedResourcesText(value) {
  if (value === "pending") return bhAppText("Ресурсы мира загружаются");
  if (value === "applied") return bhAppText("Ресурсы мира применены");
  if (value === "failed") return bhAppText("Ошибка перезагрузки ресурсов мира");
  return bhAppText("Применение ресурсов мира не подтверждено");
}
function runWorldSelectedInputs(row) {
  if (!["neoforge-local-world-v3", "neoforge-local-world-v4", "neoforge-local-world-v5"].includes(state?.runSnapshots?.worldObservation)) return null;
  const item = runWorldObservationItem(row);
  return item?.state === "open" && item.appliedResources?.status === "applied"
    ? item.appliedResources.selectedInputs : null;
}
function runWorldSelectedInputsText(inputs) {
  if (inputs.status !== "observed") return bhAppText("Источники пакетов не подтверждены");
  return bhAppText("Подтверждено сохранённых ZIP: {count}").replace("{count}", String(inputs.verifiedCount)) + " · " +
    bhAppText("Пакетов с неподтверждённым источником: {count}").replace("{count}", String(inputs.unverifiedPackCount));
}
function runWorldServerConfig(row) {
  if (!["neoforge-local-world-v4", "neoforge-local-world-v5"].includes(state?.runSnapshots?.worldObservation)) return null;
  const item = runWorldObservationItem(row);
  return item?.state === "open" ? item.serverConfig : null;
}
function runWorldServerConfigText(config) {
  return bhAppText(config.status === "observed" ? "Серверные настройки NeoForge приняты" : "Серверные настройки NeoForge не подтверждены");
}
function runWorldEffectiveResources(row) {
  if (state?.runSnapshots?.worldObservation !== "neoforge-local-world-v5") return null;
  const item = runWorldObservationItem(row);
  return item?.state === "open" ? item.appliedResources.effectiveResources : null;
}
function runWorldComposition(row) {
  if (state?.runSnapshots?.worldObservation !== "neoforge-local-world-v5") return null;
  return runWorldObservationItem(row)?.composition ?? null;
}
function runWorldEffectiveResourcesText(value) {
  if (value.status === "observed") return bhAppText("Итоговые ресурсы мира подтверждены: {count}").replace("{count}", String(value.resourceCount));
  if (value.status === "partial") return bhAppText("В ресурсах мира есть неподтверждённые источники");
  return bhAppText("Итоговый состав ресурсов мира не подтверждён");
}
function runWorldCompositionText(value) {
  if (!value || value.status === "unavailable") return bhAppText("Проверка состава недоступна");
  if (value.status === "complete") return bhAppText("Состав запуска подтверждён");
  const labels = {execution: "Среда запуска", sharedConfigs: "Общие настройки", scripts: "Скрипты",
    serverConfig: "Серверные настройки", worldResources: "Ресурсы мира"};
  const missing = Object.entries(labels).filter(([key]) => ["partial", "unavailable"].includes(value.components[key]))
    .map(([, text]) => bhAppText(text));
  return bhAppText("Состав запуска подтверждён частично") + (missing.length ? ": " + missing.join(" · ") : "");
}
function runWorldObservationText(value, resources = null, inputs = null, config = null, effective = null, composition = null) {
  const showSelectedInputs = inputs !== null &&
    (effective === null || effective.status === "unavailable" && inputs.status === "observed");
  if (value === "menu") return bhAppText("Локальный мир: меню игры");
  if (value === "open") return bhAppText("Локальный мир открыт") +
    (resources === null ? "" : " · " + runWorldAppliedResourcesText(resources)) +
    (showSelectedInputs ? " · " + runWorldSelectedInputsText(inputs) : "") +
    (effective === null ? "" : " · " + runWorldEffectiveResourcesText(effective)) +
    (config === null ? "" : " · " + runWorldServerConfigText(config)) +
    (composition === null ? "" : " · " + runWorldCompositionText(composition));
  if (value === "closed") return bhAppText("Локальный мир закрыт");
  return bhAppText("Наблюдение локального мира недоступно");
}
function runWorldObservationMarkup(row) {
  if (!hasRunWorldObservations()) return "";
  const value = runWorldObservationState(row), resources = runWorldAppliedResourcesState(row), inputs = runWorldSelectedInputs(row);
  const config = runWorldServerConfig(row);
  const effective = runWorldEffectiveResources(row), composition = runWorldComposition(row);
  return '<p data-run-world="' + row.runId + '" data-run-world-binding="' + runWorldObservationBinding(row) +
    '" data-world-state="' + value + '"' + (resources === null ? '' : ' data-resource-state="' + resources + '"') +
    (inputs === null ? '' : ' data-selected-input-state="' + inputs.status + '"') +
    (config === null ? '' : ' data-server-config-state="' + config.status + '"') +
    (effective === null ? '' : ' data-effective-resource-state="' + effective.status + '"') +
    (composition === null ? '' : ' data-composition-state="' + composition.status + '"') +
    ' role="status">' + esc(runWorldObservationText(value, resources, inputs, config, effective, composition)) + '</p>';
}
function updateRunWorldObservationLines() {
  const rows = new Map(runSnapshotRows().map(row => [row.runId, row]));
  for (const node of document.querySelectorAll('[data-run-world]')) {
    const row = rows.get(node.dataset.runWorld);
    const bound = row && node.dataset.runWorldBinding === runWorldObservationBinding(row);
    const value = bound ? runWorldObservationState(row) : "unavailable";
    const resources = bound ? runWorldAppliedResourcesState(row) : null;
    const inputs = bound ? runWorldSelectedInputs(row) : null;
    const config = bound ? runWorldServerConfig(row) : null;
    const effective = bound ? runWorldEffectiveResources(row) : null;
    const composition = bound ? runWorldComposition(row) : null;
    const text = runWorldObservationText(value, resources, inputs, config, effective, composition);
    node.hidden = !hasRunWorldObservations();
    if (node.dataset.worldState !== value) node.dataset.worldState = value;
    if (resources === null) delete node.dataset.resourceState;
    else if (node.dataset.resourceState !== resources) node.dataset.resourceState = resources;
    if (inputs === null) delete node.dataset.selectedInputState;
    else if (node.dataset.selectedInputState !== inputs.status) node.dataset.selectedInputState = inputs.status;
    if (config === null) delete node.dataset.serverConfigState;
    else if (node.dataset.serverConfigState !== config.status) node.dataset.serverConfigState = config.status;
    if (effective === null) delete node.dataset.effectiveResourceState;
    else if (node.dataset.effectiveResourceState !== effective.status) node.dataset.effectiveResourceState = effective.status;
    if (composition === null) delete node.dataset.compositionState;
    else if (node.dataset.compositionState !== composition.status) node.dataset.compositionState = composition.status;
    if (node.textContent !== text) node.textContent = text;
  }
  runSnapshotComparisonRefresh?.();
}
function runSnapshotLabel(row) {
  const profile = state.profiles?.find(value => value.id === row.profile);
  return (profile?.name || bhAppText("Сборка")) + " · " + bhAppText("Окно") + " " + (row.slot + 1);
}
function runSnapshotRuntime(row) {
  const runtime = row.runtime;
  if (!runtime || typeof runtime.minecraft !== "string" || typeof runtime.loader !== "string")
    return bhAppText("Версия запуска не зафиксирована");
  const loader = Object.hasOwn(loaders, runtime.loader) ? loaders[runtime.loader] : runtime.loader;
  const pin = typeof runtime.loaderVersion === "string" ? " " + runtime.loaderVersion.slice(0, 150)
    : runtime.loader === "vanilla" ? "" : " · " + bhAppText("Версия загрузчика неизвестна");
  return "Minecraft " + runtime.minecraft.slice(0, 150) + " · " + String(loader).slice(0, 150) + pin;
}
function runSnapshotExecution(row) {
  if (row.capture === "preparing") return "";
  const value = row.execution;
  const object = value && typeof value === "object" && !Array.isArray(value);
  const initialConfig = object && Object.hasOwn(value, "initialConfig");
  const isolated = object && Object.keys(value).length === (initialConfig ? 6 : 5) &&
    value.status === "isolated" && ["classpath", "classpath-java", "classpath-java-mods"].includes(value.scope) &&
    (!initialConfig || value.initialConfig === "neoforge-common-v1" && value.scope === "classpath-java-mods") &&
    typeof value.revisionId === "string" && /^[a-f0-9]{64}$/.test(value.revisionId) &&
    Number.isInteger(value.fileCount) && value.fileCount >= 1 && value.fileCount <= 4096 &&
    Number.isSafeInteger(value.byteCount) && value.byteCount >= 0 && value.byteCount <= 8 * 1024 ** 3;
  const label = isolated ? bhAppText(value.scope === "classpath-java-mods"
    ? "Отдельные Java, библиотеки и моды" : value.scope === "classpath-java"
      ? "Отдельные Java и библиотеки" : "Отдельные библиотеки запуска") : bhAppText("Изоляция библиотек не подтверждена");
  const settings = isolated && initialConfig ? '<p class="note" data-run-initial-config="neoforge-common-v1">' +
    esc(bhAppText("Начальные общие настройки NeoForge сохранены")) + '</p>' : '';
  return '<p class="note" data-run-execution="' + (isolated ? 'isolated' : 'unconfirmed') + '">' + esc(label) + '</p>' + settings;
}
function capturedRunSnapshots() {
  return runSnapshotRows().filter(row => row.capture === "captured-before-start" &&
    typeof row.snapshotId === "string" && /^[a-f0-9]{64}$/.test(row.snapshotId));
}
let runSnapshotCopySubmission = false, pendingRunSnapshotCopy = null;
let runSnapshotSearchCopySubmission = false;
let runSnapshotCandidatesSubmission = false, pendingRunSnapshotCandidates = null;
let runSnapshotPreparationSubmission = false, pendingRunSnapshotPreparation = null;
let runSnapshotCandidateRecheckSubmission = false, pendingRunSnapshotCandidateRecheck = null;
let runSnapshotRecoverySignature = "";
let runSnapshotPreparationSignature = "";
let runGuestPreparationSubmission = false, pendingRunGuestPreparation = null;
let runGuestPreparationSignature = "";
function hasRunGuestPreparations() {
  return hasRunSnapshots() && state.runSnapshots.guestPreparation === "durable-local-v1";
}
function runGuestPreparationCapability(value) {
  return hasRunGuestPreparations() && value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === 2 && typeof value.available === "boolean" &&
    typeof value.message === "string" && Array.from(value.message).length <= 300 &&
    !/[\u0000-\u001f\u007f]/.test(value.message) ? value : null;
}
function runGuestPreparationsValue(value = state?.runGuestPreparations) {
  const empty = {format: "BlockHarborGuestPreparations/1", busy: false, items: []};
  if (!hasRunGuestPreparations() || value === undefined) return empty;
  const bad = () => ({...empty, busy: true, error: true});
  const object = item => item && typeof item === "object" && !Array.isArray(item);
  const keys = (item, names) => object(item) && Object.keys(item).length === names.length && names.every(key => Object.hasOwn(item, key));
  const text = (item, limit, minimum = 0) => typeof item === "string" && Array.from(item).length >= minimum &&
    Array.from(item).length <= limit && !/[\u0000-\u001f\u007f]/.test(item);
  const id = item => typeof item === "string" && /^[a-f0-9]{32}$/.test(item);
  if (!keys(value, ["format", "busy", "items"]) || value.format !== empty.format || typeof value.busy !== "boolean" ||
      !Array.isArray(value.items) || value.items.length > 32) return bad();
  const seen = new Set();
  for (const item of value.items) {
    if (!keys(item, ["operationId", "profileId", "name", "sourceSnapshotId", "runtime", "mode", "stage", "status",
      "canResume", "canCancel", "canLaunch", "allowCatalog", "message"]) || !id(item.operationId) || seen.has(item.operationId) ||
      !id(item.profileId) || !text(item.name, 48, 1) || !item.name.trim() ||
      typeof item.sourceSnapshotId !== "string" || !/^[a-f0-9]{64}$/.test(item.sourceSnapshotId) ||
      !["existing", "copy"].includes(item.mode) || !["reserved", "copying", "preparing", "verifying", "ready", "cancelled"].includes(item.stage) ||
      !["pending", "busy", "cancelling", "blocked", "ready", "cancelled"].includes(item.status) ||
      ![item.canResume, item.canCancel, item.canLaunch, item.allowCatalog].every(flag => typeof flag === "boolean") ||
      item.mode === "existing" && item.allowCatalog || !text(item.message, 300) ||
      !keys(item.runtime, ["minecraft", "loader", "loaderVersion", "installedId"]) || !text(item.runtime.minecraft, 150, 1) ||
      !["vanilla", "fabric", "quilt", "forge", "neoforge"].includes(item.runtime.loader) || !text(item.runtime.installedId, 150, 1) ||
      !(text(item.runtime.loaderVersion, 150, 1) || item.runtime.loader === "vanilla" && item.runtime.loaderVersion === null) ||
      item.canLaunch && (item.status !== "ready" || item.stage !== "ready" || !id(item.profileId)) ||
      item.status === "ready" && (item.stage !== "ready" || item.canResume || item.canCancel) ||
      item.status === "cancelled" && (item.stage !== "cancelled" || item.canResume || item.canCancel || item.canLaunch) ||
      item.status === "cancelling" && item.canResume) return bad();
    seen.add(item.operationId);
  }
  return value;
}
function runGuestPreparationBusy() {
  return runGuestPreparationSubmission || Boolean(pendingRunGuestPreparation);
}
function runGuestPreparationsMarkup(preparations = runGuestPreparationsValue()) {
  if (preparations.error) return '<p class="note" role="status">' + esc(bhAppText("Не удалось прочитать состояние подготовки гостевых сборок.")) + '</p>';
  if (!preparations.items.length) return "";
  const stageLabels = {reserved: "Подготовка ожидает продолжения", copying: "Подготавливаем выбранные файлы", preparing: "Подготавливаем Minecraft",
    verifying: "Проверяем готовую сборку", ready: "Подготовка завершена", cancelled: "Подготовка отменена"};
  const statusLabels = {pending: "Можно продолжить подготовку", busy: "Подготовка выполняется", cancelling: "Отмена не завершена",
    blocked: "Нужна проверка данных", ready: "Выбранные файлы проверены", cancelled: "Подготовка отменена"};
  return '<section class="run-guest-preparations" aria-labelledby="runGuestPreparationsTitle"><h4 id="runGuestPreparationsTitle">' +
    esc(bhAppText("Подготовка гостевых сборок")) + '</h4>' + preparations.items.map(item => {
      const waiting = runGuestPreparationSubmission || Boolean(state.job?.busy && state.job.operationId !== item.operationId);
      const cancelling = state.job?.busy && state.job.operationId === item.operationId && state.job.cancelRequested;
      const ready = item.canLaunch && state.profiles?.some(profile => profile.id === item.profileId);
      const launchDisabled = waiting || preparations.busy || state.job?.busy || selectingBuild || playSubmission || pendingPlayJob ||
        state.preparingProfiles?.includes(item.profileId) || runGuestPreparationBusy();
      return '<article class="run-copy-recovery-item run-guest-preparation" data-run-guest-operation="' + item.operationId + '"><strong>' +
        esc(item.name) + '</strong><p class="run-snapshot-meta">' + esc(runSnapshotRuntime(item)) + '</p><p><strong>' +
        esc(bhAppText(stageLabels[item.stage])) + '</strong> · ' + esc(bhAppText(statusLabels[item.status])) + '</p>' +
        (item.message ? '<p class="note" role="status">' + esc(bhAppText(item.message)) + '</p>' : '') +
        (item.mode === "copy" ? '<p class="note">' + esc(bhAppText(item.allowCatalog ? "Продолжение может получить недостающие моды с Modrinth."
          : "Подготовка использует местные файлы модов.")) + '</p>' : '') +
        (ready ? '<p class="note">' + esc(bhAppText("«Запустить с проверкой» ещё раз сверит выбранный состав перед запуском Minecraft. Обычная кнопка «Играть» сохраняет прежний режим.")) + '</p>' : '') +
        '<div class="actions">' + (item.canResume ? '<button type="button" class="btn" data-run-guest-resume="' + item.operationId + '"' +
          (waiting || preparations.busy || state.job?.busy || runGuestPreparationBusy() ? ' disabled' : '') + '>' + ic("play") + esc(bhAppText("Продолжить")) + '</button>' : '') +
        (item.canCancel ? '<button type="button" class="btn" data-run-guest-cancel="' + item.operationId + '"' + (waiting || cancelling ? ' disabled' : '') + '>' +
          ic("close") + esc(bhAppText(item.status === "cancelling" ? "Завершить отмену" : "Отменить подготовку")) + '</button>' : '') +
        (ready ? '<button type="button" class="btn" data-run-guest-select="' + item.operationId + '"' +
          (launchDisabled || state.active === item.profileId ? ' disabled' : '') + '>' + ic("check") + esc(bhAppText(state.active === item.profileId ? "Сборка выбрана" : "Выбрать сборку")) +
          '</button><button type="button" class="btn main" data-run-guest-play="' + item.operationId + '"' + (launchDisabled ? ' disabled' : '') + '>' +
          ic("play") + esc(bhAppText("Запустить с проверкой")) + '</button>' : '') + '</div></article>';
    }).join("") + '</section>';
}
function updateRunGuestPreparationsState(job) {
  if (!hasRunGuestPreparations()) return;
  if (job && Object.hasOwn(job, "runGuestPreparations")) state.runGuestPreparations = job.runGuestPreparations;
  const preparations = runGuestPreparationsValue();
  const signature = JSON.stringify([preparations, state.active, state.job?.id, state.job?.busy, state.job?.operationId, state.job?.cancelRequested,
    selectingBuild, playSubmission, pendingPlayJob, runGuestPreparationSubmission, pendingRunGuestPreparation?.id,
    state.profiles?.map(profile => profile.id), state.preparingProfiles]);
  if (signature === runGuestPreparationSignature) return;
  runGuestPreparationSignature = signature;
  const host = document.querySelector('[data-run-guest-preparations-root]');
  if (view === "friends" && host) host.innerHTML = runGuestPreparationsMarkup(preparations);
}
async function requestRunGuestPreparation(action, data, ui = {}) {
  if (!hasRunGuestPreparations() || runGuestPreparationBusy() || state.job?.busy || selectingBuild ||
      runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      pendingRunSnapshotCopy || pendingRunSnapshotCandidates) return;
  runGuestPreparationSubmission = true;
  updateRunSnapshotCopyButtons();
  try { return await runJob(action, data, ui); }
  finally { runGuestPreparationSubmission = false; updateRunSnapshotCopyButtons(); }
}
async function resumeRunGuestPreparation(operationId) {
  const value = runGuestPreparationsValue(), item = value.items.find(row => row.operationId === operationId);
  if (value.busy || !item?.canResume) return;
  try { await requestRunGuestPreparation("resumeRunGuestPreparation", {operationId}); }
  catch (error) { notice(error.message || bhAppText("Не удалось продолжить подготовку гостевой сборки."), true); }
}
async function cancelRunGuestPreparation(operationId) {
  const item = runGuestPreparationsValue().items.find(row => row.operationId === operationId);
  if (!hasRunGuestPreparations() || !item?.canCancel || runGuestPreparationSubmission ||
      state.job?.busy && (state.job.operationId !== operationId || state.job.cancelRequested)) return;
  runGuestPreparationSubmission = true;
  updateRunSnapshotCopyButtons();
  const generation = acceptedJobGeneration;
  try {
    const reply = await act("cancelRunGuestPreparation", {operationId});
    if (!reply || Array.isArray(reply) || reply.operationId !== operationId || typeof reply.cancelRequested !== "boolean" ||
        Object.keys(reply).length !== 2 + Number(Object.hasOwn(reply, "job")) + Number(Object.hasOwn(reply, "ok")) ||
        Object.keys(reply).some(key => !["operationId", "job", "cancelRequested", "ok"].includes(key)) ||
        Object.hasOwn(reply, "ok") && reply.ok !== true ||
        Object.hasOwn(reply, "job") && (!reply.cancelRequested || typeof reply.job !== "string" || !/^[a-f0-9]{10}$/.test(reply.job)))
      throw Error(bhAppText("Не удалось отменить подготовку гостевой сборки."));
    if (generation !== acceptedJobGeneration) return;
    if (reply.job) {
      acceptedJobGeneration++;
      lastJob = reply.job;
      pendingRunGuestPreparation = {id: reply.job, operationId};
      window.DownloadProgressUI?.remember(reply.job, "cancelRunGuestPreparation");
    }
    await refresh();
    await tick();
  } catch (error) { notice(error.message || bhAppText("Не удалось отменить подготовку гостевой сборки."), true); }
  finally { runGuestPreparationSubmission = false; updateRunSnapshotCopyButtons(); }
}
async function useRunGuestPreparation(operationId, play = false) {
  const preparations = runGuestPreparationsValue(), item = preparations.items.find(row => row.operationId === operationId);
  if (!item?.canLaunch || preparations.busy || state.job?.busy || runGuestPreparationBusy() || selectingBuild || playSubmission || pendingPlayJob ||
      !state.profiles?.some(profile => profile.id === item.profileId)) return;
  const profileId = item.profileId, snapshotId = item.sourceSnapshotId, navigation = navigationRequest, selected = state.active;
  const intent = ++buildSelectionIntent;
  const current = () => hasRunGuestPreparations() && view === "friends" && navigationRequest === navigation && buildSelectionIntent === intent &&
    !$("#dialog").open && !state.job?.busy && !selectingBuild && !runGuestPreparationsValue().busy &&
    state.active === selected && runGuestPreparationsValue().items.some(row => row.operationId === operationId && row.profileId === profileId &&
      row.sourceSnapshotId === snapshotId && row.canLaunch);
  if (play) return startPlayRequest(profileId, {guestPreparationId: operationId, isCurrent: current});
  selectingBuild = true;
  updatePlayButtons();
  updateRunSnapshotCopyButtons();
  try { await act("select", {id: profileId}); await refresh(); }
  catch (error) { notice(error.message || bhAppText("Не удалось выбрать сборку."), true); }
  finally { selectingBuild = false; updatePlayButtons(); updateRunSnapshotCopyButtons(); }
}
function showRunGuestCopy(searchJob, snapshotId, sourceRow) {
  if (!hasRunGuestPreparations() || state.job?.busy || runGuestPreparationBusy()) return;
  const profile = state.profiles?.find(value => value.id === sourceRow.profile);
  const name = Array.from((profile?.name || bhAppText("Сборка")) + " · " + bhAppText("Копия снимка")).slice(0, 48).join("");
  modal(bhAppText("Подготовка гостевой сборки"), '<form id="runGuestCopyForm" class="stack run-snapshot-copy"><p>' +
    esc(runSnapshotLabel(sourceRow)) + '<br>' + esc(runSnapshotRuntime(sourceRow)) + '</p><label>' + esc(bhAppText("Название сборки")) +
    '<input name="copyName" class="field" maxlength="48" required autocomplete="off" spellcheck="false" value="' + esc(name) + '"></label><p class="note">' + esc(runSnapshotCopyNotice()) +
    '</p><p class="note">' + esc(bhAppText("Будут созданы отдельная сборка и файлы Minecraft. Игра сама не запустится.")) + '</p>' +
    runSnapshotCatalogChoice() + '<div class="dialog-actions"><button type="submit" class="btn main">' + ic("download") +
    esc(bhAppText("Создать и подготовить")) + '</button></div><p data-run-guest-status role="status" aria-live="polite"></p></form>', {contentSized: true});
  const form = $("#runGuestCopyForm"), dialog = $("#dialog"), navigation = navigationRequest;
  const input = form.querySelector('[name="copyName"]'), consent = form.querySelector('[name="allowCatalog"]');
  const submit = form.querySelector('[type="submit"]'), output = form.querySelector('[data-run-guest-status]');
  let accepted = false;
  const current = () => hasRunGuestPreparations() && form.isConnected && dialog.open && $("#runGuestCopyForm") === form &&
    navigationRequest === navigation && view === "friends";
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current() || accepted || submit.disabled || runGuestPreparationBusy()) return;
    const chosenName = input.value.trim(), allowCatalog = consent?.checked === true;
    try {
      if (!chosenName || Array.from(chosenName).length > 48 || /[\u0000-\u001f\u007f]/.test(chosenName))
        throw Error(bhAppText("Укажи название сборки от 1 до 48 символов."));
      if (allowCatalog && !hasRunSnapshotCatalogCopy()) throw Error(bhAppText("Загрузка с Modrinth недоступна. Обнови список запусков."));
      submit.disabled = true; input.disabled = true; if (consent) consent.disabled = true;
      submit.setAttribute("aria-busy", "true");
      await requestRunGuestPreparation("startRunGuestPreparation", {searchJob, snapshotId, mode: "copy", name: chosenName, allowCatalog}, {
        accepted: () => { accepted = true; if (current()) output.textContent = bhAppText("Подготовка сохранена. Её состояние показано во «Друзьях»."); },
      });
    } catch (error) { if (current()) output.textContent = error.message || bhAppText("Не удалось начать подготовку гостевой сборки."); }
    finally {
      if (current()) { submit.disabled = accepted; input.disabled = accepted; if (consent) consent.disabled = accepted; submit.removeAttribute("aria-busy"); }
    }
  });
}
function hasRunSnapshotCopies() {
  return hasRunSnapshots() && state.runSnapshots.preparation === "local-copy-v1";
}
function hasRunSnapshotCatalogCopy() {
  return hasRunSnapshotCopies() && state.runSnapshots.catalogCopy === "modrinth-selected-inputs-v1";
}
function runSnapshotCatalogChoice() {
  return hasRunSnapshotCatalogCopy() ? '<label class="run-snapshot-catalog-choice"><input name="allowCatalog" type="checkbox"><span>' +
    esc(bhAppText("Скачать недостающие моды с Modrinth")) + '<small>' +
    esc(bhAppText("Сначала используются местные файлы. В каталог отправляются только контрольные суммы недостающих модов.")) + '</small></span></label>' : '';
}
let runSharedInputsSubmission = false;
function hasRunSharedInputs() {
  return hasRunSnapshots() && state.runSnapshots.sharedInputs === "explicit-shared-inputs-v1";
}
function hasRunSharedDatapacks() {
  return hasRunSharedInputs() && state.runSnapshots.sharedDatapacks === "explicit-global-datapack-zips-v1";
}
function runSharedDatapackPath(value) {
  if (typeof value !== "string" || Array.from(value).length > 512 ||
      !/^(?:config\/paxi\/datapacks|datapacks)\/[^/]+\.zip$/.test(value)) return false;
  const name = value.split("/").at(-1);
  return Array.from(name).length <= 180 && !name.startsWith(".") && !/[ .]$/.test(name) &&
    !/[<>:"\\|?*\u0000-\u001f\u007f]/.test(name) && !/^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)/i.test(name);
}
function runSharedRawPath(value) {
  return typeof value === "string" && Array.from(value).length <= 512 &&
    /^(config|defaultconfigs|scripts|kubejs)\//.test(value) && !/[\\:\u0000-\u001f\u007f]/.test(value) &&
    value.split("/").every(part => part && part !== "." && part !== "..");
}
function runSharedInputKind(path, datapacks) {
  if (datapacks && runSharedDatapackPath(path)) return "datapack";
  // A legacy selected loose/disabled pack can remain visible as missing, but
  // a v2 inventory cannot offer it as a raw configuration file.
  if (datapacks && /^(?:datapacks|config\/paxi\/datapacks)(?:\/|$)/i.test(path)) return null;
  return runSharedRawPath(path) ? (/^(config|defaultconfigs)\//.test(path) ? "config" : "script") : null;
}
function runSharedInputsValue(value, profileId) {
  const object = item => item && typeof item === "object" && !Array.isArray(item);
  const keys = (item, names) => object(item) && Object.keys(item).length === names.length && names.every(key => Object.hasOwn(item, key));
  const datapacks = value?.format === "BlockHarborSharedInputs/2" && hasRunSharedDatapacks();
  const path = item => runSharedRawPath(item) || datapacks && runSharedDatapackPath(item);
  if (!keys(value, ["format", "profileId", "name", "revision", "selected", "files", "truncated"]) ||
      !(value.format === "BlockHarborSharedInputs/1" || datapacks) || value.profileId !== profileId ||
      !/^[a-f0-9]{32}$/.test(value.profileId) || typeof value.revision !== "string" || !/^[a-f0-9]{64}$/.test(value.revision) ||
      typeof value.name !== "string" || !value.name.trim() || Array.from(value.name).length > 48 || /[\u0000-\u001f\u007f]/.test(value.name) ||
      typeof value.truncated !== "boolean" || !Array.isArray(value.selected) || value.selected.length > 128 ||
      !value.selected.every(path) || new Set(value.selected).size !== value.selected.length ||
      !Array.isArray(value.files) || value.files.length > 512 || value.files.some(file =>
        !keys(file, ["path", "kind", "size"]) || !path(file.path) ||
        !["config", "script", ...(datapacks ? ["datapack"] : [])].includes(file.kind) ||
        file.kind !== runSharedInputKind(file.path, datapacks) ||
        !Number.isInteger(file.size) || file.size < 0 || file.size > (file.kind === "datapack" ? 64 : 4) * 1024 ** 2) ||
      new Set(value.files.map(file => file.path)).size !== value.files.length) return null;
  return value;
}
function runSharedInputsSelection(value, chosen) {
  const available = new Map((value?.files || []).map(file => [file.path, file]));
  let rawBytes = 0, datapackBytes = 0, datapackCount = 0;
  const present = chosen.every(path => available.has(path));
  for (const path of chosen) {
    const file = available.get(path);
    if (file?.kind === "datapack") { datapackBytes += file.size; datapackCount++; }
    else rawBytes += file?.size || 0;
  }
  return {bytes: rawBytes + datapackBytes, rawBytes, datapackBytes, datapackCount,
    valid: present && chosen.length <= 128 && new Set(chosen).size === chosen.length && rawBytes <= 32 * 1024 ** 2 &&
      datapackCount <= 32 && datapackBytes <= 256 * 1024 ** 2};
}
function runSharedInputsMarkup(value) {
  const files = new Map(value.files.map(file => [file.path, file]));
  const selected = new Set(value.selected);
  const paths = [...new Set([...value.selected, ...files.keys()])].sort();
  return (value.truncated ? '<p class="note">' + esc(bhAppText("Показана доступная часть списка. Скрытые и недоступные файлы не выбираются автоматически.")) + '</p>' : '') +
    (paths.length ? '<div class="run-shared-input-choices">' + paths.map(path => {
      const file = files.get(path);
      return '<label class="run-shared-input-choice"><input type="checkbox" data-shared-input-path value="' + esc(path) + '"' +
        (selected.has(path) ? ' checked' : '') + '><span><strong>' + esc(path) + '</strong><small>' +
        esc(file ? bhAppText(file.kind === "datapack" ? "Датапак ZIP" : file.kind === "config" ? "Настройки" : "Скрипт") + ' · ' + fmt(file.size)
          : bhAppText("Файл сейчас недоступен. Сними отметку, чтобы убрать его из выбора.")) + '</small></span></label>';
    }).join("") + '</div>' : '<p class="note">' + esc(bhAppText(value.format === "BlockHarborSharedInputs/2"
      ? "В этой сборке пока нет доступных общих настроек, скриптов или ZIP-датапаков."
      : "В этой сборке пока нет доступных общих настроек или скриптов.")) + '</p>');
}
async function showRunSharedInputs() {
  const profileId = state?.active;
  const profile = state?.profiles?.find(item => item.id === profileId);
  if (!hasRunSharedInputs() || !profile || !/^[a-f0-9]{32}$/.test(profileId) || runSharedInputsSubmission) return;
  if (state.job?.busy) return notice(bhAppText("Дождись завершения текущей операции."), true);
  const navigation = navigationRequest, selection = buildSelectionIntent;
  const datapacks = hasRunSharedDatapacks();
  modal(bhAppText("Общие файлы сборки"), '<form id="runSharedInputsForm" class="stack run-shared-inputs"><strong>' +
    esc(profile.name) + '</strong><p class="note">' +
    esc(bhAppText(datapacks
      ? "Выбери нужные настройки, скрипты и ZIP-датапаки сборки. Архивы сохраняются целиком в снимках и отдельных копиях. Проверь, что в выбранных файлах нет личных данных."
      : "Выбери нужные настройки и скрипты. Они попадут в снимки и отдельные копии сборки. Проверь, что в них нет личных данных.")) + '</p><p class="note">' +
    esc(bhAppText("Моды добавляются автоматически. Выбор общих файлов применяется со следующего запуска; текущие снимки не меняются.")) +
    '</p>' + (datapacks ? '<p class="note">' + esc(bhAppText("Выбор ZIP не устанавливает Paxi и не подтверждает, какие датапаки использует открытый мир.")) + '</p>' : '') +
    '<p class="note">' + esc(bhAppText(datapacks
      ? "До 128 файлов всего. Настройки и скрипты: до 4 МиБ каждый и 32 МиБ вместе. Датапаки: до 32 ZIP, 64 МиБ каждый и 256 МиБ вместе."
      : "До 128 файлов, не более 4 МиБ каждый и 32 МиБ всего.")) +
    '</p><div data-shared-input-list></div><p data-shared-input-count role="status"></p><p data-shared-input-status role="status" aria-live="polite"></p>' +
    '<div class="dialog-actions"><button type="button" class="btn" data-shared-input-reload>' + ic("refresh") +
    esc(bhAppText("Обновить список")) + '</button><button type="submit" class="btn main" disabled>' +
    ic("check") + esc(bhAppText("Сохранить выбор")) + '</button></div></form>', {contentSized: true});
  const form = $("#runSharedInputsForm"), dialog = $("#dialog");
  const list = form.querySelector('[data-shared-input-list]'), output = form.querySelector('[data-shared-input-status]');
  const count = form.querySelector('[data-shared-input-count]'), submit = form.querySelector('[type="submit"]');
  const reload = form.querySelector('[data-shared-input-reload]');
  let value = null, pending = false;
  const current = () => hasRunSharedInputs() && hasRunSharedDatapacks() === datapacks && form.isConnected && dialog.open && $("#runSharedInputsForm") === form &&
    state.active === profileId && state.profiles?.some(item => item.id === profileId) &&
    navigationRequest === navigation && buildSelectionIntent === selection;
  const choices = () => [...form.querySelectorAll('[data-shared-input-path]')];
  const paths = () => choices().filter(input => input.checked).map(input => input.value).sort();
  const sizeText = size => size === 0 ? "0 " + bhAppText("КБ") : fmt(size);
  const controls = () => {
    const chosen = paths(), usage = runSharedInputsSelection(value, chosen);
    count.textContent = value ? bhAppText(value.format === "BlockHarborSharedInputs/2"
      ? "Выбрано файлов: {count} из 128. Настройки и скрипты: {rawSize} из 32 МиБ. Датапаки: {packs} из 32, {packSize} из 256 МиБ."
      : "Выбрано файлов: {count} из 128. Общий объём: {size}.")
      .replace("{count}", String(chosen.length)).replace("{size}", sizeText(usage.bytes))
      .replace("{rawSize}", sizeText(usage.rawBytes)).replace("{packs}", String(usage.datapackCount)).replace("{packSize}", sizeText(usage.datapackBytes)) : "";
    submit.disabled = pending || !value || !usage.valid || !current() || Boolean(state.job?.busy);
    reload.disabled = pending;
    for (const input of choices()) input.disabled = pending;
    if (pending) submit.setAttribute("aria-busy", "true");
    else submit.removeAttribute("aria-busy");
  };
  const load = async () => {
    if (pending || !current()) return;
    pending = true;
    output.textContent = bhAppText("Читаем список общих файлов…");
    controls();
    try {
      const result = await act("getRunSharedInputs", {profileId});
      if (!current()) return;
      const checked = runSharedInputsValue(result, profileId);
      if (!checked) throw Error(bhAppText("Не удалось прочитать список общих файлов."));
      value = checked;
      list.innerHTML = runSharedInputsMarkup(value);
      output.textContent = "";
    } catch (error) {
      if (current()) {
        value = null;
        output.textContent = error.message || bhAppText("Не удалось прочитать список общих файлов.");
      }
    } finally {
      pending = false;
      if (current()) controls();
    }
  };
  reload.addEventListener("click", load);
  form.addEventListener("change", () => { if (!pending && current()) { output.textContent = ""; controls(); } });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current() || pending || runSharedInputsSubmission || !value || submit.disabled || state.job?.busy) return;
    const selected = paths(), revision = value.revision, format = value.format;
    if (!runSharedInputsSelection(value, selected).valid) return;
    pending = true;
    runSharedInputsSubmission = true;
    output.textContent = bhAppText("Сохраняем выбор общих файлов…");
    controls();
    try {
      const result = await act("saveRunSharedInputs", {profileId, revision, paths: selected});
      if (!current()) return;
      const checked = runSharedInputsValue(result, profileId);
      if (!checked || format === "BlockHarborSharedInputs/2" && checked.format !== format ||
          JSON.stringify([...checked.selected].sort()) !== JSON.stringify(selected))
        throw Error(bhAppText("Не удалось подтвердить сохранение выбора. Обнови список."));
      value = checked;
      list.innerHTML = runSharedInputsMarkup(value);
      output.textContent = bhAppText("Выбор сохранён. Он будет использован при следующем запуске этой сборки.");
    } catch (error) {
      if (current()) output.textContent = error.message || bhAppText("Не удалось подтвердить сохранение выбора. Обнови список.");
    } finally {
      pending = false;
      runSharedInputsSubmission = false;
      if (current()) controls();
    }
  });
  await load();
}
function runSnapshotPreparationBusy() {
  return runSnapshotPreparationSubmission || Boolean(pendingRunSnapshotPreparation) || runGuestPreparationBusy();
}
function runSnapshotCandidateRecheckBusy() {
  return runSnapshotCandidateRecheckSubmission || Boolean(pendingRunSnapshotCandidateRecheck);
}
function cancelRunSnapshotCandidateRecheckIntent(jobId) {
  // Cancel is also an explicit refusal to switch builds. Record it before the
  // request finishes, including when a fast worker's acknowledgement is late.
  if (pendingRunSnapshotCandidateRecheck?.id === jobId || runSnapshotCandidateRecheckSubmission) buildSelectionIntent++;
}
function cancelRunSnapshotSearchCopyIntent(jobId) {
  if (pendingRunSnapshotCopy?.operation === "search" && pendingRunSnapshotCopy.id === jobId || runSnapshotSearchCopySubmission)
    buildSelectionIntent++;
}
function runSnapshotPreparationValue(value = state?.runSnapshotPreparation) {
  const empty = {format: "BlockHarborSnapshotPreparation/1", item: null};
  if (!hasRunSnapshotCopies() || value === undefined) return empty;
  const bad = () => ({...empty, error: true});
  const object = item => item && typeof item === "object" && !Array.isArray(item);
  const keys = (item, names) => object(item) && Object.keys(item).length === names.length && names.every(key => Object.hasOwn(item, key));
  const text = (item, limit, minimum = 0) => typeof item === "string" && Array.from(item).length >= minimum &&
    Array.from(item).length <= limit && !/[\u0000-\u001f\u007f]/.test(item);
  if (!keys(value, ["format", "item"]) || value.format !== empty.format) return bad();
  if (value.item === null) return empty;
  const item = value.item;
  if (!keys(item, ["profileId", "name", "snapshotId", "runtime", "canPrepare", "message"]) ||
      typeof item.profileId !== "string" || !/^[a-f0-9]{32}$/.test(item.profileId) ||
      typeof item.snapshotId !== "string" || !/^[a-f0-9]{64}$/.test(item.snapshotId) ||
      !text(item.name, 48, 1) || !item.name.trim() || typeof item.canPrepare !== "boolean" || !text(item.message, 300) ||
      !keys(item.runtime, ["minecraft", "loader", "loaderVersion"]) || !text(item.runtime.minecraft, 150, 1) ||
      !["vanilla", "fabric", "quilt", "forge", "neoforge", "bta", "cleanroom"].includes(item.runtime.loader) ||
      !(text(item.runtime.loaderVersion, 150, 1) || item.runtime.loader === "vanilla" && item.runtime.loaderVersion === null)) return bad();
  // A job poll may still describe the former selection while a user changes
  // the profile selector. It must never put its action onto the new profile.
  return item.profileId === state.active ? value : empty;
}
function runSnapshotPreparationMarkup(preparation = runSnapshotPreparationValue()) {
  if (preparation.error) return '<p class="note" role="status">' + esc(bhAppText("Не удалось прочитать состояние подготовки Minecraft.")) + '</p>';
  const item = preparation.item;
  if (!item) return "";
  const disabled = !item.canPrepare || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
    Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state?.job?.busy);
  return '<section class="run-snapshot-preparation" aria-labelledby="runSnapshotPreparationTitle"><h4 id="runSnapshotPreparationTitle">' +
    esc(bhAppText("Подготовка выбранной копии")) + '</h4><strong>' + esc(item.name) + '</strong><p class="run-snapshot-meta">' +
    esc(runSnapshotRuntime(item)) + '</p>' + (item.message ? '<p class="note">' + esc(bhAppText(item.message)) + '</p>' : '') +
    '<div class="actions"><button type="button" class="btn" data-run-snapshot-prepare="' + item.profileId +
    '" data-snapshot-id="' + item.snapshotId + '"' + (disabled ? ' disabled' : '') + '>' +
    ic("download") + esc(bhAppText("Подготовить Minecraft")) + '</button></div></section>';
}
function updateRunSnapshotPreparationState(job) {
  if (!hasRunSnapshotCopies()) return;
  if (job && Object.hasOwn(job, "runSnapshotPreparation")) state.runSnapshotPreparation = job.runSnapshotPreparation;
  const preparation = runSnapshotPreparationValue(), signature = JSON.stringify(preparation);
  if (signature === runSnapshotPreparationSignature) return;
  runSnapshotPreparationSignature = signature;
  const host = document.querySelector('[data-run-snapshot-preparation-root]');
  if (view === "friends" && host) host.innerHTML = runSnapshotPreparationMarkup(preparation);
}
async function prepareRunSnapshotCopy(profileId, snapshotId) {
  const item = runSnapshotPreparationValue().item;
  if (!item || !item.canPrepare || item.profileId !== profileId || item.snapshotId !== snapshotId ||
      runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      pendingRunSnapshotCopy || pendingRunSnapshotCandidates || state.job?.busy) return;
  runSnapshotPreparationSubmission = true;
  updateRunSnapshotCopyButtons();
  try {
    await runJob("prepareRunSnapshotCopy", {profileId, snapshotId});
  } catch (error) {
    notice(error.message || bhAppText("Не удалось начать подготовку Minecraft."), true);
  } finally {
    runSnapshotPreparationSubmission = false;
    updateRunSnapshotCopyButtons();
  }
}
function finishRunSnapshotPreparation(job) {
  if (pendingRunSnapshotPreparation?.id === job.id) pendingRunSnapshotPreparation = null;
}
function runSnapshotPendingCopies(value = state?.runSnapshotCopies) {
  const empty = {format: "BlockHarborPendingCopies/1", busy: false, items: [], message: ""};
  if (!hasRunSnapshotCopies() || value === undefined) return empty;
  const bad = () => ({...empty, busy: true, message: bhAppText("Не удалось прочитать список незавершённых копий.")});
  const object = item => item && typeof item === "object" && !Array.isArray(item);
  const text = (item, limit, minimum = 0) => typeof item === "string" && Array.from(item).length >= minimum &&
    Array.from(item).length <= limit && !/[\u0000-\u001f\u007f]/.test(item);
  if (!object(value) || value.format !== empty.format || typeof value.busy !== "boolean" ||
      !Array.isArray(value.items) || value.items.length > 32 ||
      Object.keys(value).some(key => !["format", "busy", "items", "message"].includes(key)) ||
      (Object.hasOwn(value, "message") && !text(value.message, 300))) return bad();
  const seen = new Set(), keys = ["id", "name", "snapshotId", "state", "fileCount", "byteCount", "canResume", "canCancel", "message"];
  for (const item of value.items) {
    if (!object(item) || Object.keys(item).length !== keys.length || !keys.every(key => Object.hasOwn(item, key)) ||
        typeof item.id !== "string" || !/^[a-f0-9]{32}$/.test(item.id) || seen.has(item.id) ||
        !text(item.name, 48, 1) || !item.name.trim() || typeof item.snapshotId !== "string" || !/^[a-f0-9]{64}$/.test(item.snapshotId) ||
        !["interrupted", "cancelling", "blocked"].includes(item.state) ||
        !Number.isInteger(item.fileCount) || item.fileCount < 0 || item.fileCount > 4000 ||
        !Number.isInteger(item.byteCount) || item.byteCount < 0 || item.byteCount > 8 * 1024 ** 3 ||
        typeof item.canResume !== "boolean" || typeof item.canCancel !== "boolean" || !text(item.message, 300) ||
        item.state === "cancelling" && item.canResume) return bad();
    seen.add(item.id);
  }
  return {...value, message: value.message || ""};
}
function runSnapshotRecoveryMarkup(pending = runSnapshotPendingCopies()) {
  if (!pending.items.length && !pending.message) return "";
  const disabled = pending.busy || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
    Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state?.job?.busy);
  const states = {interrupted: "Создание прервано", cancelling: "Отмена не завершена", blocked: "Нужна проверка данных"};
  return '<section class="run-copy-recovery" aria-labelledby="runCopyRecoveryTitle"><h4 id="runCopyRecoveryTitle">' +
    esc(bhAppText("Незавершённое создание сборок")) + '</h4>' +
    (hasRunSnapshotCatalogCopy() ? '<p class="note">' + esc(bhAppText("Продолжение сохраняет выбранный при создании режим загрузки с Modrinth.")) + '</p>' : '') +
    (pending.message ? '<p class="note" role="status">' + esc(bhAppText(pending.message)) + '</p>' : '') +
    pending.items.map(item => '<article class="run-copy-recovery-item"><strong>' + esc(item.name) + '</strong>' +
      '<p class="run-snapshot-meta"><span>' + esc(bhAppText(pending.busy ? "Дождись завершения текущей операции." : states[item.state])) + '</span><span>' +
      esc(bhAppText("Выбранных файлов:")) + ' ' + item.fileCount + '</span></p>' +
      (!pending.busy && item.message ? '<p class="note">' + esc(bhAppText(item.message)) + '</p>' : '') +
      '<div class="actions"><button type="button" class="btn" data-run-copy-resume="' + item.id + '"' +
      (disabled || !item.canResume ? ' disabled' : '') + '>' + ic("play") + esc(bhAppText("Продолжить")) + '</button>' +
      '<button type="button" class="btn" data-run-copy-discard="' + item.id + '"' +
      (disabled || !item.canCancel ? ' disabled' : '') + '>' + ic("close") +
      esc(bhAppText(item.state === "cancelling" ? "Завершить отмену" : "Отменить создание")) + '</button></div></article>').join("") + '</section>';
}
function updateRunSnapshotRecoveryState(job) {
  if (!hasRunSnapshotCopies()) return;
  if (job && Object.hasOwn(job, "runSnapshotCopies")) state.runSnapshotCopies = job.runSnapshotCopies;
  const pending = runSnapshotPendingCopies(), signature = JSON.stringify(pending);
  if (signature === runSnapshotRecoverySignature) return;
  runSnapshotRecoverySignature = signature;
  const host = document.querySelector('[data-run-copy-recovery-root]');
  if (view === "friends" && host) host.innerHTML = runSnapshotRecoveryMarkup(pending);
}
async function recoverRunSnapshotCopy(copyId, discard = false) {
  if (!hasRunSnapshotCopies() || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      pendingRunSnapshotCopy || pendingRunSnapshotCandidates || state.job?.busy) return;
  const pending = runSnapshotPendingCopies(), item = pending.items.find(row => row.id === copyId);
  if (pending.busy || !item || !(discard ? item.canCancel : item.canResume)) return;
  runSnapshotCopySubmission = true;
  updateRunSnapshotCopyButtons();
  try {
    await runJob(discard ? "discardRunSnapshotCopy" : "resumeRunSnapshotCopy", {copyId}, {snapshotId: item.snapshotId});
  } catch (error) {
    notice(error.message || bhAppText("Не удалось начать создание сборки."), true);
  } finally {
    runSnapshotCopySubmission = false;
    updateRunSnapshotCopyButtons();
  }
}
function runSnapshotCanCopy(row) {
  return hasRunSnapshotCopies() && row?.capture === "captured-before-start" &&
    typeof row.snapshotId === "string" && /^[a-f0-9]{64}$/.test(row.snapshotId) &&
    row.copy?.available === true && row.copy.reason === null &&
    typeof row.runtime?.minecraft === "string" && row.runtime.minecraft.length > 0 &&
    ["vanilla", "fabric", "quilt", "forge", "neoforge"].includes(row.runtime.loader) &&
    (row.runtime.loader === "vanilla" || typeof row.runtime.loaderVersion === "string" && row.runtime.loaderVersion.length > 0);
}
function runSnapshotCopyReason(row) {
  if (row.copy?.reason === "unsupported-runtime")
    return bhAppText("Для этой версии игры создание копии пока недоступно.");
  if (row.copy?.reason === "missing-loader-version" || row.runtime && row.runtime.loader !== "vanilla" && !row.runtime.loaderVersion)
    return bhAppText("Для копии нужна точная версия загрузчика.");
  if (["invalid-snapshot", "unsupported-policy", "unsupported-coverage", "incomplete-inputs"].includes(row.copy?.reason))
    return bhAppText("Состав снимка неполный или не поддерживается для копирования.");
  return bhAppText("Снимок недоступен. Обнови список запусков.");
}
function runSnapshotCopySourcesText(job) {
  const value = job?.inputSources;
  const catalog = value?.format === "BlockHarborCopyInputs/2";
  const keys = catalog ? ["cacheFiles", "localFiles", "catalogFiles", "existingFiles"] : ["cacheFiles", "localFiles", "existingFiles"];
  if (!hasRunSnapshotCopies() || job?.kind !== "run-snapshot-copy" || job.ok !== true || job.busy !== false || job.cancelled ||
      typeof job.createdProfile !== "string" || !/^[a-f0-9]{32}$/.test(job.createdProfile) ||
      !Number.isInteger(job.fileCount) || job.fileCount < 0 || job.fileCount > 4000 ||
      !value || typeof value !== "object" || Array.isArray(value) || Object.keys(value).length !== keys.length + 1 ||
      (catalog ? !hasRunSnapshotCatalogCopy() : value.format !== "BlockHarborCopyInputs/1") ||
      !keys.every(key => Object.hasOwn(value, key) &&
        Number.isInteger(value[key]) && value[key] >= 0 && value[key] <= 4000) ||
      keys.reduce((sum, key) => sum + value[key], 0) !== job.fileCount) return "";
  return bhAppText(catalog ? "Файлы в этой попытке: из кэша — {cache}; из местных сборок — {local}; из Modrinth — {catalog}; уже готовые — {existing}."
    : "Файлы в этой попытке: из кэша — {cache}; из местных сборок — {local}; уже готовые — {existing}.")
    .replace("{cache}", String(value.cacheFiles)).replace("{local}", String(value.localFiles))
    .replace("{catalog}", String(value.catalogFiles)).replace("{existing}", String(value.existingFiles));
}
function runSnapshotCopyMessage(job, message) {
  const summary = runSnapshotCopySourcesText(job);
  return summary ? message + " " + summary : message;
}
function runSnapshotCopyNotice() {
  return bhAppText("В новую сборку попадут моды и явно выбранные общие файлы. Миры не переносятся. Полная совместимость игры не подтверждена.");
}
function updateRunSnapshotCopyButtons() {
  updateRunGuestPreparationsState();
  for (const button of document.querySelectorAll('[data-run-guest-copy], [data-run-guest-existing]')) {
    button.disabled = button.dataset.runGuestAccepted === "1" || !hasRunGuestPreparations() || selectingBuild ||
      runSnapshotPreparationBusy() || runSnapshotCandidateRecheckBusy() || runSnapshotCopySubmission ||
      runSnapshotCandidatesSubmission || Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state.job?.busy);
  }
  const rows = new Map(runSnapshotRows().map(row => [row.runId, row]));
  for (const button of document.querySelectorAll('[data-run-snapshot-copy]')) {
    const row = rows.get(button.dataset.runSnapshotCopy);
    button.disabled = runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission || Boolean(pendingRunSnapshotCopy) || Boolean(state?.job?.busy) ||
      !runSnapshotCanCopy(row) || row.snapshotId !== button.dataset.snapshotId;
  }
  for (const button of document.querySelectorAll('[data-run-candidates]')) {
    const row = rows.get(button.dataset.runCandidates);
    button.disabled = runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCandidatesSubmission || runSnapshotCopySubmission || Boolean(pendingRunSnapshotCandidates) ||
      Boolean(pendingRunSnapshotCopy) || Boolean(state?.job?.busy) || !hasRunSnapshotCandidates() ||
      !runSnapshotCanCopy(row) || row.snapshotId !== button.dataset.snapshotId;
  }
  const pending = runSnapshotPendingCopies(), copies = new Map(pending.items.map(item => [item.id, item]));
  for (const button of document.querySelectorAll('[data-run-copy-resume], [data-run-copy-discard]')) {
    const discard = Boolean(button.dataset.runCopyDiscard), item = copies.get(discard ? button.dataset.runCopyDiscard : button.dataset.runCopyResume);
    button.disabled = pending.busy || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state?.job?.busy) ||
      !item || !(discard ? item.canCancel : item.canResume);
  }
  const preparation = runSnapshotPreparationValue().item;
  for (const button of document.querySelectorAll('[data-run-snapshot-prepare]')) {
    button.disabled = runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state?.job?.busy) ||
      !preparation?.canPrepare || preparation.profileId !== button.dataset.runSnapshotPrepare || preparation.snapshotId !== button.dataset.snapshotId;
  }
  for (const button of document.querySelectorAll('[data-run-candidate-select]')) {
    button.disabled = !hasRunSnapshotCandidateSelection() || selectingBuild || runSnapshotCandidateRecheckBusy() ||
      runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state?.job?.busy);
  }
  for (const button of document.querySelectorAll('[data-run-search-copy]')) {
    button.disabled = !hasRunSnapshotCandidateCopy() || selectingBuild || runSnapshotCandidateRecheckBusy() ||
      runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
      Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates) || Boolean(state?.job?.busy);
  }
}
function runSnapshotNotice() {
  if (state?.runSnapshots?.worldObservation === "neoforge-local-world-v5")
    return bhAppText("Результат проверки относится к текущему локальному запуску. Передача файлов и совместимость для игры с друзьями пока не подтверждены.");
  return bhAppText("Здесь показаны запуски на этом компьютере. Совпадение выбранных файлов не подтверждает совместимость мира и работающей игры или возможность подключения друзей.");
}
function runSnapshotsPanel() {
  if (!hasRunSnapshots()) return "";
  const rows = runSnapshotRows();
  const cards = rows.map(row => {
    const label = row.capture === "captured-before-start" ? bhAppText("Зафиксировано перед запуском")
      : row.capture === "preparing" ? bhAppText("Подготовка…") : bhAppText("Снимок недоступен");
    const count = row.capture === "captured-before-start" && Number.isInteger(row.fileCount) && row.fileCount >= 0 && row.fileCount <= 4000
      ? '<span>' + esc(bhAppText("Выбранных файлов:")) + " " + row.fileCount + '</span>' : "";
    const canCopy = runSnapshotCanCopy(row), reasonId = "runSnapshotCopyReason-" + row.runId;
    const copy = hasRunSnapshotCopies() ? '<div class="run-snapshot-copy-actions"><button type="button" class="btn" data-run-snapshot-copy="' +
      row.runId + '" data-snapshot-id="' + (canCopy ? row.snapshotId : '') + '"' +
      (canCopy ? '' : ' aria-describedby="' + reasonId + '"') +
      (!canCopy || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission || pendingRunSnapshotCopy || state.job?.busy ? ' disabled' : '') + '>' +
      ic("copy") + esc(bhAppText("Создать отдельную сборку")) + '</button>' +
      (hasRunSnapshotCandidates() ? '<button type="button" class="btn" data-run-candidates="' + row.runId +
        '" data-snapshot-id="' + (canCopy ? row.snapshotId : '') + '"' +
        (!canCopy || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCandidatesSubmission || runSnapshotCopySubmission || pendingRunSnapshotCandidates ||
          pendingRunSnapshotCopy || state.job?.busy ? ' disabled' : '') + '>' + ic("search") +
        esc(bhAppText("Найти среди моих сборок")) + '</button>' : '') +
      (canCopy ? '' : '<p class="note" id="' + reasonId + '">' + esc(runSnapshotCopyReason(row)) + '</p>') + '</div>' : '';
    return '<li class="run-snapshot-card"><strong>' + esc(runSnapshotLabel(row)) + '</strong><p>' +
      esc(runSnapshotRuntime(row)) + '</p><div class="run-snapshot-meta"><span>' + esc(label) + '</span>' + count + '</div>' +
      runSnapshotExecution(row) + runWorldObservationMarkup(row) + copy + '</li>';
  }).join("");
  return '<section class="panel run-snapshots" aria-labelledby="runSnapshotsTitle"><div class="run-snapshot-heading"><div>' +
    '<h3 id="runSnapshotsTitle">' + esc(bhAppText("Проверка состава запуска")) + '</h3><span class="run-snapshot-badge">Development</span></div>' +
    '<div class="actions">' + btn("refreshRunSnapshots", esc(bhAppText("Обновить")), "refresh") +
    '<button type="button" class="btn" data-act="compareRunSnapshotsUI"' + (capturedRunSnapshots().length < 2 ? ' disabled' : '') + '>' +
    ic("layers") + esc(bhAppText("Сравнить запуски")) + '</button>' +
    (hasRunSharedInputs() && state.profiles?.some(profile => profile.id === state.active) ?
      '<button type="button" class="btn" data-act="runSharedInputsUI"' + (state.job?.busy ? ' disabled' : '') + '>' +
      ic("folder") + esc(bhAppText("Общие файлы сборки")) + '</button>' : '') + '</div></div>' +
    '<div data-run-snapshot-preparation-root>' + runSnapshotPreparationMarkup() + '</div>' +
    '<div data-run-guest-preparations-root>' + runGuestPreparationsMarkup() + '</div>' +
    '<div data-run-copy-recovery-root>' + runSnapshotRecoveryMarkup() + '</div>' +
    (cards ? '<ul class="run-snapshot-list">' + cards + '</ul>' : '<p class="run-snapshot-empty">' +
      esc(bhAppText("Запусти Minecraft в Development, чтобы проверить состав запуска.")) + '</p>') +
    '<p class="note">' + esc(runSnapshotNotice()) + (rows.length && state?.runSnapshots?.worldObservation !== "neoforge-local-world-v5" ? ' ' +
      esc(bhAppText("Настройки и мир игры пока не закреплены.")) : '') + '</p></section>';
}

function showRunSnapshotCopy(runId, snapshotId) {
  if (!hasRunSnapshotCopies() || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission || pendingRunSnapshotCopy) return;
  const row = runSnapshotRows().find(value => value.runId === runId);
  if (!runSnapshotCanCopy(row) || row.snapshotId !== snapshotId)
    return notice(bhAppText("Запуск или его снимок изменился. Обнови список запусков."), true);
  if (state.job?.busy) return notice(bhAppText("Дождись завершения текущей операции."), true);
  const profile = state.profiles?.find(value => value.id === row.profile);
  const defaultName = Array.from((profile?.name || bhAppText("Сборка")) + " · " + bhAppText("Копия снимка")).slice(0, 48).join("");
  modal(bhAppText("Создать отдельную сборку"), '<form id="runSnapshotCopyForm" class="stack run-snapshot-copy"><p class="run-snapshot-copy-source">' +
    esc(runSnapshotLabel(row)) + '<br>' + esc(runSnapshotRuntime(row)) + '</p><label>' + esc(bhAppText("Название сборки")) +
    '<input name="copyName" class="field" maxlength="48" required autocomplete="off" spellcheck="false" value="' + esc(defaultName) + '"></label><p class="note">' +
    esc(runSnapshotCopyNotice()) + '</p>' + runSnapshotCatalogChoice() + '<div class="dialog-actions"><button type="submit" class="btn main">' +
    ic("copy") + esc(bhAppText("Создать сборку")) + '</button></div><p data-run-snapshot-copy-status role="status" aria-live="polite" hidden></p></form>',
    {contentSized: true});
  const form = $("#runSnapshotCopyForm"), dialog = $("#dialog");
  const input = form.querySelector('[name="copyName"]'), submit = form.querySelector('[type="submit"]');
  const catalogChoice = form.querySelector('[name="allowCatalog"]');
  const output = form.querySelector('[data-run-snapshot-copy-status]');
  const current = () => hasRunSnapshotCopies() && form.isConnected && dialog.open && $("#runSnapshotCopyForm") === form;
  const sameCapture = () => {
    const latest = runSnapshotRows().find(value => value.runId === runId);
    return runSnapshotCanCopy(latest) && latest.snapshotId === snapshotId;
  };
  form.addEventListener("input", () => {
    if (runSnapshotCopySubmission) return;
    output.hidden = true;
    output.textContent = "";
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission || pendingRunSnapshotCopy || submit.disabled || !current()) return;
    output.hidden = true;
    output.textContent = "";
    const name = input.value.trim(), navigation = navigationRequest;
    const allowCatalog = catalogChoice?.checked === true;
    try {
      if (!sameCapture()) throw Error(bhAppText("Запуск или его снимок изменился. Обнови список запусков."));
      if (state.job?.busy) throw Error(bhAppText("Дождись завершения текущей операции."));
      if (allowCatalog && !hasRunSnapshotCatalogCopy()) throw Error(bhAppText("Загрузка с Modrinth недоступна. Обнови список запусков."));
      if (!name || Array.from(name).length > 48 || /[\u0000-\u001f\u007f]/.test(name))
        throw Error(bhAppText("Укажи название сборки от 1 до 48 символов."));
      runSnapshotCopySubmission = true;
      input.disabled = true;
      if (catalogChoice) catalogChoice.disabled = true;
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
      updateRunSnapshotCopyButtons();
      await runJob("createRunSnapshotCopy", {runId, snapshotId, name, ...(allowCatalog ? {allowCatalog: true} : {})}, {
        origin: form, navigation, isCurrent: () => current() && sameCapture() && navigation === navigationRequest && input.value.trim() === name &&
          (catalogChoice?.checked === true) === allowCatalog && (!allowCatalog || hasRunSnapshotCatalogCopy()),
      });
    } catch (error) {
      if (current()) {
        output.textContent = error.message || bhAppText("Не удалось начать создание сборки.");
        output.hidden = false;
      }
    } finally {
      runSnapshotCopySubmission = false;
      updateRunSnapshotCopyButtons();
      if (current()) {
        input.disabled = false;
        if (catalogChoice) catalogChoice.disabled = false;
        submit.disabled = false;
        submit.removeAttribute("aria-busy");
      }
    }
  });
}

async function finishRunSnapshotCopy(job) {
  if (pendingRunSnapshotCopy?.id !== job.id) return;
  const target = pendingRunSnapshotCopy;
  if (target.operation === "search") {
    if (target.finishing) return;
    target.finishing = true;
    try {
      if (state.job?.id === job.id && !state.job.busy) {
        // Copy publication has finished. Its cancellation UI must disappear
        // before the separate, ordinary profile selection request starts.
        window.DownloadProgressUI?.observe(job);
        await target.finish(job, target);
      }
      if (pendingRunSnapshotCopy === target) pendingRunSnapshotCopy = null;
    } finally {
      // Preserve a selected flag when only the following state refresh fails.
      target.finishing = false;
      updateRunSnapshotCopyButtons();
    }
    return;
  }
  pendingRunSnapshotCopy = null;
  if (hasRunSnapshotCopies() && job.ok && !job.cancelled && job.kind === "run-snapshot-copy" && job.sourceSnapshotId === target.snapshotId &&
      target.follow && target.navigation === navigationRequest && view === "friends" && !$("#dialog").open &&
      state.job?.id === job.id && !state.job.busy &&
      typeof job.createdProfile === "string" && /^[a-f0-9]{32}$/.test(job.createdProfile) &&
      state.profiles?.some(profile => profile.id === job.createdProfile)) {
    navigate("builds");
    document.querySelector('[data-pick="' + job.createdProfile + '"]')?.focus({preventScroll: true});
  }
}
function hasRunSnapshotCandidates() {
  return hasRunSnapshotCopies() && state.runSnapshots.candidates === "local-profiles-v1";
}
function hasRunSnapshotCandidateSelection() {
  return hasRunSnapshotCandidates() && state.runSnapshots.candidateSelection === "rechecked-local-v1";
}
function hasRunSnapshotCandidateCopy() {
  return hasRunSnapshotCandidates() && state.runSnapshots.candidateCopy === "search-bound-local-v1";
}
function showRunSnapshotSearchCopy(searchJob, snapshotId, sourceRow) {
  if (!hasRunSnapshotCandidateCopy() || typeof searchJob !== "string" || typeof snapshotId !== "string" ||
      !/^[a-f0-9]{10}$/.test(searchJob) || !/^[a-f0-9]{64}$/.test(snapshotId) ||
      selectingBuild || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCopySubmission ||
      runSnapshotCandidatesSubmission || pendingRunSnapshotCopy || pendingRunSnapshotCandidates || state.job?.busy) return;
  const profile = state.profiles?.find(value => value.id === sourceRow.profile);
  const defaultName = Array.from((profile?.name || bhAppText("Сборка")) + " · " + bhAppText("Копия снимка")).slice(0, 48).join("");
  modal(bhAppText("Создать отдельную сборку"), '<form id="runSnapshotSearchCopyForm" class="stack run-snapshot-copy"><p class="run-snapshot-copy-source">' +
    esc(runSnapshotLabel(sourceRow)) + '<br>' + esc(runSnapshotRuntime(sourceRow)) + '</p><label>' + esc(bhAppText("Название сборки")) +
    '<input name="copyName" class="field" maxlength="48" required autocomplete="off" spellcheck="false" value="' + esc(defaultName) + '"></label><p class="note">' +
    esc(runSnapshotCopyNotice()) + '</p>' + runSnapshotCatalogChoice() + '<div class="dialog-actions"><button type="submit" class="btn main">' +
    ic("copy") + esc(bhAppText("Создать сборку")) + '</button></div><p data-run-search-copy-status role="status" aria-live="polite" hidden></p></form>',
    {contentSized: true});
  const form = $("#runSnapshotSearchCopyForm"), dialog = $("#dialog"), navigation = navigationRequest;
  const input = form.querySelector('[name="copyName"]'), submit = form.querySelector('[type="submit"]');
  const catalogChoice = form.querySelector('[name="allowCatalog"]');
  const output = form.querySelector('[data-run-search-copy-status]');
  let accepted = false;
  const current = () => hasRunSnapshotCandidateCopy() && form.isConnected && dialog.open &&
    $("#runSnapshotSearchCopyForm") === form && navigation === navigationRequest && view === "friends";
  const message = text => { if (current()) { output.textContent = text; output.hidden = false; } };
  form.addEventListener("input", () => {
    if (runSnapshotCopySubmission || accepted) return;
    output.hidden = true;
    output.textContent = "";
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current() || accepted || submit.disabled || selectingBuild || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() ||
        runSnapshotCopySubmission || runSnapshotCandidatesSubmission || pendingRunSnapshotCopy || pendingRunSnapshotCandidates) return;
    const name = input.value.trim(), selected = state.active, intent = ++buildSelectionIntent;
    const allowCatalog = catalogChoice?.checked === true;
    const sameCatalogIntent = () => (catalogChoice?.checked === true) === allowCatalog && (!allowCatalog || hasRunSnapshotCatalogCopy());
    const followsIntent = () => current() && buildSelectionIntent === intent && state.active === selected && !selectingBuild &&
      input.value.trim() === name && sameCatalogIntent();
    const finish = async (job, pending) => {
      if (!current()) return;
      if (!job || job.id !== pending.id || job.kind !== "run-snapshot-copy" || job.copyOperation !== "search" || job.busy !== false ||
          job.sourceSnapshotId !== snapshotId || job.searchJob !== searchJob || job.copyId !== pending.copyId) {
        message(bhAppText("Создание по этому поиску уже запрошено. Проверь сборки и незавершённые копии."));
        return;
      }
      if (job.ok !== true || job.cancelled) {
        message(typeof job.message === "string" && job.message.length <= 2048 ? job.message : bhAppText("Не удалось начать создание сборки."));
        return;
      }
      if (job.createdProfile !== pending.copyId || !Number.isInteger(job.fileCount) || job.fileCount < 0 || job.fileCount > 4000 ||
          !Number.isSafeInteger(job.byteCount) || job.byteCount < 0 || job.byteCount > 8 * 1024 ** 3) {
        message(bhAppText("Не удалось прочитать результат создания сборки."));
        return;
      }
      if (!pending.follow || job.cancelRequested || !hasRunSnapshotCandidateCopy() || !sameCatalogIntent() || buildSelectionIntent !== intent || selectingBuild ||
          state.active !== selected && !(pending.selected && state.active === pending.copyId) ||
          !state.profiles?.some(profile => profile.id === pending.copyId)) {
        message(runSnapshotCopyMessage(job, bhAppText("Сборка создана. Текущий выбор сборки сохранён.")));
        return;
      }
      selectingBuild = true;
      updatePlayButtons();
      updateRunSnapshotCopyButtons();
      try {
        if (!pending.selected) {
          try { await act("select", {id: pending.copyId}); }
          catch (error) { message(error.message || bhAppText("Не удалось выбрать сборку.")); return; }
          pending.selected = true;
        }
        await refresh();
        if (current() && buildSelectionIntent === intent)
          message(runSnapshotCopyMessage(job, bhAppText(state.active === pending.copyId ? "Сборка создана и выбрана. Запусти её кнопкой «Играть»."
            : "Сборка создана. Текущий выбор сборки сохранён.")));
      } finally {
        selectingBuild = false;
        updatePlayButtons();
      }
    };
    try {
      if (state.job?.busy) throw Error(bhAppText("Дождись завершения текущей операции."));
      if (allowCatalog && !hasRunSnapshotCatalogCopy()) throw Error(bhAppText("Загрузка с Modrinth недоступна. Обнови список запусков."));
      if (!name || Array.from(name).length > 48 || /[\u0000-\u001f\u007f]/.test(name))
        throw Error(bhAppText("Укажи название сборки от 1 до 48 символов."));
      runSnapshotCopySubmission = true;
      runSnapshotSearchCopySubmission = true;
      input.disabled = true;
      if (catalogChoice) catalogChoice.disabled = true;
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
      message(bhAppText("Создаём отдельную сборку из сохранённых файлов…"));
      updateRunSnapshotCopyButtons();
      await runJob("createRunSnapshotSearchCopy", {searchJob, snapshotId, name, ...(allowCatalog ? {allowCatalog: true} : {})}, {
        origin: form, navigation, isCurrent: followsIntent, finish,
        accepted: () => { accepted = true; },
        replayed: async () => {
          message(bhAppText("Создание по этому поиску уже запрошено. Проверь сборки и незавершённые копии."));
          if (current()) await refresh();
        },
      });
    } catch (error) { message(error.message || bhAppText("Не удалось начать создание сборки.")); }
    finally {
      runSnapshotCopySubmission = false;
      runSnapshotSearchCopySubmission = false;
      if (current()) {
        input.disabled = accepted;
        if (catalogChoice) catalogChoice.disabled = accepted;
        submit.disabled = accepted;
        submit.removeAttribute("aria-busy");
      }
      updateRunSnapshotCopyButtons();
    }
  });
}
function runSnapshotCandidatesNotice() {
  return bhAppText("Проверяются текущие выбранные файлы местных сборок. Результат относится к моменту проверки; полная совместимость игры и мира не подтверждена.");
}
function runSnapshotCandidatesMarkup(report, snapshotId, searchJob = "", guestPreparation = null, remote = false) {
  const bad = () => { throw Error(bhAppText("Не удалось прочитать результат поиска сборок.")); };
  const object = value => value && typeof value === "object" && !Array.isArray(value);
  const keys = (value, names) => object(value) && Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));
  const bounded = (value, maximum) => typeof value === "string" && Array.from(value).length <= maximum && !/[\u0000-\u001f\u007f]/.test(value);
  const fields = ["minecraft", "loader", "loaderVersion", "installedId"];
  if (!keys(report, ["format", "sourceSnapshotId", "inspection", "scope", "compatibility", "shareable", "complete", "profileCount", "rows"]) ||
      report.format !== "BlockHarborLocalCandidates/1" || report.sourceSnapshotId !== snapshotId ||
      !/^[a-f0-9]{64}$/.test(snapshotId) || report.inspection !== "current-profile" || report.scope !== "selected-inputs" ||
      report.compatibility !== "unconfirmed" || report.shareable !== false || report.complete !== false ||
      !Number.isInteger(report.profileCount) || report.profileCount < 0 || report.profileCount > 512 ||
      !Array.isArray(report.rows) || report.rows.length !== report.profileCount) bad();
  if (searchJob !== "" && (typeof searchJob !== "string" || !/^[a-f0-9]{10}$/.test(searchJob))) bad();
  const canSelect = !remote && hasRunSnapshotCandidateSelection() && searchJob !== "";
  const canGuest = Boolean(searchJob && runGuestPreparationCapability(guestPreparation)?.available);
  const ids = new Set(), categories = ["missing", "extra", "changed"];
  const captions = {missing: bhAppText("Недостающих файлов"), extra: bhAppText("Лишних файлов"), changed: bhAppText("Изменённых файлов")};
  const runtimeLabels = {minecraft: "Minecraft", loader: bhAppText("Загрузчик"),
    loaderVersion: bhAppText("Версия загрузчика"), installedId: bhAppText("Установленная версия")};
  const reasonText = row => {
    if (row.reasons.includes("profile-busy")) return bhAppText("Сборка занята игрой или подготовкой. Повтори поиск после их завершения.");
    if (row.reasons.includes("inputs-changed")) return bhAppText("Файлы сборки изменились во время проверки. Повтори поиск.");
    if (row.reasons.includes("selected-input-unavailable")) return bhAppText("Выбранные общие файлы недоступны для проверки.");
    if (row.reasons.includes("installation-unconfirmed")) return bhAppText("Точная установленная версия ещё не подтверждена.");
    if (row.reasons.includes("config-unavailable")) return bhAppText("Выбранные общие настройки недоступны для проверки.");
    return bhAppText("Не все файлы или сведения о версии загрузчика доступны для проверки.");
  };
  const rows = report.rows.map(row => {
    if (!keys(row, ["profileId", "name", "runtime", "compositionMatch", "counts", "differences", "detailsTruncated", "runtimeDifferences", "reasons"]) ||
        typeof row.profileId !== "string" || !/^[a-f0-9]{32}$/.test(row.profileId) || ids.has(row.profileId) ||
        !bounded(row.name, 48) || !row.name.trim() ||
        !["exact", "different", "unknown", "unavailable"].includes(row.compositionMatch) ||
        !keys(row.differences, categories) || typeof row.detailsTruncated !== "boolean" ||
        !Array.isArray(row.runtimeDifferences) || row.runtimeDifferences.length > 4 ||
        row.runtimeDifferences.some(field => !fields.includes(field)) || new Set(row.runtimeDifferences).size !== row.runtimeDifferences.length ||
        !Array.isArray(row.reasons) || row.reasons.length > 160 || row.reasons.some(reason => !bounded(reason, 160))) bad();
    ids.add(row.profileId);
    if (row.runtime !== null && (!keys(row.runtime, fields) || !bounded(row.runtime.minecraft, 150) || !row.runtime.minecraft ||
        !bounded(row.runtime.loader, 64) || !Object.hasOwn(loaders, row.runtime.loader) ||
        ![row.runtime.loaderVersion, row.runtime.installedId].every(value => value === null || bounded(value, 150) && value.length))) bad();
    if (row.counts !== null && (!keys(row.counts, categories) || categories.some(key =>
      !Number.isInteger(row.counts[key]) || row.counts[key] < 0 || row.counts[key] > 4000))) bad();
    for (const key of categories) {
      const paths = row.differences[key];
      if (!Array.isArray(paths) || paths.length > 8 || paths.length > (row.counts?.[key] ?? 0) || paths.some(path =>
        !bounded(path, 512) || !(/^(mods|config|defaultconfigs|scripts|kubejs)\//.test(path) ||
          hasRunSharedDatapacks() && runSharedDatapackPath(path)) || /[\\:]/.test(path) ||
        path.split("/").some(part => !part || part === "." || part === ".."))) bad();
      if (!row.detailsTruncated && paths.length !== (row.counts?.[key] ?? 0)) bad();
    }
    if (row.compositionMatch === "exact" && (!row.counts || !row.runtime?.installedId ||
        row.runtime.loader !== "vanilla" && !row.runtime.loaderVersion ||
        categories.some(key => row.counts[key]) || row.runtimeDifferences.length || row.reasons.length || row.detailsTruncated)) bad();
    if (row.compositionMatch === "unavailable" && (row.counts !== null || !row.reasons.length)) bad();
    const title = row.compositionMatch === "exact" ? bhAppText("Выбранные файлы совпадают")
      : row.compositionMatch === "different" ? bhAppText("Состав отличается")
        : row.compositionMatch === "unknown" ? bhAppText("Сравнение неполное") : bhAppText("Не удалось проверить");
    const counts = row.counts ? '<dl class="run-snapshot-counts">' + categories.map(key =>
      '<div><dt>' + esc(captions[key]) + '</dt><dd>' + row.counts[key] + '</dd></div>').join("") + '</dl>' : '';
    const details = categories.filter(key => row.differences[key].length).map(key =>
      '<div><h4>' + esc(captions[key]) + '</h4><ul>' + row.differences[key].map(path => '<li>' + esc(path) + '</li>').join("") + '</ul></div>').join("");
    return '<li class="run-candidate" data-composition="' + row.compositionMatch + '"><header><h3>' + esc(row.name) +
      '</h3><span class="run-candidate-status">' + esc(title) + '</span></header>' +
      (row.runtime ? '<p class="note">' + esc(runSnapshotRuntime(row)) + '</p>' : '') + counts +
      (row.runtimeDifferences.length ? '<p>' + esc(bhAppText("Отличаются сведения о версии:")) + ' ' +
        row.runtimeDifferences.map(field => esc(runtimeLabels[field])).join(", ") + '</p>' : '') +
      (row.reasons.some(reason => reason.includes(":")) || ["unknown", "unavailable"].includes(row.compositionMatch) ||
        row.reasons.some(reason => ["installation-unconfirmed", "config-unavailable", "selected-input-unavailable", "inputs-changed"].includes(reason))
        ? '<p class="note">' + esc(reasonText(row)) + '</p>' : '') +
      (details ? '<details class="run-candidate-details"><summary>' + esc(bhAppText("Показать различия файлов")) +
        '</summary>' + details + (row.detailsTruncated ? '<p class="note">' + esc(bhAppText("Показана часть имён. Числа учитывают все найденные различия.")) + '</p>' : '') + '</details>'
        : row.detailsTruncated ? '<p class="note">' + esc(bhAppText("Показана часть имён. Числа учитывают все найденные различия.")) + '</p>' : '') +
      ((canSelect || canGuest) && row.compositionMatch === "exact" ? '<div class="actions run-candidate-actions"><button type="button" class="btn" ' +
        (canGuest ? remote ? 'data-room-prepare-existing' : 'data-run-guest-existing' : 'data-run-candidate-select') + '="' +
        row.profileId + '" data-search-job="' + searchJob + '" data-snapshot-id="' + snapshotId + '">' + ic("check") +
        esc(bhAppText(canGuest ? "Подготовить к запуску" : "Проверить и выбрать")) + '</button></div>' : '') + '</li>';
  }).join("");
  const matches = report.rows.filter(row => row.compositionMatch === "exact").length;
  return '<div class="run-candidates-summary"><span>' + esc(bhAppText("Проверено сборок:")) + ' <strong>' + report.profileCount +
    '</strong></span><span>' + esc(bhAppText("Совпадений выбранных файлов:")) + ' <strong>' + matches + '</strong></span></div>' +
    (!matches && searchJob && ((!remote && hasRunSnapshotCandidateCopy()) || canGuest) ? '<div class="actions run-candidate-actions"><button type="button" class="btn" ' +
      (canGuest ? remote ? 'data-room-prepare-copy' : 'data-run-guest-copy' : 'data-run-search-copy') + '="1" data-search-job="' +
      searchJob + '" data-snapshot-id="' + snapshotId + '">' + ic("copy") + esc(bhAppText(canGuest ? "Создать и подготовить" : "Создать отдельную сборку")) + '</button></div>' : '') +
    (runGuestPreparationCapability(guestPreparation)?.message ? '<p class="note">' + esc(bhAppText(guestPreparation.message)) + '</p>' : '') +
    (rows ? '<ul class="run-candidate-list">' + rows + '</ul>' : '<p>' + esc(bhAppText("Местных сборок пока нет.")) + '</p>');
}
function runSnapshotCandidateRecheckValue(job, pending) {
  const bad = () => { throw Error(bhAppText("Не удалось прочитать результат проверки выбранной сборки.")); };
  const object = value => value && typeof value === "object" && !Array.isArray(value);
  const keys = (value, names) => object(value) && Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));
  const text = (value, maximum) => typeof value === "string" && Array.from(value).length > 0 &&
    Array.from(value).length <= maximum && !/[\u0000-\u001f\u007f]/.test(value);
  const value = job?.candidateRecheck;
  if (!job || job.id !== pending.id || job.kind !== "run-snapshot-candidate-recheck" || job.busy !== false ||
      job.ok !== true || job.cancelled || job.cancelRequested || job.sourceSnapshotId !== pending.snapshotId ||
      job.profileId !== pending.profileId || job.searchJob !== pending.searchJob ||
      !keys(value, ["format", "sourceSnapshotId", "profileId", "name", "runtime", "compositionMatch", "scope", "compatibility", "shareable", "complete"]) ||
      value.format !== "BlockHarborCandidateRecheck/1" || value.sourceSnapshotId !== pending.snapshotId || value.profileId !== pending.profileId ||
      !text(value.name, 48) || !value.name.trim() || value.compositionMatch !== "exact" || value.scope !== "selected-inputs" ||
      value.compatibility !== "unconfirmed" || value.shareable !== false || value.complete !== false ||
      !keys(value.runtime, ["minecraft", "loader", "loaderVersion", "installedId"]) || !text(value.runtime.minecraft, 150) ||
      !["vanilla", "fabric", "quilt", "forge", "neoforge"].includes(value.runtime.loader) || !text(value.runtime.installedId, 150) ||
      !(text(value.runtime.loaderVersion, 150) || value.runtime.loader === "vanilla" && value.runtime.loaderVersion === null)) bad();
  return value;
}
function showRunSnapshotCandidates(runId, snapshotId) {
  if (!hasRunSnapshotCandidates() || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCandidatesSubmission || pendingRunSnapshotCandidates || runSnapshotCopySubmission || pendingRunSnapshotCopy) return;
  const row = runSnapshotRows().find(value => value.runId === runId);
  if (!runSnapshotCanCopy(row) || row.snapshotId !== snapshotId)
    return notice(bhAppText("Запуск или его снимок изменился. Обнови список запусков."), true);
  if (state.job?.busy) return notice(bhAppText("Дождись завершения текущей операции."), true);
  modal(bhAppText("Местные сборки"), '<form id="runSnapshotCandidatesForm" class="stack run-candidates"><p class="run-snapshot-copy-source">' +
    esc(runSnapshotLabel(row)) + '<br>' + esc(runSnapshotRuntime(row)) + '</p><p class="note">' + esc(runSnapshotCandidatesNotice()) +
    '</p><div class="dialog-actions"><button type="submit" class="btn">' + ic("refresh") + esc(bhAppText("Повторить поиск")) +
    '</button></div><p data-run-candidates-status role="status" aria-live="polite"></p><section data-run-candidates-results hidden></section></form>',
    {size: "large", contentSized: true});
  const form = $("#runSnapshotCandidatesForm"), dialog = $("#dialog");
  const submit = form.querySelector('[type="submit"]'), status = form.querySelector('[data-run-candidates-status]');
  const output = form.querySelector('[data-run-candidates-results]'), navigation = navigationRequest;
  let searchResult = null;
  const current = () => hasRunSnapshotCandidates() && form.isConnected && dialog.open &&
    $("#runSnapshotCandidatesForm") === form && navigation === navigationRequest && view === "friends";
  const sameCapture = () => {
    const latest = runSnapshotRows().find(value => value.runId === runId);
    return runSnapshotCanCopy(latest) && latest.snapshotId === snapshotId;
  };
  const finish = job => {
    if (!current()) return;
    submit.disabled = false;
    submit.removeAttribute("aria-busy");
    status.hidden = false;
    output.hidden = true;
    output.textContent = "";
    searchResult = null;
    try {
      if (!job || typeof job.id !== "string" || !/^[a-f0-9]{10}$/.test(job.id) || job.sourceSnapshotId !== snapshotId || job.kind !== "run-snapshot-candidates")
        throw Error(bhAppText("Результат поиска устарел. Повтори поиск."));
      if (!job.ok || job.cancelled || job.cancelRequested) {
        status.textContent = job.message || bhAppText("Поиск сборок отменён.");
        return;
      }
      output.innerHTML = runSnapshotCandidatesMarkup(job.candidateSearch, snapshotId, job.id, job.guestPreparation);
      searchResult = {job: job.id, exact: new Set(job.candidateSearch.rows.filter(value => value.compositionMatch === "exact").map(value => value.profileId)),
        guest: runGuestPreparationCapability(job.guestPreparation)?.available === true, accepted: false};
      output.hidden = false;
      status.textContent = bhAppText("Поиск сборок завершён.");
    } catch (error) { status.textContent = error.message; }
  };
  const search = async event => {
    event?.preventDefault();
    if (!current() || submit.disabled || runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCandidatesSubmission || pendingRunSnapshotCandidates) return;
    status.hidden = false;
    output.hidden = true;
    output.textContent = "";
    searchResult = null;
    try {
      if (!sameCapture()) throw Error(bhAppText("Запуск или его снимок изменился. Обнови список запусков."));
      if (state.job?.busy) throw Error(bhAppText("Дождись завершения текущей операции."));
      runSnapshotCandidatesSubmission = true;
      submit.disabled = true;
      submit.setAttribute("aria-busy", "true");
      status.textContent = bhAppText("Проверяем местные сборки…");
      updateRunSnapshotCopyButtons();
      await runJob("findRunSnapshotCandidates", {runId, snapshotId}, {origin: form, navigation,
        // The worker owns the selected saved bytes before its acknowledgement
        // arrives. The source game may already have ended at this boundary.
        isCurrent: current, finish});
    } catch (error) {
      if (current()) {
        status.textContent = error.message || bhAppText("Не удалось начать поиск сборок.");
        submit.disabled = false;
        submit.removeAttribute("aria-busy");
      }
    } finally {
      runSnapshotCandidatesSubmission = false;
      updateRunSnapshotCopyButtons();
    }
  };
  form.addEventListener("submit", search);
  form.addEventListener("click", async event => {
    const guest = event.target.closest('[data-run-guest-copy], [data-run-guest-existing]');
    if (guest && (guest.dataset.runGuestCopy || guest.dataset.runGuestExisting)) {
      event.preventDefault();
      if (guest.disabled || !current() || !searchResult?.guest || searchResult.accepted || runSnapshotPreparationBusy() ||
          state.job?.busy || selectingBuild || guest.dataset.searchJob !== searchResult.job || guest.dataset.snapshotId !== snapshotId) return;
      if (guest.dataset.runGuestCopy === "1") {
        if (!searchResult.exact.size) showRunGuestCopy(searchResult.job, snapshotId, row);
        return;
      }
      const profileId = guest.dataset.runGuestExisting;
      if (!searchResult.exact.has(profileId)) return;
      const boundSearch = searchResult;
      guest.disabled = true;
      try {
        await requestRunGuestPreparation("startRunGuestPreparation", {searchJob: boundSearch.job, snapshotId, mode: "existing", profileId}, {
          accepted: () => { boundSearch.accepted = true; if (current() && searchResult === boundSearch) {
            guest.dataset.runGuestAccepted = "1";
            status.textContent = bhAppText("Подготовка сохранена. Её состояние показано во «Друзьях».");
          } },
        });
      } catch (error) { if (current()) status.textContent = error.message || bhAppText("Не удалось начать подготовку гостевой сборки."); }
      finally { if (current() && searchResult === boundSearch) guest.disabled = boundSearch.accepted; }
      return;
    }
    const copy = event.target.closest('[data-run-search-copy]');
    if (copy?.dataset.runSearchCopy === "1") {
      event.preventDefault();
      if (!copy.disabled && current() && hasRunSnapshotCandidateCopy() && searchResult && !searchResult.exact.size &&
          copy.dataset.searchJob === searchResult.job && copy.dataset.snapshotId === snapshotId)
        showRunSnapshotSearchCopy(searchResult.job, snapshotId, row);
      return;
    }
    const button = event.target.closest('[data-run-candidate-select]');
    if (!button || button.disabled || !current() || !hasRunSnapshotCandidateSelection() || selectingBuild ||
        runSnapshotCandidateRecheckBusy() || runSnapshotPreparationBusy() || runSnapshotCandidatesSubmission ||
        pendingRunSnapshotCandidates || runSnapshotCopySubmission || pendingRunSnapshotCopy || state.job?.busy) return;
    event.preventDefault();
    const profileId = button.dataset.runCandidateSelect, searchJob = button.dataset.searchJob;
    if (!searchResult || searchJob !== searchResult.job || button.dataset.snapshotId !== snapshotId || !searchResult.exact.has(profileId)) return;
    const selected = state.active, intent = ++buildSelectionIntent;
    const followsIntent = () => current() && hasRunSnapshotCandidateSelection() && buildSelectionIntent === intent && state.active === selected && !selectingBuild;
    const finishRecheck = async (job, pending) => {
      if (!current()) return;
      status.hidden = false;
      if (!job || job.id !== pending.id || job.kind !== "run-snapshot-candidate-recheck" || job.busy !== false ||
          job.sourceSnapshotId !== snapshotId || job.profileId !== profileId || job.searchJob !== searchJob) {
        status.textContent = bhAppText("Результат проверки устарел. Повтори поиск.");
        return;
      }
      if (job.ok !== true || job.cancelled || job.cancelRequested) {
        status.textContent = typeof job.message === "string" && job.message.length <= 2048
          ? job.message : bhAppText("Проверка выбранной сборки отменена.");
        return;
      }
      try { runSnapshotCandidateRecheckValue(job, pending); }
      catch (error) { status.textContent = error.message; return; }
      if (!pending.follow || !hasRunSnapshotCandidateSelection() || buildSelectionIntent !== intent || selectingBuild ||
          state.active !== selected && !(pending.selected && state.active === profileId)) {
        status.textContent = bhAppText("Проверка завершена. Текущий выбор сборки сохранён.");
        return;
      }
      selectingBuild = true;
      updatePlayButtons();
      updateRunSnapshotCopyButtons();
      try {
        if (!pending.selected) {
          // Commit once. An accepted select followed by a failed state read
          // may retry the read, but it must never submit the choice again.
          try { await act("select", {id: profileId}); }
          catch (error) { if (current()) status.textContent = error.message || bhAppText("Не удалось выбрать сборку."); return; }
          pending.selected = true;
        }
        await refresh();
        if (current() && buildSelectionIntent === intent)
          status.textContent = state.active === profileId ? bhAppText("Сборка выбрана. Запусти её кнопкой «Играть».")
            : bhAppText("Проверка завершена. Текущий выбор сборки сохранён.");
      } finally {
        selectingBuild = false;
        updatePlayButtons();
      }
    };
    runSnapshotCandidateRecheckSubmission = true;
    submit.disabled = true;
    status.hidden = false;
    status.textContent = bhAppText("Проверяем выбранную сборку…");
    updateRunSnapshotCopyButtons();
    try {
      await runJob("recheckRunSnapshotCandidate", {searchJob, snapshotId, profileId},
        {origin: form, navigation, isCurrent: followsIntent, finish: finishRecheck});
    } catch (error) {
      if (followsIntent()) status.textContent = error.message || bhAppText("Не удалось начать проверку выбранной сборки.");
    } finally {
      runSnapshotCandidateRecheckSubmission = false;
      if (current() && !pendingRunSnapshotCandidateRecheck) submit.disabled = false;
      updateRunSnapshotCopyButtons();
    }
  });
  return search();
}
function finishRunSnapshotCandidates(job) {
  if (pendingRunSnapshotCandidates?.id !== job.id) return;
  const pending = pendingRunSnapshotCandidates;
  pendingRunSnapshotCandidates = null;
  if (pending.follow && state.job?.id === job.id && !state.job.busy) pending.finish(job);
  updateRunSnapshotCopyButtons();
}
function releaseRunSnapshotCandidateRecheckForm(pending) {
  const form = $("#runSnapshotCandidatesForm");
  if (!pendingRunSnapshotCandidateRecheck && form === pending.origin && form?.isConnected) {
    const submit = form.querySelector('[type="submit"]');
    if (submit) submit.disabled = false;
  }
}
async function finishRunSnapshotCandidateRecheck(job) {
  const pending = pendingRunSnapshotCandidateRecheck;
  if (!pending || pending.id !== job.id || pending.finishing) return;
  pending.finishing = true;
  try {
    if (state.job?.id === job.id && !state.job.busy) {
      // Verification has ended. Remove its Cancel control before the separate
      // ordinary selection request can begin; that request is not cancellable.
      window.DownloadProgressUI?.observe(job);
      await pending.finish(job, pending);
    }
    if (pendingRunSnapshotCandidateRecheck === pending) pendingRunSnapshotCandidateRecheck = null;
  } finally {
    // A refresh error retains this exact terminal job and the selected flag.
    pending.finishing = false;
    releaseRunSnapshotCandidateRecheckForm(pending);
    updateRunSnapshotCopyButtons();
  }
}
function decodeRunCurrentComparison(value) {
  const object = row => row && typeof row === "object" && !Array.isArray(row);
  const exact = (row, keys) => object(row) && Object.keys(row).length === keys.length && keys.every(key => Object.hasOwn(row, key));
  const fields = ["format", "policy", "compositionMatch", "components", "reasons", "compatibility", "shareable"];
  const names = ["execution", "sharedConfigs", "scripts", "serverConfig", "worldResources"];
  const statuses = ["exact", "different", "unknown", "unavailable"];
  if (!exact(value, fields) || value.format !== "BlockHarborCurrentComparison/1" ||
      value.policy !== "minecraft-1.21.1-neoforge-21.1.267-current-content-v1" ||
      value.compatibility !== "unconfirmed" || value.shareable !== false ||
      !exact(value.components, names) || !Array.isArray(value.reasons) || value.reasons.length > 5 ||
      names.some(name => !statuses.includes(value.components[name]))) return null;
  const parts = names.map(name => value.components[name]);
  const status = parts.includes("different") ? "different" : parts.every(part => part === "exact") ? "exact"
    : parts.every(part => part === "unavailable") ? "unavailable" : "unknown";
  const reasons = names.filter(name => value.components[name] !== "exact")
    .map(name => name + "-" + value.components[name]).sort();
  if (value.compositionMatch !== status || value.reasons.length !== reasons.length ||
      reasons.some((reason, index) => value.reasons[index] !== reason)) return null;
  return {...value, components: {...value.components}, reasons: [...value.reasons]};
}
function runCurrentComparisonMarkup(value, expired = false) {
  const current = decodeRunCurrentComparison(value), status = current?.compositionMatch ?? "unavailable";
  const title = status === "exact" ? bhAppText("Текущий состав совпадает")
    : status === "different" ? bhAppText("Текущий состав отличается")
    : status === "unknown" ? bhAppText("Текущий состав сравнен частично") : bhAppText("Текущий состав недоступен для сравнения");
  const names = {execution: "Среда запуска", sharedConfigs: "Общие настройки", scripts: "Скрипты",
    serverConfig: "Серверные настройки", worldResources: "Ресурсы мира"};
  const labels = {exact: bhAppText("Совпадает"), different: bhAppText("Отличается"),
    unknown: bhAppText("Не подтверждено"), unavailable: bhAppText("Недоступно")};
  const parts = Object.entries(names).map(([name, label]) => '<li><strong>' + esc(bhAppText(label)) + ':</strong> ' +
    esc(labels[current?.components[name] ?? "unavailable"]) + '</li>').join("");
  return '<section class="run-snapshot-result" data-current-composition="' + status + '"><h3>' + esc(title) + '</h3>' +
    '<ul class="run-snapshot-differences">' + parts + '</ul><p class="note">' +
    esc(expired ? bhAppText("Текущее состояние изменилось или проверка устарела. Нажми «Сравнить» ещё раз.")
      : bhAppText("Разовая проверка открытых миров. Совместимость игры и перенос файлов не подтверждены.")) + '</p></section>';
}
function runSnapshotComparisonBinding(row) {
  const item = runWorldObservationItem(row);
  // Heartbeat sequences do not change content. A revision, world, content
  // digest or lost observation does invalidate this point-in-time result.
  return JSON.stringify([runWorldObservationBinding(row), row.execution?.revisionId ?? null,
    item?.state ?? null, item?.worldSessionId ?? null, item?.composition?.status ?? null, item?.composition?.digest ?? null]);
}
function runSnapshotComparisonMarkup(result, expired = false) {
  if (!result || !["exact", "different", "unknown"].includes(result.compositionMatch) ||
      result.compatibility !== "unconfirmed" || result.shareable !== false ||
      !["missing", "extra", "changed", "runtimeDifferences", "reasons"].every(key => Array.isArray(result[key])) ||
      result.missing.length > 4000 || result.extra.length > 4000 || result.changed.length > 4000 ||
      result.runtimeDifferences.length > 4 || result.reasons.length > 160 ||
      result.compositionMatch === "exact" && (result.missing.length || result.extra.length || result.changed.length ||
        result.runtimeDifferences.length || result.reasons.length))
    throw new Error(bhAppText("Не удалось прочитать результат сравнения."));
  const title = result.compositionMatch === "exact" ? bhAppText("Выбранные файлы совпадают")
    : result.compositionMatch === "different" ? bhAppText("Состав запусков отличается") : bhAppText("Сравнение неполное");
  const names = {minecraft: "Minecraft", loader: bhAppText("Загрузчик"),
    loaderVersion: bhAppText("Версия загрузчика"), installedId: bhAppText("Установленная версия")};
  const changes = result.runtimeDifferences.map(row => {
    if (!row || !Object.hasOwn(names, row.field) ||
        ![row.required, row.candidate].every(value => value === null || typeof value === "string" && value.length <= 150))
      throw new Error(bhAppText("Не удалось прочитать результат сравнения."));
    return '<li><strong>' + esc(names[row.field]) + ':</strong> ' + esc(row.required ?? "—") + ' → ' + esc(row.candidate ?? "—") + '</li>';
  }).join("");
  return '<div class="run-snapshot-result" data-composition="' + result.compositionMatch + '"><h3>' + esc(title) + '</h3>' +
    '<dl class="run-snapshot-counts"><div><dt>' + esc(bhAppText("Нет во втором запуске")) + '</dt><dd>' + result.missing.length + '</dd></div>' +
    '<div><dt>' + esc(bhAppText("Лишних во втором запуске")) + '</dt><dd>' + result.extra.length + '</dd></div>' +
    '<div><dt>' + esc(bhAppText("Изменённых файлов")) + '</dt><dd>' + result.changed.length + '</dd></div></dl>' +
    (changes ? '<ul class="run-snapshot-differences">' + changes + '</ul>' : '') +
    (result.reasons.some(reason => typeof reason === "string" && reason.includes(":")) || result.compositionMatch === "unknown"
      ? '<p>' + esc(bhAppText("Не все файлы или сведения о версии загрузчика доступны для проверки.")) + '</p>' : '') +
    '<p class="note">' + esc(runSnapshotNotice()) + '</p></div>' +
    runCurrentComparisonMarkup(expired ? null : result.currentComposition, expired);
}
function showRunSnapshotCompare() {
  if (!hasRunSnapshots()) return;
  const rows = capturedRunSnapshots();
  if (rows.length < 2) return notice(bhAppText("Для сравнения нужны два запущенных окна Minecraft со снимками состава."), true);
  const options = selected => rows.map((row, index) => '<option value="' + esc(row.runId) + '"' + (index === selected ? ' selected' : '') + '>' +
    esc(runSnapshotLabel(row) + " · " + runSnapshotRuntime(row)) + '</option>').join("");
  modal(bhAppText("Сравнить запуски"), '<form id="runSnapshotCompareForm" class="run-snapshot-compare"><div class="run-snapshot-selects">' +
    '<label>' + esc(bhAppText("Первый запуск")) + '<select name="requiredRunId" class="field">' + options(0) + '</select></label>' +
    '<label>' + esc(bhAppText("Второй запуск")) + '<select name="candidateRunId" class="field">' + options(1) + '</select></label></div>' +
    '<p class="note">' + esc(runSnapshotNotice()) + '</p><div class="dialog-actions"><button type="submit" class="btn main">' +
    esc(bhAppText("Сравнить")) + '</button></div><section data-run-snapshot-result role="status" aria-live="polite" hidden></section></form>',
    {size: "large", contentSized: true});
  const form = $("#runSnapshotCompareForm"), dialog = $("#dialog");
  const first = form.querySelector('[name="requiredRunId"]'), second = form.querySelector('[name="candidateRunId"]');
  const submit = form.querySelector('[type="submit"]'), output = form.querySelector('[data-run-snapshot-result]');
  let revision = 0, comparison = null, comparisonTimer = 0;
  const current = () => hasRunSnapshots() && form.isConnected && dialog.open && $("#runSnapshotCompareForm") === form;
  const clearComparison = () => {
    clearTimeout(comparisonTimer);
    comparisonTimer = 0;
    comparison = null;
  };
  const refreshComparison = () => {
    if (!current()) {
      clearComparison();
      if (runSnapshotComparisonRefresh === refreshComparison) runSnapshotComparisonRefresh = null;
      return;
    }
    if (!comparison) return;
    const rows = new Map(capturedRunSnapshots().map(row => [row.runId, row]));
    if (comparison.rows.some(row => !rows.has(row.runId) ||
        runWorldObservationBinding(rows.get(row.runId)) !== runWorldObservationBinding(row))) {
      output.textContent = bhAppText("Один из запусков завершился. Обнови список запусков.");
      clearComparison();
      return;
    }
    const now = runWorldObservationNow();
    if (comparison.epoch !== runWorldObservationEpoch || document.hidden || !Number.isFinite(now) ||
        !Number.isFinite(comparison.started) || now < comparison.started || now >= comparison.expires ||
        comparison.rows.some((row, index) => runSnapshotComparisonBinding(rows.get(row.runId)) !== comparison.bindings[index])) {
      output.innerHTML = runSnapshotComparisonMarkup(comparison.result, true);
      clearComparison();
    }
  };
  const reset = () => {
    revision++;
    clearComparison();
    output.hidden = true;
    output.textContent = "";
    submit.disabled = false;
    submit.removeAttribute("aria-busy");
  };
  form.addEventListener("change", reset);
  whenDialogClosed(dialog, form, () => {
    revision++;
    clearComparison();
    if (runSnapshotComparisonRefresh === refreshComparison) runSnapshotComparisonRefresh = null;
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !current()) return;
    const requiredRunId = first.value, candidateRunId = second.value, request = ++revision;
    const isCurrent = () => current() && request === revision && first.value === requiredRunId && second.value === candidateRunId;
    clearComparison();
    output.hidden = true;
    output.textContent = "";
    submit.disabled = true;
    submit.setAttribute("aria-busy", "true");
    try {
      if (requiredRunId === candidateRunId)
        throw new Error(bhAppText("Выбери два разных запуска."));
      const available = new Map(capturedRunSnapshots().map(row => [row.runId,
        {...row, execution: row.execution ? {...row.execution} : null}]));
      if (!available.has(requiredRunId) || !available.has(candidateRunId))
        throw new Error(bhAppText("Один из запусков завершился. Обнови список запусков."));
      const compared = [available.get(requiredRunId), available.get(candidateRunId)];
      const started = runWorldObservationNow(), epoch = runWorldObservationEpoch;
      const bindings = compared.map(runSnapshotComparisonBinding);
      const result = await act("compareRunSnapshots", {requiredRunId, candidateRunId});
      if (!isCurrent()) return;
      const latest = new Map(capturedRunSnapshots().map(row => [row.runId, row]));
      if ([requiredRunId, candidateRunId].some(id => !latest.has(id) || latest.get(id).snapshotId !== available.get(id).snapshotId))
        throw new Error(bhAppText("Один из запусков завершился. Обнови список запусков."));
      if (!result || result.requiredSnapshotId !== available.get(requiredRunId).snapshotId || result.candidateSnapshotId !== available.get(candidateRunId).snapshotId)
        throw new Error(bhAppText("Не удалось прочитать результат сравнения."));
      output.innerHTML = runSnapshotComparisonMarkup(result);
      output.hidden = false;
      comparison = {result, rows: compared, bindings, started, epoch, expires: started + runWorldObservationLifetime};
      runSnapshotComparisonRefresh = refreshComparison;
      refreshComparison();
      if (comparison) {
        // A one-shot expiry never schedules another comparison or renews this
        // result merely because the same heartbeat was rendered again.
        const expire = () => {
          if (request !== revision) return;
          refreshComparison();
          if (comparison) comparisonTimer = setTimeout(expire, Math.max(0, comparison.expires - runWorldObservationNow()));
        };
        comparisonTimer = setTimeout(expire, Math.max(0, comparison.expires - runWorldObservationNow()));
      }
    } catch (error) {
      if (!isCurrent()) return;
      output.textContent = error.message || bhAppText("Не удалось прочитать результат сравнения.");
      output.hidden = false;
    } finally {
      if (isCurrent()) {
        submit.disabled = false;
        submit.removeAttribute("aria-busy");
      }
    }
  });
}

const roomExchangeFormat = "BlockHarborRoomExchange/1";
const roomExchangeId = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
const roomExchangeRevision = value => Number.isSafeInteger(value) && value >= 1;
const roomExchangeFields = (value, fields) => value && typeof value === "object" && !Array.isArray(value) &&
  Object.keys(value).length === fields.length && fields.every(field => Object.hasOwn(value, field));
const roomExchangeLabel = value => typeof value === "string" && value === value.trim() && Array.from(value).length >= 1 &&
  Array.from(value).length <= 80 && !/[\x00-\x1f\x7f]/.test(value);
const roomExchangeCount = (value, limit) => Number.isSafeInteger(value) && value >= 0 && value <= limit;
let roomExchangeSubmission = false, roomExchangeSignature = "", roomExchangeDialogRefresh = null,
  roomExchangeLease = null, roomExchangeTimer = 0, pendingRoomExchangeSearch = null;

function decodeRoomExchangeCapability(value) {
  if (!roomExchangeFields(value, ["available", "provider", "reason", "liveSteam"]) || value.liveSteam !== "NOT_RUN") return null;
  if (value.available === false && value.provider === "unavailable" && value.reason === "standalone-steam-context-unconfirmed" ||
      value.available === true && value.provider === "authenticated-fixture" && value.reason === null) return {...value};
  if (value.provider === "steam-native-480" && (value.available === true && value.reason === null ||
      value.available === false && ["not-started", "steam-client-not-running", "login-required", "initialization-failed", "disconnected",
        "helper-missing", "unsupported-platform", "integrity-error"].includes(value.reason))) return {...value};
  return null;
}
function roomExchangeCanRefresh(capability) {
  const value = decodeRoomExchangeCapability(capability);
  return Boolean(value && (value.available || value.provider === "steam-native-480" &&
    ["not-started", "steam-client-not-running", "login-required", "initialization-failed", "disconnected"].includes(value.reason)));
}
function decodeRoomExchangeComposition(value) {
  const names = ["execution", "sharedConfigs", "scripts", "serverConfig", "worldResources"];
  if (!roomExchangeFields(value, ["status", "components"]) || !roomExchangeFields(value.components, names) ||
      names.some(name => !["observed", "partial", "unavailable", ...(name === "scripts" ? ["not-required"] : [])].includes(value.components[name]))) return null;
  const states = Object.values(value.components);
  if (!["complete", "partial", "unavailable"].includes(value.status) ||
      value.status === "complete" && states.some(item => !["observed", "not-required"].includes(item)) ||
      value.status === "unavailable" && states.some(item => item !== "unavailable")) return null;
  return {status: value.status, components: {...value.components}};
}
function decodeRoomExchangeState(value) {
  if (!roomExchangeFields(value, ["format", "capability", "peers", "rooms", "offers", "receives"]) || value.format !== roomExchangeFormat) return null;
  const capability = decodeRoomExchangeCapability(value.capability);
  if (!capability) return null;
  const lists = {};
  const counts = item => roomExchangeCount(item.fileCount, 4000) && roomExchangeCount(item.byteCount, 8 * 1024 ** 3);
  for (const kind of ["peers", "rooms", "offers", "receives"]) {
    if (!Array.isArray(value[kind]) || value[kind].length > 64) return null;
    const seen = new Set(), rows = [];
    for (const item of value[kind]) {
      if (!item || !roomExchangeId(item.id) || seen.has(item.id)) return null;
      seen.add(item.id);
      if (kind === "peers") {
        if (!roomExchangeFields(item, ["id", "name", "available"]) || !roomExchangeLabel(item.name) || typeof item.available !== "boolean" ||
            item.available && !capability.available) return null;
        rows.push({...item});
        continue;
      }
      if (!roomExchangeId(item.peerId) || !roomExchangeRevision(item.revision) || !roomExchangeLabel(item.label) || !counts(item)) return null;
      if (kind === "rooms" || kind === "offers") {
        const fields = kind === "rooms" ? ["id", "peerId", "revision", "label", "status", "owned", "fileCount", "byteCount", "composition"]
          : ["id", "peerId", "roomId", "revision", "label", "status", "owned", "fileCount", "byteCount", "peerFileCount", "executableCount", "composition"];
        const composition = decodeRoomExchangeComposition(item.composition);
        if (!roomExchangeFields(item, fields) || !composition || typeof item.owned !== "boolean" ||
            !(kind === "rooms" ? ["available", "unavailable", "closed"] : ["offered", "accepted", "revoked", "unavailable"]).includes(item.status)) return null;
        if (kind === "rooms" && item.status === "available" && !capability.available) return null;
        if (kind === "offers" && ["offered", "accepted"].includes(item.status) && !capability.available) return null;
        if (kind === "offers" && (!roomExchangeId(item.roomId) || !roomExchangeCount(item.peerFileCount, item.fileCount) ||
            !roomExchangeCount(item.executableCount, item.fileCount))) return null;
        rows.push({...item, composition});
      } else {
        if (!roomExchangeFields(item, ["id", "peerId", "roomId", "offerId", "revision", "label", "phase", "fileCount", "byteCount", "receivedFiles", "receivedBytes", "allowExecutable", "allowCatalog", "roomAvailable", "canPrepare"]) ||
            !roomExchangeId(item.roomId) || !roomExchangeId(item.offerId) ||
            !["accepted", "receiving", "ready", "interrupted", "cancelled", "blocked"].includes(item.phase) ||
            !roomExchangeCount(item.receivedFiles, item.fileCount) || !roomExchangeCount(item.receivedBytes, item.byteCount) ||
            ["allowExecutable", "allowCatalog", "roomAvailable", "canPrepare"].some(field => typeof item[field] !== "boolean") ||
            item.roomAvailable && !capability.available || item.canPrepare !== (item.phase === "ready") ||
            item.phase === "ready" && (item.receivedFiles !== item.fileCount || item.receivedBytes !== item.byteCount)) return null;
        rows.push({...item});
      }
    }
    lists[kind] = rows;
  }
  return {format: roomExchangeFormat, capability, ...lists};
}
function decodeRoomExchangePreview(value) {
  if (!roomExchangeFields(value, ["previewId", "revision", "label", "fileCount", "byteCount", "peerFileCount", "executableCount", "composition", "files"]) ||
      !roomExchangeId(value.previewId) || !roomExchangeRevision(value.revision) || !roomExchangeLabel(value.label) ||
      !roomExchangeCount(value.fileCount, 4000) || !roomExchangeCount(value.byteCount, 8 * 1024 ** 3) ||
      !roomExchangeCount(value.peerFileCount, value.fileCount) || !roomExchangeCount(value.executableCount, value.fileCount) ||
      !Array.isArray(value.files) || value.files.length !== value.fileCount) return null;
  const composition = decodeRoomExchangeComposition(value.composition);
  const paths = new Set(), files = [];
  let bytes = 0;
  for (const file of value.files) {
    if (!roomExchangeFields(file, ["contentId", "path", "kind", "size"]) ||
        typeof file.contentId !== "string" || !/^[a-f0-9]{64}$/.test(file.contentId) ||
        typeof file.path !== "string" || Array.from(file.path).length > 512 ||
        !/^(mods|config|defaultconfigs|scripts|kubejs|datapacks)\//.test(file.path) ||
        /[\\:\u0000-\u001f\u007f]/.test(file.path) ||
        file.path.split("/").some(part => !part || part === "." || part === "..") ||
        paths.has(file.path.toLowerCase()) || !["mod", "config", "script", "datapack"].includes(file.kind) ||
        !roomExchangeCount(file.size, 512 * 1024 ** 2)) return null;
    paths.add(file.path.toLowerCase());
    bytes += file.size;
    files.push({...file});
  }
  return composition && bytes === value.byteCount && new Set(files.map(item => item.contentId)).size === value.peerFileCount
    ? {...value, composition, files} : null;
}
function hasRoomExchange() {
  return hasRoomFeatures() && Object.hasOwn(state, "roomExchange");
}
function roomExchangeValue() {
  const value = hasRoomExchange() ? decodeRoomExchangeState(state.roomExchange) : null;
  if (!value || roomExchangeLive()) return value;
  // Retained targets survive a stale room proof. Only current remote authority
  // expires; a verified ready target can still be searched and prepared.
  return {...value, peers: value.peers.map(item => ({...item, available: false})),
    rooms: value.rooms.map(item => ({...item, status: item.status === "available" ? "unavailable" : item.status})),
    offers: value.offers.map(item => ({...item, status: item.status === "offered" ? "unavailable" : item.status})),
    receives: value.receives.map(item => ({...item, roomAvailable: false}))};
}
function roomExchangeLive() {
  const now = runWorldObservationNow();
  return Boolean(!document.hidden && roomExchangeLease && Number.isFinite(now) &&
    now >= roomExchangeLease.started && now < roomExchangeLease.expires);
}
function invalidateRoomExchange() {
  clearTimeout(roomExchangeTimer);
  roomExchangeTimer = 0;
  roomExchangeLease = null;
  updateRoomExchangeState();
}
function acceptRoomExchangeState(payload, started) {
  clearTimeout(roomExchangeTimer);
  roomExchangeTimer = 0;
  roomExchangeLease = null;
  if (!hasRoomFeatures() || !Object.hasOwn(payload || {}, "roomExchange")) return;
  state.roomExchange = decodeRoomExchangeState(payload.roomExchange);
  const now = runWorldObservationNow(), expires = started + 5000;
  if (state.roomExchange && !document.hidden && Number.isFinite(started) && Number.isFinite(now) && now >= started && now < expires) {
    const lease = {started, expires};
    roomExchangeLease = lease;
    const expire = () => {
      if (roomExchangeLease !== lease) return;
      const current = runWorldObservationNow();
      if (!Number.isFinite(current) || current < started || current >= expires) invalidateRoomExchange();
      else roomExchangeTimer = setTimeout(expire, expires - current);
    };
    expire();
  }
  updateRoomExchangeState();
}
function roomExchangeBusy() {
  return roomExchangeSubmission || Boolean(state?.job?.busy) || selectingBuild || playSubmission || Boolean(pendingPlayJob);
}
function roomExchangeStatus(value) {
  return bhAppText(({available: "Комната доступна", unavailable: "Актуальность комнаты не подтверждена", closed: "Комната закрыта",
    offered: "Передача разрешена", accepted: "Описание принято", revoked: "Разрешение отозвано", receiving: "Получение файлов…",
    ready: "Файлы приняты и проверены", interrupted: "Получение прервано", cancelled: "Получение отменено", blocked: "Получение недоступно"})[value] || "Недоступно");
}
function roomExchangeButton(action, id, revision, label, icon, disabled = false) {
  return '<button type="button" class="btn" data-room-exchange="' + action + '" data-room-id="' + id + '" data-room-revision="' + revision + '"' +
    (disabled ? ' disabled' : '') + '>' + ic(icon) + esc(bhAppText(label)) + '</button>';
}
function roomExchangeCompositionText(value) {
  return bhAppText("Наблюдение источника при создании описания:") + " " + runWorldCompositionText(value);
}
function roomExchangeTransportText(capability) {
  if (capability.provider === "authenticated-fixture")
    return bhAppText("Контролируемый канал проверки. Работа через Steam и вход в мир не проверены.");
  if (capability.provider === "unavailable")
    return bhAppText("Самостоятельный канал обмена Steam ещё не подтверждён для этой сборки.");
  if (capability.available) return bhAppText(roomExchangeLive()
    ? "Steam подключён. Участники появляются только после подтверждения канала обмена."
    : "Состояние Steam нужно обновить.");
  return bhAppText({
    "not-started": "Подключи Steam, чтобы найти участников обмена. Minecraft запускать не требуется.",
    "steam-client-not-running": "Запусти Steam и повтори подключение.",
    "login-required": "Войди в аккаунт Steam и повтори подключение.",
    "initialization-failed": "Не удалось подключить Steam. Проверь, что Steam и лаунчер запущены от одного пользователя с одинаковыми правами.",
    "disconnected": "Соединение со Steam завершено. Подключись снова; для новой передачи потребуется новое разрешение.",
    "helper-missing": "Компонент обмена Steam отсутствует в этой сборке.",
    "unsupported-platform": "Обмен через Steam пока не поддерживается на этой платформе.",
    "integrity-error": "Проверка компонента обмена Steam не пройдена. Переустанови лаунчер из проверенной сборки."
  }[capability.reason]);
}
function roomExchangePanel() {
  if (!hasRoomExchange()) return "";
  const value = roomExchangeValue(), busy = roomExchangeBusy();
  let body = '<p class="note" data-room-transport-status>' + esc(value ? roomExchangeTransportText(value.capability)
    : bhAppText("Не удалось прочитать состояние обмена.")) + '</p>';
  if (value) {
    const peerName = id => value.peers.find(peer => peer.id === id)?.name || bhAppText("Участник");
    const rooms = value.rooms.filter(item => !item.owned).map(item => '<li class="room-exchange-card"><strong>' + esc(item.label) +
      '</strong><p>' + esc(peerName(item.peerId)) + ' · ' + esc(roomExchangeStatus(item.status)) + '</p><p class="note">' +
      esc(roomExchangeCompositionText(item.composition)) + '</p><div class="actions">' +
      roomExchangeButton("offer", item.id, item.revision, "Получить описание", "download", busy || item.status !== "available" || !value.capability.available) + '</div></li>').join("");
    const offers = value.offers.map(item => '<li class="room-exchange-card"><strong>' + esc(item.label) + '</strong><p>' +
      esc(peerName(item.peerId)) + ' · ' + esc(roomExchangeStatus(item.status)) + '</p><p>' +
      esc(bhAppText("Выбранных файлов:")) + ' ' + item.fileCount + '</p><p class="note">' +
      esc(roomExchangeCompositionText(item.composition)) + '</p><div class="actions">' +
      (item.owned ? roomExchangeButton("revoke", item.id, item.revision, "Отозвать разрешение", "close", roomExchangeSubmission || item.status === "revoked")
        : roomExchangeButton("accept", item.id, item.revision, "Получить файлы", "download", busy || item.status !== "offered" || !value.capability.available)) + '</div></li>').join("");
    const receives = value.receives.map(item => '<li class="room-exchange-card"><strong>' + esc(item.label) + '</strong><p>' +
      esc(roomExchangeStatus(item.phase)) + ' · ' + item.receivedFiles + ' / ' + item.fileCount + '</p>' +
      (!item.roomAvailable ? '<p class="note">' + esc(bhAppText("Актуальность комнаты не подтверждена")) + '</p>' : '') +
      (["accepted", "interrupted"].includes(item.phase) ? '<p class="note">' +
        esc(bhAppText("Недостающие файлы участника требуют действующего разрешения в прежней комнате.")) + '</p>' : '') + '<div class="actions">' +
      (item.canPrepare ? roomExchangeButton("search", item.id, item.revision, "Найти среди моих сборок", "search", busy) :
        ["accepted", "interrupted"].includes(item.phase) ? roomExchangeButton("resume", item.id, item.revision, "Продолжить получение", "download", busy) : '') +
      (!["ready", "cancelled"].includes(item.phase) ? roomExchangeButton("cancel", item.id, item.revision, "Отменить получение", "close", roomExchangeSubmission) : '') + '</div></li>').join("");
    const refreshLabel = value.capability.provider === "steam-native-480" && !value.capability.available
      ? value.capability.reason === "not-started" ? bhAppText("Подключить Steam") : bhAppText("Повторить подключение")
      : bhAppText("Обновить комнаты");
    body += '<div class="actions"><button type="button" class="btn" data-act="refreshRoomExchange"' + (busy || !roomExchangeCanRefresh(value.capability) ? ' disabled' : '') + '>' +
      ic("refresh") + esc(refreshLabel) + '</button><button type="button" class="btn" data-act="previewHostRoom"' +
      (busy || !value.capability.available || !capturedRunSnapshots().length ? ' disabled' : '') + '>' + ic("users") +
      esc(bhAppText("Разрешить получение сборки")) + '</button></div>';
    body += rooms ? '<ul class="room-exchange-list">' + rooms + '</ul>' : '<p class="note">' + esc(bhAppText("Нет подтверждённых комнат.")) + '</p>';
    if (offers) body += '<ul class="room-exchange-list">' + offers + '</ul>';
    if (receives) body += '<ul class="room-exchange-list">' + receives + '</ul>';
  }
  return '<section class="panel room-exchange" aria-labelledby="roomExchangeTitle"><div class="line"><h3 id="roomExchangeTitle">' +
    esc(bhAppText("Обмен до запуска игры")) + '</h3></div>' + body + '<p class="note">' +
    esc(bhAppText("Подготовленные файлы сохраняются. Вход в мир выполняется отдельно.")) + ' ' +
    esc(bhAppText("Совместимость не подтверждена")) + '.</p></section>';
}
function updateRoomExchangeState(job) {
  if (!hasRoomFeatures()) return;
  // Poll/render callers cannot renew a room lease: only the authenticated
  // response acceptance above owns its bounded request-start timestamp.
  const signature = JSON.stringify([roomExchangeValue(), roomExchangeLive(), state?.job?.busy, roomExchangeSubmission, state?.runSnapshots]);
  if (signature !== roomExchangeSignature) {
    roomExchangeSignature = signature;
    const host = document.querySelector('[data-room-exchange-root]');
    if (view === "friends" && host) host.innerHTML = roomExchangePanel();
  }
  roomExchangeDialogRefresh?.();
  globalThis.FriendConnectUI?.update();
}
function roomExchangeCurrent(form, navigation) {
  return hasRoomExchange() && view === "friends" && navigationRequest === navigation &&
    form?.isConnected && $("#roomExchangeForm") === form && $("#dialog").open;
}
function roomExchangeError(form, error) {
  const output = form.querySelector("[data-room-status]");
  if (output) output.textContent = error?.message || bhAppText("Не удалось выполнить действие обмена.");
}
function watchRoomExchangeDialog(form, update) {
  roomExchangeDialogRefresh = update;
  whenDialogClosed($("#dialog"), form, () => {
    if (roomExchangeDialogRefresh === update) roomExchangeDialogRefresh = null;
    if (pendingRoomExchangeSearch?.form === form) pendingRoomExchangeSearch = null;
  });
}
async function roomExchangeRequest(action, data = {}) {
  if (!hasRoomExchange() || roomExchangeSubmission) return null;
  roomExchangeSubmission = true;
  updateRoomExchangeState();
  const request = ++appRequestSequence, generation = acceptedJobGeneration, started = runWorldObservationNow();
  try {
    const reply = await act(action, data);
    if (action === "roomExchangePreviewHost") {
      const preview = decodeRoomExchangePreview(reply);
      if (!preview) throw Error(bhAppText("Не удалось прочитать состояние обмена."));
      return generation === acceptedJobGeneration && request >= appliedAppSequence ? preview : null;
    }
    if (!roomExchangeFields(reply, ["roomExchange", "itemId"]) ||
        !(reply.itemId === null || roomExchangeId(reply.itemId)) || !decodeRoomExchangeState(reply.roomExchange))
      throw Error(bhAppText("Не удалось прочитать состояние обмена."));
    if (generation !== acceptedJobGeneration || request < appliedAppSequence) return null;
    appliedAppSequence = request;
    acceptRoomExchangeState(reply, started);
    return reply;
  } finally {
    roomExchangeSubmission = false;
    updateRoomExchangeState();
  }
}
async function roomExchangeJob(action, data, ui = {}) {
  if (!hasRoomExchange() || roomExchangeBusy()) return null;
  roomExchangeSubmission = true;
  updateRoomExchangeState();
  try { return await runJob(action, data, ui); }
  finally { roomExchangeSubmission = false; updateRoomExchangeState(); }
}
function showRoomHostPreview() {
  const value = roomExchangeValue();
  if (!value?.capability.available || !roomExchangeLive() || roomExchangeBusy()) return;
  const runs = capturedRunSnapshots(), peers = value.peers.filter(item => item.available);
  if (!runs.length || !peers.length) { notice(bhAppText("Нет подтверждённых участников для передачи."), true); return; }
  modal(bhAppText("Разрешить получение сборки"), '<form id="roomExchangeForm" class="stack room-exchange-form">' +
    '<label>' + esc(bhAppText("Первый запуск")) + '<select class="field" name="run">' + runs.map(item =>
      '<option value="' + item.runId + '">' + esc(runSnapshotLabel(item)) + '</option>').join("") + '</select></label>' +
    '<label>' + esc(bhAppText("Участник")) + '<select class="field" name="peer">' + peers.map(item =>
      '<option value="' + item.id + '">' + esc(item.name) + '</option>').join("") + '</select></label>' +
    '<button type="submit" class="btn">' + ic("search") + esc(bhAppText("Проверить файлы для передачи")) + '</button>' +
    '<div data-room-preview></div><p class="note" role="status" data-room-status></p></form>', {contentSized: true});
  const form = $("#roomExchangeForm"), navigation = navigationRequest;
  let preview = null, binding = null, revision = 0;
  const current = () => roomExchangeCurrent(form, navigation);
  const selected = () => {
    const run = runSnapshotRows().find(item => item.runId === form.elements.namedItem("run").value && item.capture === "captured-before-start");
    const peer = roomExchangeValue()?.peers.find(item => item.id === form.elements.namedItem("peer").value && item.available);
    return run && peer && roomExchangeLive() ? {run, peer} : null;
  };
  const valid = () => {
    const next = selected();
    return next && binding && next.run.runId === binding.runId && next.run.snapshotId === binding.snapshotId && next.peer.id === binding.peerId;
  };
  const update = () => {
    if (!current()) return;
    form.querySelector('[type="submit"]').disabled = roomExchangeBusy() || !selected();
    const grant = form.querySelector("[data-room-grant]");
    if (grant) grant.disabled = roomExchangeBusy() || !preview || !valid();
  };
  watchRoomExchangeDialog(form, update);
  form.addEventListener("change", event => {
    if (!current()) return;
    if (event.target.name === "run" || event.target.name === "peer") {
      revision++;
      preview = binding = null;
      form.querySelector("[data-room-preview]").replaceChildren();
    }
    update();
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const chosen = selected();
    if (!current() || !chosen || roomExchangeBusy()) return;
    const request = ++revision;
    const wanted = {runId: chosen.run.runId, snapshotId: chosen.run.snapshotId, peerId: chosen.peer.id};
    try {
      const result = await roomExchangeRequest("roomExchangePreviewHost", {runId: wanted.runId, snapshotId: wanted.snapshotId});
      if (!current() || request !== revision || !result) return;
      const next = selected();
      if (!next || next.run.runId !== wanted.runId || next.run.snapshotId !== wanted.snapshotId || next.peer.id !== wanted.peerId) return;
      preview = result;
      binding = wanted;
      form.querySelector("[data-room-preview]").innerHTML = '<p><strong>' + esc(preview.label) + '</strong></p><p class="note">' +
        esc(roomExchangeCompositionText(preview.composition)) + '</p><p class="note">' +
        esc(bhAppText("Отметь только файлы, которые разрешаешь передать этому участнику.")) + '</p><ul class="room-exchange-files">' +
        preview.files.map(file => '<li><label class="room-exchange-consent"><input type="checkbox" data-room-content value="' + file.contentId +
          '"><span>' + esc(file.path) + ' · ' + file.size + ' B</span></label></li>').join("") + '</ul>' +
        '<button type="button" class="btn main" data-room-grant>' + esc(bhAppText("Разрешить передачу выбранных файлов")) + '</button>';
      form.querySelector("[data-room-status]").textContent = "";
    } catch (error) { if (current() && request === revision) roomExchangeError(form, error); }
    finally { update(); }
  });
  form.addEventListener("click", async event => {
    if (!event.target.closest("[data-room-grant]") || !current() || roomExchangeBusy() || !preview || !valid()) return;
    const contentIds = [...new Set([...form.querySelectorAll("[data-room-content]:checked")].map(item => item.value))];
    if (contentIds.some(id => !preview.files.some(file => file.contentId === id))) return;
    const wanted = {...binding}, chosenPreview = preview;
    try {
      const reply = await roomExchangeRequest("roomExchangeGrant", {previewId: preview.previewId, revision: preview.revision,
        peerId: wanted.peerId, contentIds});
      if (!current() || preview !== chosenPreview || !valid() || !reply) return;
      const offer = reply.roomExchange.offers.find(item => item.id === reply.itemId && item.owned && item.peerId === wanted.peerId);
      if (!offer) throw Error(bhAppText("Не удалось прочитать состояние обмена."));
      closeDialog();
      notice(bhAppText("Передача разрешена"));
    } catch (error) { if (current()) roomExchangeError(form, error); }
  });
  update();
}
function showRoomOfferAcceptance(id, revision) {
  const value = roomExchangeValue(), offer = value?.offers.find(item => item.id === id && item.revision === revision && !item.owned && item.status === "offered");
  if (!offer || !value.capability.available || !roomExchangeLive() || roomExchangeBusy()) return;
  modal(bhAppText("Получить файлы"), '<form id="roomExchangeForm" class="stack room-exchange-form"><p><strong>' +
    esc(offer.label) + '</strong></p><p>' + esc(bhAppText("Выбранных файлов:")) + ' ' + offer.fileCount + '</p>' +
    (offer.executableCount ? '<label class="room-exchange-consent"><input type="checkbox" name="executable"><span>' +
      esc(bhAppText("Разрешаю получение новых исполняемых файлов из этого описания.")) + '</span></label>' : '') +
    '<label class="room-exchange-consent"><input type="checkbox" name="catalog"><span>' +
    esc(bhAppText("Разрешаю загрузку недостающих файлов из разрешённого каталога.")) + '</span></label>' +
    '<p class="note">' + esc(bhAppText("Самодельные файлы доступны только при действующем разрешении хозяина.")) + '</p>' +
    '<button type="submit" class="btn main">' + esc(bhAppText("Принять описание и получить файлы")) +
    '</button><p class="note" role="status" data-room-status></p></form>', {contentSized: true});
  const form = $("#roomExchangeForm"), navigation = navigationRequest;
  const current = () => roomExchangeCurrent(form, navigation);
  const same = () => roomExchangeLive() && roomExchangeValue()?.offers.some(item =>
    item.id === id && item.revision === revision && item.peerId === offer.peerId && item.roomId === offer.roomId && item.status === "offered");
  const update = () => {
    if (!current()) return;
    form.querySelector('[type="submit"]').disabled = roomExchangeBusy() || !same() || Boolean(offer.executableCount && !form.elements.namedItem("executable").checked);
  };
  watchRoomExchangeDialog(form, update);
  form.addEventListener("change", update);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!current() || roomExchangeBusy() || !same()) return;
    const allowExecutable = Boolean(form.elements.namedItem("executable")?.checked), allowCatalog = form.elements.namedItem("catalog").checked;
    if (offer.executableCount && !allowExecutable) return;
    try {
      const reply = await roomExchangeRequest("roomExchangeAccept", {offerId: id, revision, allowExecutable, allowCatalog});
      if (!current() || !reply) return;
      const target = reply.roomExchange.receives.find(item => item.id === reply.itemId && item.offerId === id &&
        item.revision === revision && item.peerId === offer.peerId && item.roomId === offer.roomId &&
        item.allowExecutable === allowExecutable && item.allowCatalog === allowCatalog);
      if (!target) throw Error(bhAppText("Не удалось прочитать состояние обмена."));
      closeDialog();
      await roomExchangeJob("roomExchangeReceive", {targetId: target.id});
    } catch (error) { if (current()) roomExchangeError(form, error); else notice(error.message, true); }
  });
  update();
}
function showRoomExchangeCopy(search) {
  const target = roomExchangeValue()?.receives.find(item => item.id === search.targetId && item.revision === search.revision && item.canPrepare);
  if (!target || roomExchangeBusy()) return;
  modal(bhAppText("Создать и подготовить"), '<form id="roomExchangeForm" class="stack room-exchange-form"><p>' +
    esc(bhAppText("Подготовка использует уже принятые и проверенные файлы. Исходная сборка сохраняется.")) +
    '</p><label>' + esc(bhAppText("Название")) + '<input class="field" name="name" maxlength="48" required autocomplete="off" spellcheck="false" value="' +
    esc(target.label.slice(0, 48)) + '"></label><button type="submit" class="btn main">' + esc(bhAppText("Создать и подготовить")) +
    '</button><p class="note" role="status" data-room-status></p></form>', {contentSized: true});
  const form = $("#roomExchangeForm"), navigation = navigationRequest;
  const current = () => roomExchangeCurrent(form, navigation);
  const update = () => {
    if (current()) form.querySelector('[type="submit"]').disabled = roomExchangeBusy() ||
      !roomExchangeValue()?.receives.some(item => item.id === target.id && item.revision === target.revision && item.canPrepare);
  };
  watchRoomExchangeDialog(form, update);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const name = form.elements.namedItem("name").value.trim();
    if (!current() || roomExchangeBusy() || !name || name.length > 48 || /[\u0000-\u001f\u007f]/.test(name) ||
        !roomExchangeValue()?.receives.some(item => item.id === target.id && item.revision === target.revision && item.canPrepare)) return;
    try {
      await roomExchangeJob("roomExchangePrepare", {searchJob: search.id, targetId: target.id, revision: target.revision, mode: "copy", name},
        {accepted: () => { if (current()) closeDialog(); }});
    } catch (error) { if (current()) roomExchangeError(form, error); }
  });
  update();
}
function finishRoomExchangeSearch(job) {
  const search = pendingRoomExchangeSearch;
  if (!search || search.finished || job?.id !== search.id || job.busy) return;
  search.finished = true;
  if (!search.current()) return;
  const output = search.form.querySelector("[data-room-search-results]");
  try {
    if (!job.ok || job.cancelled) throw Error(job.message || bhAppText("Поиск местных сборок отменён."));
    if (job.roomTargetId !== search.targetId || job.roomRevision !== search.revision ||
        !roomExchangeValue()?.receives.some(item => item.id === search.targetId && item.revision === search.revision && item.canPrepare))
      throw Error(bhAppText("Выбранная комната или её описание изменились. Обнови список."));
    const markup = runSnapshotCandidatesMarkup(job.roomCandidateSearch, job.sourceSnapshotId, job.id, job.guestPreparation, true);
    search.result = job.roomCandidateSearch;
    output.innerHTML = markup;
    search.form.querySelector("[data-room-status]").textContent = "";
  } catch (error) { output.replaceChildren(); roomExchangeError(search.form, error); }
}
async function showRoomExchangeSearch(target) {
  if (roomExchangeBusy() || !target.canPrepare) return;
  modal(bhAppText("Найти среди моих сборок"), '<form id="roomExchangeForm" class="stack room-exchange-form"><p><strong>' +
    esc(target.label) + '</strong></p><p class="note">' + esc(runSnapshotCandidatesNotice()) +
    '</p><div data-room-search-results></div><p role="status" class="note" data-room-status>' +
    esc(bhAppText("Подготовка…")) + '</p></form>', {contentSized: true});
  const form = $("#roomExchangeForm"), navigation = navigationRequest;
  const current = () => roomExchangeCurrent(form, navigation);
  const search = {targetId: target.id, revision: target.revision, form, current, id: null, finished: false, result: null};
  watchRoomExchangeDialog(form, () => {
    if (!current()) return;
    const available = roomExchangeValue()?.receives.some(item => item.id === target.id && item.revision === target.revision && item.canPrepare);
    for (const button of form.querySelectorAll("[data-room-prepare-existing], [data-room-prepare-copy]"))
      button.disabled = roomExchangeBusy() || !available;
  });
  form.addEventListener("submit", event => event.preventDefault());
  form.addEventListener("click", async event => {
    const button = event.target.closest("[data-room-prepare-existing], [data-room-prepare-copy]");
    if (!button || !current() || roomExchangeBusy() || !search.result ||
        !roomExchangeValue()?.receives.some(item => item.id === target.id && item.revision === target.revision && item.canPrepare)) return;
    if (button.dataset.searchJob !== search.id || button.dataset.snapshotId !== search.result.sourceSnapshotId) return;
    if (button.dataset.roomPrepareCopy) return showRoomExchangeCopy(search);
    const profileId = button.dataset.roomPrepareExisting;
    if (!search.result.rows.some(item => item.profileId === profileId && item.compositionMatch === "exact")) return;
    try {
      await roomExchangeJob("roomExchangePrepare", {searchJob: search.id, targetId: target.id, revision: target.revision, mode: "existing", profileId},
        {accepted: () => { if (current()) closeDialog(); }});
    } catch (error) { if (current()) roomExchangeError(form, error); }
  });
  try {
    await roomExchangeJob("roomExchangeSearch", {targetId: target.id, revision: target.revision}, {accepted: reply => {
      if (current()) { search.id = reply.job; pendingRoomExchangeSearch = search; }
    }});
  } catch (error) { if (current()) roomExchangeError(form, error); }
}
async function roomExchangeCardAction(action, id, revision) {
  const value = roomExchangeValue();
  if (!value || !roomExchangeId(id) || !roomExchangeRevision(revision)) return;
  if (action === "accept") return showRoomOfferAcceptance(id, revision);
  if (action === "offer") {
    const room = value.rooms.find(item => item.id === id && item.revision === revision && !item.owned && item.status === "available");
    if (!room || roomExchangeBusy() || !value.capability.available) return;
    await roomExchangeRequest("roomExchangeGetOffer", {peerId: room.peerId, roomId: id, revision});
    notice(bhAppText("Описание запрошено. Полученные сведения появятся в этой панели."));
  } else if (action === "revoke") {
    const offer = value.offers.find(item => item.id === id && item.revision === revision && item.owned && item.status !== "revoked");
    if (offer) await roomExchangeRequest("roomExchangeRevoke", {offerId: id, revision});
  } else {
    const target = value.receives.find(item => item.id === id && item.revision === revision);
    if (!target) return;
    if (action === "search") return showRoomExchangeSearch(target);
    if (action === "cancel" && !["ready", "cancelled"].includes(target.phase))
      await roomExchangeRequest("roomExchangeCancel", {targetId: id});
    if (action === "resume" && ["accepted", "interrupted"].includes(target.phase))
      await roomExchangeJob("roomExchangeResume", {targetId: id});
  }
}

const roomJoinFormat = "BlockHarborRoomJoin/1";
const roomJoinReasons = new Set(["ready", "unsupported", "adapter-unavailable", "restart-required", "steam-unavailable",
  "open-lan-required", "steam-starting", "permission-required", "preparation-required", "room-unavailable", "source-changed",
  "session-changed", "world-changed", "expired", "cancelled", "process-ended", "join-failed", "identity-mismatch", "waiting", "joined"]);
const roomJoinPhases = new Set(["requested", "launching", "awaiting-game", "authorizing", "connecting", "joined", "cancelled",
  "failed", "revoked", "disconnected"]);
const roomJoinTerminal = new Set(["joined", "cancelled", "failed", "revoked", "disconnected"]);
let roomJoinSubmission = false, roomJoinSignature = "", roomJoinDialogRefresh = null, roomJoinAcceptedState = null,
  roomJoinLease = null, roomJoinTimer = 0, roomJoinSequence = 0, roomJoinAppliedSequence = 0, roomJoinMutationVersion = 0, roomJoinVisibilityEpoch = 0;

function decodeRoomJoinState(value) {
  if (!roomExchangeFields(value, ["format", "capability", "hosts", "rooms", "joins"]) || value.format !== roomJoinFormat) return null;
  const capability = value.capability;
  if (!roomExchangeFields(capability, ["supported", "recipe", "adapter", "liveGameAcceptance", "reason"]) ||
      typeof capability.supported !== "boolean" || capability.recipe !== "minecraft-1.21.1-neoforge-21.1.267" ||
      capability.adapter !== "e4steam-0.3.8" || capability.liveGameAcceptance !== "NOT_RUN" ||
      (capability.supported ? capability.reason !== "ready" : !["unsupported", "adapter-unavailable"].includes(capability.reason))) return null;
  const lists = {}, id = roomExchangeId, revision = roomExchangeRevision, label = roomExchangeLabel;
  const hash = item => typeof item === "string" && /^[a-f0-9]{64}$/.test(item);
  for (const kind of ["hosts", "rooms", "joins"]) {
    if (!Array.isArray(value[kind]) || value[kind].length > 64) return null;
    const seen = new Set(), rows = [];
    for (const row of value[kind]) {
      const key = kind === "hosts" ? "offerId" : kind === "rooms" ? "targetId" : "id";
      if (!row || !id(row[key]) || seen.has(row[key]) || !revision(row.revision) || !label(row.label) ||
          !roomJoinReasons.has(row.reason)) return null;
      seen.add(row[key]);
      if (kind === "hosts") {
        if (!roomExchangeFields(row, ["offerId", "revision", "peerId", "label", "phase", "reason", "canGrant", "canRevoke"]) ||
            !id(row.peerId) || !["available", "granted", "unavailable"].includes(row.phase) ||
            typeof row.canGrant !== "boolean" || typeof row.canRevoke !== "boolean" ||
            row.canGrant && (row.phase !== "available" || !capability.supported) ||
            row.canRevoke && row.phase !== "granted" || row.canGrant && row.canRevoke) return null;
        rows.push({...row});
      } else if (kind === "rooms") {
        if (!roomExchangeFields(row, ["targetId", "roomId", "offerId", "revision", "peerId", "label", "snapshotId", "phase", "reason", "canJoin", "preparations"]) ||
            !id(row.roomId) || !id(row.offerId) || !id(row.peerId) || !hash(row.snapshotId) ||
            !["ready", "permission-required", "preparation-required", "unavailable", "unsupported"].includes(row.phase) ||
            typeof row.canJoin !== "boolean" || !Array.isArray(row.preparations) || row.preparations.length > 64 ||
            row.canJoin && (row.phase !== "ready" || !capability.supported || !row.preparations.length)) return null;
        const preparations = [], operations = new Set();
        for (const prepared of row.preparations) {
          if (!roomExchangeFields(prepared, ["operationId", "profileId", "label"]) || !id(prepared.operationId) ||
              !id(prepared.profileId) || !label(prepared.label) || operations.has(prepared.operationId)) return null;
          operations.add(prepared.operationId);
          preparations.push({...prepared});
        }
        rows.push({...row, preparations});
      } else {
        if (!roomExchangeFields(row, ["id", "targetId", "roomId", "revision", "operationId", "profileId", "label", "runId", "slot", "phase", "reason",
            "canCancel", "transportConnected", "gameJoined"]) ||
            !id(row.targetId) || !id(row.roomId) || !id(row.operationId) || !id(row.profileId) ||
            !(row.runId === null || id(row.runId)) || !(row.slot === null || roomExchangeCount(row.slot, 127)) ||
            (row.runId === null) !== (row.slot === null) || !roomJoinPhases.has(row.phase) ||
            ["canCancel", "transportConnected", "gameJoined"].some(name => typeof row[name] !== "boolean") ||
            row.canCancel && roomJoinTerminal.has(row.phase) || row.gameJoined !== (row.phase === "joined") ||
            row.gameJoined && (!capability.supported || !row.transportConnected || row.runId === null || row.reason !== "joined") ||
            ["cancelled", "failed", "revoked", "disconnected"].includes(row.phase) && row.transportConnected) return null;
        rows.push({...row});
      }
    }
    lists[kind] = rows;
  }
  return {format: roomJoinFormat, capability: {...capability}, ...lists};
}
function hasRoomJoin() {
  return hasRoomFeatures() && Object.hasOwn(state, "roomJoin");
}
function beginRoomJoinStateRequest() {
  return {started: runWorldObservationNow(), sequence: ++roomJoinSequence, mutation: roomJoinMutationVersion, visibility: roomJoinVisibilityEpoch};
}
function roomJoinLive() {
  const now = runWorldObservationNow();
  return Boolean(!document.hidden && roomJoinLease && roomJoinLease.mutation === roomJoinMutationVersion &&
    roomJoinLease.visibility === roomJoinVisibilityEpoch && Number.isFinite(now) && now >= roomJoinLease.started && now < roomJoinLease.expires);
}
function roomJoinValue() {
  return hasRoomJoin() ? decodeRoomJoinState(roomJoinAcceptedState) : null;
}
function invalidateRoomJoin(rejectPending = false) {
  if (rejectPending) roomJoinVisibilityEpoch++;
  clearTimeout(roomJoinTimer);
  roomJoinTimer = 0;
  roomJoinLease = null;
  updateRoomJoinState();
}
function acceptRoomJoinState(payload, request) {
  if (!request || request.mutation !== roomJoinMutationVersion || request.visibility !== roomJoinVisibilityEpoch ||
      request.sequence < roomJoinAppliedSequence) return false;
  roomJoinAppliedSequence = request.sequence;
  clearTimeout(roomJoinTimer);
  roomJoinTimer = 0;
  roomJoinLease = null;
  roomJoinAcceptedState = hasRoomJoin() && Object.hasOwn(payload || {}, "roomJoin") ? decodeRoomJoinState(payload.roomJoin) : null;
  const now = runWorldObservationNow(), expires = request.started + 5000;
  if (roomJoinAcceptedState && !document.hidden && Number.isFinite(request.started) && Number.isFinite(now) && now >= request.started && now < expires) {
    const lease = {started: request.started, expires, mutation: request.mutation, visibility: request.visibility};
    roomJoinLease = lease;
    const expire = () => {
      if (roomJoinLease !== lease) return;
      const current = runWorldObservationNow();
      if (!Number.isFinite(current) || current < request.started || current >= expires) invalidateRoomJoin();
      else roomJoinTimer = setTimeout(expire, expires - current);
    };
    expire();
  }
  updateRoomJoinState();
  return Boolean(roomJoinAcceptedState);
}
function acceptRoomJoinMutation(payload, request) {
  // Reads that began before or during this mutation cannot overwrite its result.
  roomJoinMutationVersion++;
  return acceptRoomJoinState(payload, {...request, sequence: ++roomJoinSequence, mutation: roomJoinMutationVersion});
}
function failRoomJoinState(request) {
  if (!request || request.mutation !== roomJoinMutationVersion || request.visibility !== roomJoinVisibilityEpoch ||
      request.sequence < roomJoinAppliedSequence) return;
  roomJoinAppliedSequence = request.sequence;
  invalidateRoomJoin();
}
function roomJoinOtherWork() {
  return Boolean(state?.job?.busy) || selectingBuild || Boolean(pendingPlayJob) || roomExchangeSubmission ||
    runSnapshotPreparationBusy() || runSnapshotCandidateRecheckBusy() || runSnapshotCopySubmission || runSnapshotCandidatesSubmission ||
    Boolean(pendingRunSnapshotCopy) || Boolean(pendingRunSnapshotCandidates);
}
function roomJoinBusy() {
  return roomJoinSubmission || playSubmission || roomJoinOtherWork();
}
function roomJoinNeedsPoll() {
  const value = roomJoinValue();
  return Boolean(value && (value.hosts.length || value.rooms.length || value.joins.some(row => !roomJoinTerminal.has(row.phase))));
}
function roomJoinReasonText(reason) {
  const messages = {
    ready: "", waiting: "Ожидаем подтверждения игры…", joined: "", cancelled: "Подключение отменено",
    unsupported: "Вход через лаунчер пока недоступен для этой сборки.",
    "adapter-unavailable": "Для входа нужен компонент выбранной версии. Обнови лаунчер.",
    "restart-required": "Компонент входа станет доступен после перезапуска Minecraft.",
    "steam-unavailable": "Подключи Steam в блоке обмена и обнови миры.",
    "open-lan-required": "Открой этот мир для сети через меню Minecraft и выбери доступ Steam «Для друзей».",
    "steam-starting": "Steam готовит соединение. Подожди немного.",
    "permission-required": "Нужно разрешение хозяина",
    "preparation-required": "Подготовь сборку для этого мира",
    "room-unavailable": "Эта комната больше недоступна. Обнови миры.",
    "source-changed": "Состав мира изменился. Получи его описание заново.",
    "session-changed": "Соединение обновилось. Нужно новое разрешение хозяина.",
    "world-changed": "Мир был закрыт или заменён. Выбери актуальную комнату.",
    expired: "Срок разрешения истёк. Попроси новое разрешение.",
    "process-ended": "Minecraft завершился.",
    "join-failed": "Не удалось подключиться",
    "identity-mismatch": "Не удалось подтвердить игровую личность для этой комнаты."
  };
  return messages[reason] ? bhAppText(messages[reason]) : "";
}
function roomJoinPhaseText(row, live = roomJoinLive()) {
  if (!live && (!roomJoinTerminal.has(row.phase) || row.phase === "joined")) return bhAppText("Состояние подключения нужно обновить.");
  if (row.phase === "connecting" && row.transportConnected) return bhAppText("Соединение установлено. Ожидаем входа в мир…");
  return bhAppText({requested: "Проверяем сборку и комнату…", launching: "Запускаем Minecraft…", "awaiting-game": "Ожидаем готовности игры…",
    authorizing: "Подтверждаем разрешение хозяина…", connecting: "Подключаемся к выбранному миру…", joined: "Вход в мир подтверждён",
    cancelled: "Подключение отменено", failed: "Не удалось подключиться", revoked: "Разрешение на вход отозвано",
    disconnected: "Соединение с миром завершено"}[row.phase]);
}
function roomJoinButton(action, id, revision, label, icon, disabled = false) {
  return '<button type="button" class="btn" data-room-join="' + action + '" data-room-join-id="' + id + '" data-room-join-revision="' + revision + '"' +
    (disabled ? ' disabled' : '') + '>' + ic(icon) + esc(bhAppText(label)) + '</button>';
}
function roomJoinPeerName(id) {
  return roomExchangeValue()?.peers.find(peer => peer.id === id)?.name || bhAppText("Участник");
}
function roomJoinPreparedTarget(row) {
  return roomExchangeValue()?.receives.find(target => target.id === row.targetId && target.revision === row.revision &&
    target.roomId === row.roomId && target.offerId === row.offerId && target.peerId === row.peerId && target.canPrepare);
}
function roomJoinPanel() {
  if (!hasRoomJoin()) return "";
  const value = roomJoinValue(), live = roomJoinLive(), busy = roomJoinBusy();
  let body = '<div class="line"><h3 id="roomJoinTitle">' + esc(bhAppText("Миры друзей")) + '</h3>' +
    '<button type="button" class="btn" data-act="refreshRoomJoin"' + (busy || !value ? ' disabled' : '') + '>' +
    ic("refresh") + esc(bhAppText("Обновить миры")) + '</button></div>';
  if (!value) return '<section class="panel room-join" aria-labelledby="roomJoinTitle">' + body +
    '<p class="note" role="status">' + esc(bhAppText("Не удалось прочитать состояние входа в мир.")) + '</p></section>';
  const explanation = !value.capability.supported ? roomJoinReasonText(value.capability.reason)
    : !live ? bhAppText("Состояние подключения нужно обновить.") : "";
  if (explanation) body += '<p class="note" data-room-join-status role="status">' + esc(explanation) + '</p>';
  const rooms = value.rooms.map(row => {
    const phaseText = {ready: "Сборка готова к входу", "permission-required": "Нужно разрешение хозяина",
      "preparation-required": "Подготовь сборку для этого мира", unavailable: "Актуальность комнаты не подтверждена", unsupported: "Недоступно"}[row.phase];
    const reason = roomJoinReasonText(row.reason);
    return '<li class="room-exchange-card" data-room-join-target="' + row.targetId + '"><strong>' + esc(row.label) + '</strong><p>' +
      esc(roomJoinPeerName(row.peerId)) + '</p><p role="status">' + esc(live ? bhAppText(phaseText) : bhAppText("Состояние подключения нужно обновить.")) + '</p>' +
      (reason && reason !== bhAppText(phaseText) ? '<p class="note">' + esc(reason) + '</p>' : '') + '<div class="actions">' +
      (roomJoinPreparedTarget(row) ? roomJoinButton("prepare", row.targetId, row.revision, "Подготовить сборку", "search", busy) : '') +
      roomJoinButton("start", row.targetId, row.revision, "Запустить и подключиться", "play", busy || !live || !row.canJoin) + '</div></li>';
  }).join("");
  body += rooms ? '<ul class="room-exchange-list room-join-rooms">' + rooms + '</ul>' :
    '<p class="note">' + esc(bhAppText("Нет подготовленных комнат для входа.")) + '</p>';
  if (value.hosts.length) body += '<h4>' + esc(bhAppText("Разрешения на вход")) + '</h4><p class="note">' +
    esc(bhAppText("Передача файлов и вход в мир разрешаются отдельно.")) + '</p><ul class="room-exchange-list room-join-hosts">' +
    value.hosts.map(row => '<li class="room-exchange-card" data-room-join-offer="' + row.offerId + '"><strong>' + esc(row.label) + '</strong><p>' +
      esc(roomJoinPeerName(row.peerId)) + '</p><p role="status">' + esc(!live ? bhAppText("Состояние подключения нужно обновить.")
        : row.phase === "granted" ? bhAppText("Разрешение на вход выдано") : roomJoinReasonText(row.reason)) + '</p><div class="actions">' +
      (row.canRevoke ? roomJoinButton("revoke", row.offerId, row.revision, "Отозвать разрешение на вход", "close", roomJoinSubmission)
        : roomJoinButton("grant", row.offerId, row.revision, "Разрешить вход", "users", busy || !live || !row.canGrant)) + '</div></li>').join("") + '</ul>';
  if (value.joins.length) body += '<h4>' + esc(bhAppText("Подключения")) + '</h4><ul class="room-exchange-list room-join-operations">' +
    value.joins.map(row => {
      const profile = state.profiles?.find(item => item.id === row.profileId), reason = roomJoinReasonText(row.reason);
      return '<li class="room-exchange-card" data-room-join-operation="' + row.id + '"><strong>' + esc(row.label) + '</strong><p>' +
        esc(profile?.name || bhAppText("Подготовленная сборка")) + (row.slot === null ? '' : ' · ' + esc(bhAppText("Окно")) + ' ' + (row.slot + 1)) +
        '</p><p data-room-join-phase="' + row.phase + '" role="status">' + esc(roomJoinPhaseText(row, live)) + '</p>' +
        (reason && reason !== roomJoinPhaseText(row, live) ? '<p class="note">' + esc(reason) + '</p>' : '') +
        (row.canCancel ? '<div class="actions">' + roomJoinButton("cancel", row.id, row.revision, "Отменить подключение", "close", roomJoinSubmission) + '</div>' : '') + '</li>';
    }).join("") + '</ul>';
  return '<section class="panel room-join" aria-labelledby="roomJoinTitle">' + body + '</section>';
}
function updateRoomJoinState() {
  if (!hasRoomJoin()) return;
  const signature = JSON.stringify([roomJoinValue(), roomJoinLive(), roomJoinBusy(), roomJoinSubmission, state?.profiles, roomExchangeValue()]);
  if (signature !== roomJoinSignature) {
    roomJoinSignature = signature;
    const host = document.querySelector('[data-room-join-root]');
    if (view === "friends" && host) host.innerHTML = roomJoinPanel();
  }
  roomJoinDialogRefresh?.();
  globalThis.FriendConnectUI?.update();
}
async function roomJoinRequest(action, data = {}) {
  if (!hasRoomJoin() || roomJoinSubmission) return null;
  roomJoinSubmission = true;
  roomJoinMutationVersion++;
  const request = beginRoomJoinStateRequest(), generation = acceptedJobGeneration;
  updateRoomJoinState();
  try {
    const reply = await act(action, data);
    if (!roomExchangeFields(reply, ["roomJoin", "itemId"]) || !(reply.itemId === null || roomExchangeId(reply.itemId)) ||
        !decodeRoomJoinState(reply.roomJoin)) throw Error(bhAppText("Не удалось выполнить действие подключения."));
    if (generation !== acceptedJobGeneration) return null;
    acceptRoomJoinMutation(reply, request);
    return reply;
  } catch (error) { invalidateRoomJoin(); throw error;
  } finally { roomJoinSubmission = false; updateRoomJoinState(); schedulePoll(); }
}
function roomJoinDialogCurrent(form, navigation) {
  return hasRoomJoin() && view === "friends" && navigationRequest === navigation && form?.isConnected &&
    $("#roomJoinForm") === form && $("#dialog").open;
}
function showRoomJoinStart(targetId, revision) {
  const selected = roomJoinValue()?.rooms.find(row => row.targetId === targetId && row.revision === revision);
  if (!selected?.canJoin || !roomJoinLive() || roomJoinBusy()) return;
  const binding = {targetId, revision, roomId: selected.roomId, offerId: selected.offerId, peerId: selected.peerId, snapshotId: selected.snapshotId};
  modal(bhAppText("Войти в мир"), '<form id="roomJoinForm" class="stack room-exchange-form room-join-form"><p><strong>' + esc(selected.label) +
    '</strong><br>' + esc(roomJoinPeerName(selected.peerId)) + '</p><label>' + esc(bhAppText("Выбери подготовленную сборку")) +
    '<select name="preparation" class="field">' + selected.preparations.map(row => '<option value="' + row.operationId + '">' + esc(row.label) + '</option>').join("") +
    '</select></label><p class="note">' + esc(bhAppText("Minecraft запустится и подключится только к этому миру.")) +
    '</p><button type="submit" class="btn main">' + ic("play") + esc(bhAppText("Запустить и подключиться")) +
    '</button><p data-room-join-status role="status" aria-live="polite"></p></form>', {contentSized: true});
  const form = $("#roomJoinForm"), navigation = navigationRequest, current = () => roomJoinDialogCurrent(form, navigation);
  let failure = "";
  const chosen = () => {
    const room = roomJoinValue()?.rooms.find(row => Object.keys(binding).every(key => row[key] === binding[key]));
    return roomJoinLive() && room?.canJoin ? room.preparations.find(row => row.operationId === form.elements.namedItem("preparation").value) : null;
  };
  const update = () => {
    if (!current()) return;
    form.querySelector('[type="submit"]').disabled = roomJoinBusy() || !chosen();
    form.querySelector('[data-room-join-status]').textContent = failure || (!chosen() ? bhAppText("Эта комната больше недоступна. Обнови миры.") : "");
  };
  roomJoinDialogRefresh = update;
  whenDialogClosed($("#dialog"), form, () => { if (roomJoinDialogRefresh === update) roomJoinDialogRefresh = null; });
  form.addEventListener("change", update);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const prepared = chosen();
    if (!current() || !prepared || roomJoinBusy()) return;
    failure = "";
    const wanted = {...prepared}, generation = acceptedJobGeneration;
    const stillChosen = () => current() && chosen()?.operationId === wanted.operationId && chosen()?.profileId === wanted.profileId;
    roomJoinSubmission = true;
    playSubmission = true;
    updatePlayButtons(); updateRunSnapshotCopyButtons(); updateRoomJoinState();
    try {
      await window.LanguageUI?.flushPending();
      await window.SettingsUI?.flushSettings();
      await window.ProfileUI?.flushProfile();
      if (!stillChosen() || generation !== acceptedJobGeneration || roomJoinOtherWork()) return;
      roomJoinMutationVersion++;
      const request = beginRoomJoinStateRequest();
      await runJob("roomJoinStart", {targetId, revision, operationId: wanted.operationId, profileId: wanted.profileId}, {
        roomJoinRequest: request, roomJoinBinding: binding,
        accepted: () => { if (current()) closeDialog(); },
      });
    } catch (error) {
      if (current()) { failure = error.message || bhAppText("Не удалось выполнить действие подключения."); update(); }
      else notice(error.message || bhAppText("Не удалось выполнить действие подключения."), true);
    } finally { roomJoinSubmission = false; playSubmission = false; updatePlayButtons(); updateRunSnapshotCopyButtons(); updateRoomJoinState(); }
  });
  update();
}
async function roomJoinCardAction(action, id, revision) {
  const value = roomJoinValue();
  if (!value || !roomExchangeId(id) || !roomExchangeRevision(revision) || roomJoinSubmission) return;
  if (action === "grant" || action === "revoke") {
    const host = value.hosts.find(row => row.offerId === id && row.revision === revision);
    if (!host || (action === "grant" ? !host.canGrant || !roomJoinLive() || roomJoinBusy() : !host.canRevoke)) return;
    await roomJoinRequest(action === "grant" ? "roomJoinGrant" : "roomJoinRevoke", {offerId: id, revision});
  } else if (action === "start") {
    return showRoomJoinStart(id, revision);
  } else if (action === "prepare") {
    const room = value.rooms.find(row => row.targetId === id && row.revision === revision), target = room && roomJoinPreparedTarget(room);
    if (target && !roomJoinBusy()) return showRoomExchangeSearch(target);
  } else if (action === "cancel") {
    const operation = value.joins.find(row => row.id === id && row.revision === revision && row.canCancel);
    if (operation) await roomJoinRequest("roomJoinCancel", {joinId: id});
  }
}

function friendsView() {
  const enabled = hasRoomFeatures();
  const body = enabled && globalThis.FriendConnectUI ? globalThis.FriendConnectUI.render() :
    '<p class="empty">' + esc(bhAppText("Приглашений пока нет.")) + '</p>';
  return head(bhAppText("Миры друзей"), btn("openSteam", bhAppText("Открыть Steam"), "users")) +
    '<div class="friends-panels"><div data-friend-root>' + body + '</div>' +
    (enabled ? '<div data-room-tcp-root data-contextual="true">' +
      (globalThis.RoomTcpUI?.render(true) || "") + '</div>' : '') + '</div>';
}
const roomAppearanceFormat = "BlockHarborRoomAppearance/1";
const roomAppearancePhases = new Set(["preparing", "waiting-game", "ready-local", "waiting-membership", "room-active", "unavailable", "ended"]);
const roomAppearanceReasons = new Set(["ready", "waiting", "permission-required", "room-unavailable", "process-ended", "source-changed",
  "world-changed", "identity-mismatch", "adapter-unavailable", "unsupported", "revision-conflict", "cache-unavailable"]);
let roomAppearanceAcceptedState = null, roomAppearanceLease = null, roomAppearanceTimer = 0, roomAppearanceSequence = 0,
  roomAppearanceAppliedSequence = 0, roomAppearanceMutationVersion = 0, roomAppearanceVisibilityEpoch = 0,
  roomAppearanceSubmission = false, roomAppearanceSignature = "", roomAppearanceDialogRefresh = null;
const roomAppearanceRetired = new Set();
const roomAppearanceResets = new Map();
function decodeRoomAppearanceState(value) {
  const exact = roomExchangeFields, id = roomExchangeId, revision = roomExchangeRevision;
  const hash = item => typeof item === "string" && /^[a-f0-9]{64}$/.test(item);
  const digest = item => item === null || hash(item), model = item => ["classic", "slim"].includes(item);
  if (!exact(value, ["format", "capability", "main", "sessions", "wardrobe"]) || value.format !== roomAppearanceFormat) return null;
  const capability = value.capability, main = value.main;
  if (!exact(capability, ["supported", "reason", "recipe", "adapter", "liveGameAcceptance"]) ||
      typeof capability.supported !== "boolean" || capability.recipe !== "minecraft-1.21.1-neoforge-21.1.267" ||
      capability.adapter !== "e4steam-0.3.8" || capability.liveGameAcceptance !== "NOT_RUN" ||
      (capability.supported ? capability.reason !== "ready" : !["unsupported", "adapter-unavailable"].includes(capability.reason)) ||
      !exact(main, ["revision", "digest", "model", "publicSharingEnabled"]) || !hash(main.revision) ||
      !digest(main.digest) || !model(main.model) || typeof main.publicSharingEnabled !== "boolean" ||
      !Array.isArray(value.sessions) || value.sessions.length > 128 || !Array.isArray(value.wardrobe) || value.wardrobe.length > 80) return null;
  const sessions = [], wardrobe = [], runs = new Set(), identities = new Set(), skins = new Set();
  for (const row of value.sessions) {
    if (!exact(row, ["runId", "profileId", "slot", "appearanceSessionId", "revision", "appliedRevision", "source", "skinId", "digest",
        "model", "sharing", "phase", "reason", "roomJoined", "canSelect", "canMakeMain"]) ||
        !id(row.runId) || runs.has(row.runId) || !id(row.profileId) || !roomExchangeCount(row.slot, 127) ||
        !id(row.appearanceSessionId) || identities.has(row.appearanceSessionId) || !revision(row.revision) ||
        !roomExchangeCount(row.appliedRevision, row.revision) || !["main-at-start", "launcher", "game"].includes(row.source) ||
        !(row.skinId === null || row.skinId === "main" || id(row.skinId)) || !digest(row.digest) || !model(row.model) ||
        !["local", "room"].includes(row.sharing) || !roomAppearancePhases.has(row.phase) || !roomAppearanceReasons.has(row.reason) ||
        ["roomJoined", "canSelect", "canMakeMain"].some(key => typeof row[key] !== "boolean") ||
        (row.canSelect || row.canMakeMain) && (!capability.supported || ["unavailable", "ended"].includes(row.phase)) ||
        row.canMakeMain && row.digest === null) return null;
    runs.add(row.runId); identities.add(row.appearanceSessionId); sessions.push({...row});
  }
  for (const row of value.wardrobe) {
    if (!exact(row, ["id", "name", "digest", "model"]) || !id(row.id) || skins.has(row.id) ||
        !roomExchangeLabel(row.name) || Array.from(row.name).length > 60 || !hash(row.digest) || !model(row.model)) return null;
    skins.add(row.id); wardrobe.push({...row});
  }
  return {format: roomAppearanceFormat, capability: {...capability}, main: {...main}, sessions, wardrobe};
}
function hasRoomAppearance() {
  return hasRoomFeatures() && Object.hasOwn(state, "roomAppearance");
}
function beginRoomAppearanceStateRequest() {
  return {started: runWorldObservationNow(), sequence: ++roomAppearanceSequence,
    mutation: roomAppearanceMutationVersion, visibility: roomAppearanceVisibilityEpoch};
}
function roomAppearanceLive() {
  const now = runWorldObservationNow();
  return Boolean(!document.hidden && roomAppearanceLease && roomAppearanceLease.mutation === roomAppearanceMutationVersion &&
    roomAppearanceLease.visibility === roomAppearanceVisibilityEpoch && Number.isFinite(now) &&
    now >= roomAppearanceLease.started && now < roomAppearanceLease.expires);
}
function roomAppearanceValue() {
  return hasRoomAppearance() ? decodeRoomAppearanceState(roomAppearanceAcceptedState) : null;
}
function invalidateRoomAppearance(rejectPending = false) {
  if (rejectPending) roomAppearanceVisibilityEpoch++;
  clearTimeout(roomAppearanceTimer); roomAppearanceTimer = 0; roomAppearanceLease = null;
  updateRoomAppearanceState();
}
function acceptRoomAppearanceState(payload, request) {
  if (!request || request.mutation !== roomAppearanceMutationVersion || request.visibility !== roomAppearanceVisibilityEpoch ||
      request.sequence < roomAppearanceAppliedSequence) return false;
  const value = hasRoomAppearance() && Object.hasOwn(payload || {}, "roomAppearance") ? decodeRoomAppearanceState(payload.roomAppearance) : null;
  const previous = roomAppearanceValue(), binding = row => row.runId + ":" + row.appearanceSessionId;
  const reset = row => row.appliedRevision === 0 && ["preparing", "waiting-game", "unavailable", "ended"].includes(row.phase);
  const origin = request.originSequence ?? request.sequence;
  // A delayed acknowledgement cannot resurrect a closed window or roll back
  // a newer in-game selection that a poll has already observed.
  if (value?.sessions.some(row => {
    const old = previous?.sessions.find(item => binding(item) === binding(row));
    return roomAppearanceRetired.has(binding(row)) || (roomAppearanceResets.get(binding(row)) ?? 0) > origin ||
      old && (row.revision < old.revision || row.appliedRevision < old.appliedRevision && !reset(row) ||
      old.phase === "ended" && row.phase !== "ended");
  })) { invalidateRoomAppearance(); return false; }
  roomAppearanceAppliedSequence = request.sequence;
  clearTimeout(roomAppearanceTimer); roomAppearanceTimer = 0; roomAppearanceLease = null;
  if (value && previous) for (const row of previous.sessions) {
    if (!value.sessions.some(item => binding(item) === binding(row))) roomAppearanceRetired.add(binding(row));
    const next = value.sessions.find(item => binding(item) === binding(row));
    // Returning to the menu clears the genuine game's acknowledgement without
    // discarding this window's desired selection. Only a later observation may
    // confirm it again; an earlier in-flight mutation cannot restore that ACK.
    if (next && row.appliedRevision > 0 && reset(next)) roomAppearanceResets.set(binding(row), request.sequence);
  }
  while (roomAppearanceRetired.size > 512) roomAppearanceRetired.delete(roomAppearanceRetired.values().next().value);
  while (roomAppearanceResets.size > 512) roomAppearanceResets.delete(roomAppearanceResets.keys().next().value);
  roomAppearanceAcceptedState = value;
  const now = runWorldObservationNow(), expires = request.started + 5000;
  if (value && !document.hidden && Number.isFinite(request.started) && Number.isFinite(now) && now >= request.started && now < expires) {
    const lease = {started: request.started, expires, mutation: request.mutation, visibility: request.visibility};
    roomAppearanceLease = lease;
    const expire = () => {
      if (roomAppearanceLease !== lease) return;
      const current = runWorldObservationNow();
      if (!Number.isFinite(current) || current < request.started || current >= expires) invalidateRoomAppearance();
      else roomAppearanceTimer = setTimeout(expire, expires - current);
    };
    expire();
  }
  updateRoomAppearanceState();
  return Boolean(value);
}
function failRoomAppearanceState(request) {
  if (!request || request.mutation !== roomAppearanceMutationVersion || request.visibility !== roomAppearanceVisibilityEpoch ||
      request.sequence < roomAppearanceAppliedSequence) return;
  roomAppearanceAppliedSequence = request.sequence;
  invalidateRoomAppearance();
}
function roomAppearanceSession(binding) {
  return roomAppearanceValue()?.sessions.find(row => row.runId === binding.runId && row.appearanceSessionId === binding.appearanceSessionId &&
    row.revision === binding.expectedRevision);
}
function roomAppearanceLabel(row) {
  return (state.profiles?.find(profile => profile.id === row.profileId)?.name || bhAppText("Minecraft")) + " · " + bhAppText("Окно") + " " + (row.slot + 1);
}
function roomAppearanceSkinLabel(row, value = roomAppearanceValue()) {
  return value?.wardrobe.find(skin => skin.digest === row.digest && skin.model === row.model)?.name ||
    bhAppText(row.digest === null ? "Стандартный скин" : row.source === "game" ? "Скин выбран в игре" : "Скин этого окна");
}
function roomAppearancePhaseText(row, live = roomAppearanceLive()) {
  if (!live) return bhAppText("Состояние внешности нужно обновить.");
  if (row.phase === "ended") return bhAppText("Окно Minecraft закрыто.");
  if (row.phase === "unavailable") return bhAppText("Смена внешности для этого окна недоступна.");
  if (row.phase === "preparing" || row.phase === "waiting-game") return bhAppText("Ожидаем готовности игры…");
  return bhAppText(row.appliedRevision === row.revision && row.appliedRevision > 0 ? "Игра подтвердила скин" : "Ожидаем подтверждения скина игрой…");
}
function roomAppearanceReasonText(reason) {
  const messages = {unsupported: "Смена внешности пока недоступна для этой сборки.",
    "adapter-unavailable": "Смена внешности пока недоступна для этой сборки.",
    "permission-required": "Ожидаем разрешения на передачу скина в комнате.",
    "room-unavailable": "Комната недоступна. Скин остаётся в этом окне.",
    "process-ended": "Окно Minecraft закрыто.", "source-changed": "Состав запуска изменился. Обнови состояние внешности.",
    "world-changed": "Мир изменился. Ожидаем подтверждения новой комнаты.",
    "identity-mismatch": "Не удалось подтвердить игровую личность для этой комнаты.",
    "revision-conflict": "Скин или окно изменились. Выбери действие заново.",
    "cache-unavailable": "Не удалось прочитать скин. Выбери его заново."};
  return messages[reason] ? bhAppText(messages[reason]) : "";
}
function roomAppearanceButton(action, row, label, icon, disabled) {
  return '<button type="button" class="btn" data-room-appearance="' + action + '" data-appearance-run="' + row.runId +
    '" data-appearance-session="' + row.appearanceSessionId + '" data-appearance-revision="' + row.revision + '"' +
    (disabled ? ' disabled' : '') + '>' + ic(icon) + esc(bhAppText(label)) + '</button>';
}
function roomAppearancePanel(compact = view === "friends") {
  if (!hasRoomAppearance()) return "";
  const value = roomAppearanceValue(), live = roomAppearanceLive(), busy = roomAppearanceSubmission;
  let body = '<div class="line"><h3 id="roomAppearanceTitle">' + esc(bhAppText("Внешность игровых окон")) + '</h3>' +
    '<button type="button" class="btn" data-act="refreshRoomAppearance"' + (busy ? ' disabled' : '') + '>' +
    ic("refresh") + esc(bhAppText("Обновить внешность")) + '</button></div>';
  if (!value) body += '<p class="note" role="status">' + esc(bhAppText("Состояние внешности нужно обновить.")) + '</p>';
  else {
    body += '<p class="note">' + esc(bhAppText(compact ? "Скины окон настраиваются в профиле." :
      "Основной скин используется при новых запусках. Скин окна меняется отдельно и сохраняется основным только по твоему действию.")) + '</p>';
    if (!compact) body += '<p class="note" data-appearance-setup>' +
      esc(bhAppText("Для этого режима сначала подключи Steam в панели комнат, затем запусти поддерживаемую сборку и войди в мир.")) + '</p>';
    if (!value.capability.supported) body += '<p class="note" role="status">' + esc(roomAppearanceReasonText(value.capability.reason)) + '</p>';
    if (!value.sessions.length) body += '<p class="note">' + esc(bhAppText("Запусти поддерживаемую сборку, чтобы выбрать скин для отдельного окна.")) + '</p>';
    else body += '<ul class="room-appearance-list">' + value.sessions.map(row => {
      const reason = roomAppearanceReasonText(row.reason), scope = row.sharing === "local" ? "Только на этом устройстве" :
        row.roomJoined && row.phase === "room-active" ? "Передача участникам комнаты включена" : "Передача ожидает подтверждения комнаты";
      return '<li class="room-appearance-card" data-appearance-window="' + row.runId + '"><strong>' + esc(roomAppearanceLabel(row)) + '</strong>' +
        '<p>' + esc(roomAppearanceSkinLabel(row, value)) + ' · ' + (row.model === "slim" ? 'Slim' : 'Classic') + '</p>' +
        '<p data-appearance-phase="' + row.phase + '" role="status">' + esc(roomAppearancePhaseText(row, live)) + '</p>' +
        '<p class="note" data-appearance-scope>' + esc(bhAppText(scope)) + '</p>' +
        (!compact && reason && reason !== roomAppearancePhaseText(row, live) ? '<p class="note">' + esc(reason) + '</p>' : '') +
        (compact ? '' : '<div class="actions">' + roomAppearanceButton("select", row, "Выбрать для этого окна", "image", busy || !live || !row.canSelect) +
          roomAppearanceButton("make-main", row, "Сделать основным", "check", busy || !live || !row.canMakeMain) + '</div>' +
          '<label class="inline-check room-appearance-sharing"><input type="checkbox" data-appearance-sharing data-appearance-run="' + row.runId +
          '" data-appearance-session="' + row.appearanceSessionId + '" data-appearance-revision="' + row.revision + '"' +
          (row.sharing === "room" ? ' checked' : '') + (busy || !live || !value.capability.supported || ["ended", "unavailable"].includes(row.phase) ? ' disabled' : '') +
          '>' + esc(bhAppText("Передавать скин участникам комнаты")) + '</label>') + '</li>';
    }).join("") + '</ul>';
    body += compact ? '<div class="actions"><button type="button" class="btn" data-view="profile">' + ic("user") +
      esc(bhAppText("Настроить внешность")) + '</button></div>' : '<p class="note room-appearance-privacy">' +
      esc(bhAppText("Передача скина окна участникам комнаты включается отдельно. Публичная публикация основного скина по нику управляется в настройках.")) + '</p>';
  }
  return '<section class="panel room-appearance" aria-labelledby="roomAppearanceTitle">' + body + '</section>';
}
function roomSkinConsent() {
  const value = roomAppearanceValue();
  if (!value?.capability.supported) return "";
  const active = value.sessions.filter(row => row.canSelect && !["ended", "unavailable"].includes(row.phase));
  return active.map(row => '<label class="inline-check room-appearance-sharing"><input type="checkbox" data-appearance-sharing data-appearance-run="' + row.runId +
    '" data-appearance-session="' + row.appearanceSessionId + '" data-appearance-revision="' + row.revision + '"' +
    (row.sharing === "room" ? ' checked' : '') + (roomAppearanceSubmission || !roomAppearanceLive() ? ' disabled' : '') +
    '>' + esc(bhAppText("Передавать скин участникам комнаты")) + (active.length > 1 ? ' · ' + esc(roomAppearanceLabel(row)) : '') + '</label>').join("");
}
function updateRoomAppearanceState() {
  if (!hasRoomAppearance()) return;
  const signature = JSON.stringify([roomAppearanceValue(), roomAppearanceLive(), roomAppearanceSubmission, view, state?.profiles]);
  if (signature !== roomAppearanceSignature) {
    roomAppearanceSignature = signature;
    const host = document.querySelector('[data-room-appearance-root]');
    if (view === "friends" && host) host.innerHTML = roomAppearancePanel(true);
    const consent = document.querySelector('[data-room-skin-consent]');
    if (view === "profile" && consent) consent.innerHTML = roomSkinConsent();
  }
  roomAppearanceDialogRefresh?.();
}
async function roomAppearanceRequest(action, data = {}) {
  if (!hasRoomAppearance() || roomAppearanceSubmission) return null;
  roomAppearanceSubmission = true; roomAppearanceMutationVersion++;
  const request = beginRoomAppearanceStateRequest();
  updateRoomAppearanceState();
  try {
    const reply = await act(action, data);
    if (!roomExchangeFields(reply, ["ok", "roomAppearance"]) || reply.ok !== true || !decodeRoomAppearanceState(reply.roomAppearance))
      throw Error(bhAppText("Не удалось изменить внешность этого окна."));
    if (request.visibility !== roomAppearanceVisibilityEpoch || request.mutation !== roomAppearanceMutationVersion) return null;
    roomAppearanceMutationVersion++;
    return acceptRoomAppearanceState(reply, {...request, originSequence: request.sequence,
      sequence: ++roomAppearanceSequence, mutation: roomAppearanceMutationVersion}) ? reply : null;
  } catch (error) { invalidateRoomAppearance(); throw error;
  } finally { roomAppearanceSubmission = false; updateRoomAppearanceState(); schedulePoll(); }
}
function roomAppearanceDialogCurrent(form, navigation) {
  return hasRoomAppearance() && view === "profile" && navigation === navigationRequest && form?.isConnected &&
    $("#roomAppearanceForm") === form && $("#dialog").open;
}
function showRoomAppearanceDialog(action, runId, appearanceSessionId, expectedRevision) {
  const binding = {runId, appearanceSessionId, expectedRevision}, row = roomAppearanceSession(binding), value = roomAppearanceValue();
  if (!row || !roomAppearanceLive() || roomAppearanceSubmission || !["select", "make-main"].includes(action) ||
      !(action === "select" ? row.canSelect : row.canMakeMain)) return;
  const mainRevision = value.main.revision, choices = value.wardrobe.map(skin => ({...skin}));
  const title = action === "select" ? "Выбрать для этого окна" : "Сделать основным";
  let body = '<form id="roomAppearanceForm" class="stack room-appearance-form"><p><strong>' + esc(roomAppearanceLabel(row)) + '</strong></p>';
  if (action === "select") body += '<label>' + esc(bhAppText("Скин этого окна")) + '<select class="field" name="skin">' +
    '<option value="main">' + esc(bhAppText("Основной скин")) + '</option>' + choices.map(skin => '<option value="' + skin.id + '"' +
      (skin.id === row.skinId ? ' selected' : '') + '>' + esc(skin.name) + ' · ' + (skin.model === "slim" ? 'Slim' : 'Classic') + '</option>').join("") +
    '</select></label><p class="note">' + esc(bhAppText("Выбор изменит только это окно. Другие окна и основной скин сохранят свой выбор.")) + '</p>';
  else body += '<p>' + esc(roomAppearanceSkinLabel(row, value)) + '</p><p class="note">' +
    esc(bhAppText("Этот скин станет основным для следующих запусков. Другие открытые окна сохранят свой скин.")) + '</p>' +
    (value.main.publicSharingEnabled ? '<p class="note" data-appearance-public>' + esc(bhAppText("Публикация по нику включена: выбранный основной скин будет доступен через публичный сервис.")) + '</p>' :
      '<p class="note" data-appearance-public>' + esc(bhAppText("Публикация по нику выключена. Эта настройка сохранится.")) + '</p>');
  body += '<button type="submit" class="btn main">' + ic("check") + esc(bhAppText(action === "select" ? "Применить к этому окну" : title)) +
    '</button><p data-appearance-status role="status" aria-live="polite"></p></form>';
  modal(bhAppText(title), body, {contentSized: true});
  const form = $("#roomAppearanceForm"), navigation = navigationRequest, current = () => roomAppearanceDialogCurrent(form, navigation);
  let failure = "", submitting = false;
  const chosen = () => {
    const latest = roomAppearanceSession(binding), snapshot = roomAppearanceValue();
    if (!roomAppearanceLive() || !latest || !(action === "select" ? latest.canSelect : latest.canMakeMain)) return null;
    if (action === "make-main") return snapshot.main.revision === mainRevision ? latest : null;
    const id = form.elements.namedItem("skin").value;
    if (id === "main") return snapshot.main.revision === mainRevision ? {id} : null;
    const original = choices.find(skin => skin.id === id);
    return original && snapshot.wardrobe.find(skin => skin.id === id && skin.digest === original.digest && skin.model === original.model);
  };
  const update = () => {
    if (!current()) return;
    form.querySelector('[type="submit"]').disabled = submitting || roomAppearanceSubmission || !chosen();
    form.querySelector('[data-appearance-status]').textContent = failure || (!chosen() ? bhAppText("Скин или окно изменились. Выбери действие заново.") : "");
  };
  roomAppearanceDialogRefresh = update;
  whenDialogClosed($("#dialog"), form, () => { if (roomAppearanceDialogRefresh === update) roomAppearanceDialogRefresh = null; });
  form.addEventListener("change", update);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const selection = chosen();
    if (!current() || !selection || submitting || roomAppearanceSubmission) return;
    submitting = true; failure = ""; update();
    const stillCurrent = () => current() && chosen() && (action !== "select" || chosen().id === selection.id);
    try {
      let reply;
      if (action === "select") reply = await roomAppearanceRequest("roomAppearanceSelect", {...binding, skinId: selection.id, expectedMainRevision: mainRevision});
      else {
        await window.ProfileUI.withSavedProfile(async () => {
          if (!stillCurrent()) return;
          const draft = characterDraft(), file = draft.file, revision = draft.revisions.model;
          reply = await roomAppearanceRequest("roomAppearanceMakeMain", {...binding, expectedMainRevision: mainRevision});
          if (!reply) return;
          const saved = reply.roomAppearance.main;
          if (saved.digest !== row.digest || saved.model !== row.model) throw Error(bhAppText("Не удалось изменить внешность этого окна."));
          appliedAppSequence = ++appRequestSequence;
          state = {...state, model: saved.model, skin: saved.digest !== null};
          // A newer PNG, model edit or navigation retains its draft and focus.
          if (draft.file === file && draft.revisions.model === revision) {
            draft.model = saved.model; draft.dirty.model = false;
            const control = $("#skinModel"); if (control) control.value = saved.model;
            if (view === "profile" && $("#skinStage")) {
              $("#skinStage").innerHTML = '<img id="skinPreview" alt="' + esc(bhAppText("Персонаж с выбранным скином")) + '">';
              preview();
            }
          }
        });
      }
      if (reply && current()) closeDialog();
    } catch (error) { if (current()) failure = error.message || bhAppText("Не удалось изменить внешность этого окна.");
    } finally { submitting = false; update(); }
  });
  update();
}
async function roomAppearanceSharingChange(control) {
  const binding = {runId: control.dataset.appearanceRun, appearanceSessionId: control.dataset.appearanceSession,
    expectedRevision: Number(control.dataset.appearanceRevision)}, row = roomAppearanceSession(binding);
  if (!row || !roomAppearanceLive() || roomAppearanceSubmission || !roomAppearanceValue().capability.supported ||
      ["ended", "unavailable"].includes(row.phase)) return;
  const sharing = control.checked ? "room" : "local";
  if (sharing !== row.sharing) await roomAppearanceRequest("roomAppearanceSharing", {...binding, sharing});
}
document.addEventListener("change", async event => {
  if (!event.target?.hasAttribute?.("data-appearance-sharing")) return;
  try { await roomAppearanceSharingChange(event.target); }
  catch (error) { notice(error.message || bhAppText("Не удалось изменить внешность этого окна."), true); }
});

let profileDraft = null;
let profileJob = "";
let profileSubmission = null;
function characterDraft() {
  const saved = {
    nickname: state.nickname || "Player",
    model: state.model || "classic",
    realName: state.account || state.realName || "",
  };
  if (!profileDraft) {
    profileDraft = { ...saved, file: null, dirty: {}, revisions: { nickname: 0, model: 0, realName: 0 } };
  } else {
    // A build selection or a state refresh must preserve edits to the player.
    // Only untouched fields follow newly saved settings.
    for (const name of Object.keys(saved)) {
      if (!profileDraft.dirty[name]) profileDraft[name] = saved[name];
    }
  }
  return profileDraft;
}
function editCharacter(name, value) {
  const draft = characterDraft();
  if (draft[name] !== value) {
    draft[name] = value;
    draft.dirty[name] = true;
    draft.revisions[name]++;
  }
  return draft;
}
function captureCharacterFields() {
  const draft = characterDraft();
  if ($("#nick")) editCharacter("nickname", $("#nick").value.trim());
  if ($("#realName")) editCharacter("realName", $("#realName").value.trim());
  if ($("#skinModel")) editCharacter("model", $("#skinModel").value);
  return draft;
}
function validatePlayerName(value) {
  const name = value.trim();
  if (!/^[A-Za-z0-9_]{3,16}$/.test(name))
    throw Error((bhAppText("Ник должен содержать от 3 до 16 латинских букв, цифр или знаков подчёркивания.")));
  return name;
}
function profile() {
  const hasBuild = Boolean(active());
  const draft = characterDraft();
  const pick = btn("pickSkin", (bhAppText("Выбрать скин игрока")), "image");
  return (
    head((bhAppText("Профиль"))) +
    '<div class="profile-panels"><section class="panel side-panel"><div class="skin-stage" id="skinStage">' +
    (state.skin || draft.file
      ? (bhAppText('<img id="skinPreview" alt="Персонаж с выбранным скином">'))
      : ic("user") + (bhAppText("<small>Предпросмотр скина</small>"))) +
    (bhAppText('</div><div class="stack"><div class="profile-heading"><h3>Мой персонаж</h3>')) + pick + '</div>' +
    (bhAppText('<label>Ник в игре<input id="nick" class="field" maxlength="16" required pattern="[A-Za-z0-9_]{3,16}" spellcheck="false" autocomplete="off" placeholder="Твой ник" value="')) +
    esc(draft.nickname) + '"></label>' +
    (localMode() && state.skinSharing?.state === "unavailable"
      ? '<p id="skinSharingStatus" class="note skin-sharing-status" role="status"' +
        (draft.nickname.trim().toLowerCase() === (state.nickname || "Player").toLowerCase() ? '' : ' hidden') +
        '>' + esc(state.skinSharing.message) + '</p>'
      : "") +
    (localMode()
      ? ""
      : (bhAppText('<small class="note">При входе через Microsoft игра использует имя твоего Java-профиля. Этот ник используется в режиме «Локальный профиль».</small><label>Имя профиля Minecraft<input id="realName" class="field" maxlength="16" value="')) +
        esc(draft.realName) +
        '"></label>') +
    (bhAppText('<label>Модель скина<select id="skinModel" class="field"><option value="classic">Classic · широкие руки</option><option value="slim"')) +
    (draft.model === "slim" ? " selected" : "") +
    (bhAppText(">Slim · узкие руки</option></select></label>")) +
    '<p id="profileSaveStatus" class="note profile-save-error" role="status" aria-live="polite" hidden></p>' +
    '<div id="profileSaveRetry" class="actions" hidden>' + btn("retryProfile", (bhAppText("Повторить сохранение")), "refresh") + '</div>' +
    (draft.file
      ? '<small id="profileSkinFilename" class="note">' + esc(draft.file.name) + "</small>"
      : "") +
    (hasBuild && state.canUseFabricSkin && (state.skin || draft.file)
      ? '<div class="actions">' + btn("enableFabricSkin", (bhAppText("Установить Fabric для скина в выбранной сборке")), "plug") + '</div>'
      : "") +
    (hasRoomAppearance() ? '<div data-room-skin-consent>' + roomSkinConsent() + '</div>' : '') +
    "</div></section>" +
    (window.ExperienceUI?.wardrobe() || "") +
    '</div>'
  );
}
// Let the selected label shrink without pushing the native picker icon out of view.
const launchSelectValue = globalThis.HTMLSelectedContentElement
  ? '<button type="button"><selectedcontent></selectedcontent></button>' : "";
function languageSettings() {
  return (
    (bhAppText('<div class="language-setting"><label for="interfaceLanguage">Язык</label><select id="interfaceLanguage" class="field" aria-describedby="languageSaveStatus">')) +
    launchSelectValue +
    (globalThis.BlockHarborI18n?.languages || [{code: "ru", name: "Русский"}]).map(({code, name}) =>
      '<option value="' + code + '"' + ((state.language || "ru") === code ? ' selected' : '') + '>' + esc(name) + '</option>').join('') +
    '</select><small id="languageSaveStatus" class="note" role="status" aria-live="polite" hidden></small></div>'
  );
}
function launchPrivacySettings(general) {
  let controls;
  if (state.buildProfile === "development") {
    controls = '<label class="inline-check"><input type="checkbox" autocomplete="off" id="privacyPrivateMods"' +
      ((general.allowPrivateMods ?? state.allowPrivateMods) === true ? ' checked' : '') + '>' +
      esc(bhAppText("Обмениваться приватными модами через Steam при сверке по коду")) + '</label>';
  } else if (state.buildProfile === "stable" && state.privacyControls === true) {
    controls = '<label class="inline-check"><input type="checkbox" id="privacySteam"' +
      ((general.steamAutoStart ?? state.steamAutoStart) ? ' checked' : '') + '>' +
      esc(bhAppText("Я согласен открывать Steam вместе с BlockHarbor")) + '</label>' +
      '<label class="inline-check"><input type="checkbox" id="privacySkin"' +
      ((general.skinSharingEnabled ?? state.skinSharingEnabled) ? ' checked' : '') + '>' +
      esc(bhAppText("Делиться ником и скином")) + '</label>';
  } else return '';
  return '<details class="launch-privacy"><summary>' + esc(bhAppText("Приватность")) + '</summary>' +
    controls + '</details>';
}
function generalSettings() {
  const general = window.SettingsUI?.values() || {
    mode: state.mode, memory: state.autoMemory ? "auto" : String(state.memory),
    clientId: state.clientId,
  };
  const authHidden = general.mode === "direct" ? "" : " hidden";
  const modes = [
    ["local", (bhAppText("Локальный профиль"))],
    ["prism", (bhAppText("Официальный Minecraft · Microsoft через Prism"))],
    ["direct", (bhAppText("Свой Microsoft Client ID · для разработчиков"))],
  ];
  return (
    (bhAppText('<div class="panel stack settings-card launch-settings"><h3>Запуск Minecraft</h3><div class="launch-fields"><label for="mode">Профиль запуска<select id="mode" class="field">')) +
    launchSelectValue +
    modes
      .map(
        ([k, v]) =>
          '<option value="' +
          k +
          '" ' +
          (general.mode === k ? "selected" : "") +
          ">" +
          v +
          "</option>",
      )
      .join("") +
    '</select></label>' +
    '<label for="clientId" id="advancedAuth"' + authHidden + '>Application (client) ID<input id="clientId" class="field" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" spellcheck="false" autocomplete="off" value="' +
    esc(general.clientId) + '"></label>' +
    '<div id="authAction"' + authHidden + '>' +
    (state.account
      ? btn("logout", (bhAppText("Выйти (")) + esc(state.account) + ")", "user")
      : btn("signin", (bhAppText("Войти в Microsoft")), "user")) +
    '</div>' + languageSettings() +
    (bhAppText('<div class="memory-setting"><label for="ram">Оперативная память для игры, МБ</label><div class="memory-field"><input id="ram" class="field" type="number" min="1024" max="32768" step="256" value="')) +
    esc(general.memory === "auto" ? "" : general.memory) +
    (bhAppText('" placeholder="Автоматически · ')) +
    state.recommendedMemory +
    (bhAppText('"><div class="memory-stepper"><button type="button" data-memory-step="1" aria-controls="ram" aria-label="Увеличить память на 256 МБ">')) + ic("down") + (bhAppText('</button><button type="button" data-memory-step="-1" aria-controls="ram" aria-label="Уменьшить память на 256 МБ">')) + ic("down") + '</button></div></div></div>' +
    '</div>' +
    launchPrivacySettings(general) +
    '<p id="settingsSaveStatus" class="note settings-save-error" role="status" aria-live="polite" hidden></p>' +
    '<div id="settingsSaveRetry" class="actions" hidden>' + btn("retrySettings", (bhAppText("Повторить сохранение")), "refresh") + '</div></div>'
  );
}
function supportSettings() {
  return (bhAppHtml)`<div class="support-grid">
    <section class="panel support-card"><h3>${ic("share")}Предложить улучшение</h3>
      <p>Есть идея для BlockHarbor? Напиши мне в Telegram.</p>
      <a class="btn" href="https://t.me/Ded_Timon" target="_blank" rel="noopener noreferrer">Написать DedTimon ${ic("link")}</a></section>
    <section class="panel support-card"><h3>${ic("layers")}Мои работы</h3>
      <p>Другие проекты, дизайн и разработки — на моём сайте.</p>
      <a class="btn" href="https://dedt1mon.github.io/" target="_blank" rel="noopener noreferrer">Открыть сайт ${ic("link")}</a></section>
    </div>`;
}
function uninstallSettings() {
  const available = state.uninstall?.available === true;
  const reason = available ? "" : state.uninstall?.reason || (bhAppText("Мастер удаления доступен в установленной версии BlockHarbor для Windows."));
  return (bhAppHtml)`<div class="settings-uninstall"><button type="button" class="btn danger" data-act="uninstallLauncher" ${available ? "" : `disabled aria-describedby="uninstallUnavailable" title="${esc(reason)}"`}>${ic("trash")}Удалить BlockHarbor</button>${reason ? `<span id="uninstallUnavailable" class="sr-only">${esc(reason)}</span>` : ""}</div>`;
}
function settings() {
  const sections = [["general", "settingsGeneralTab", "settings", (bhAppText("Основные"))], ["downloads", "settingsDownloadsTab", "download", (bhAppText("Загрузки и обновления"))], ["support", "settingsSupportTab", "star", (bhAppText("Улучшения и поддержка"))]];
  const selected = sections.find(([key]) => key === settingsSection) || sections[0];
  settingsSection = selected[0];
  return head((bhAppText("Настройки"))) +
    (bhAppText('<div class="settings-toolbar"><div class="tabs settings-tabs" role="tablist" aria-label="Разделы настроек">')) +
    sections.map(([key, id, icon, title]) => `<button type="button" role="tab" id="${id}" aria-controls="settingsPanel" aria-selected="${key === selected[0]}" class="${key === selected[0] ? "on" : ""}" data-settings-section="${key}">${ic(icon)}${title}</button>`).join("") + '</div>' + uninstallSettings() + '</div><p id="uninstallStatus" class="note" role="status" hidden></p>' +
    '<section id="settingsPanel" role="tabpanel" aria-labelledby="' + selected[1] + '">' +
    (selected[0] === "support" ? supportSettings() : selected[0] === "downloads" ? (window.UpdatesUI?.render({embedded: true}) || "") : '<div class="settings-grid">' + generalSettings() + (window.ExperienceUI?.settingsPanel() || "") + '</div>') + '</section>';
}
function updateModeHelp() {
  const mode = $("#mode");
  mode.title = mode.selectedOptions?.[0]?.textContent || "";
  $("#advancedAuth").hidden = mode.value !== "direct";
  $("#authAction").hidden = mode.value !== "direct";
}
function updateTopUser() {
  $("#topUser").textContent = localMode()
    ? state.nickname || "Player"
    : state.mode === "prism"
      ? "Microsoft · Prism"
      : state.account || (bhAppText("Мой профиль"));
}
function render() {
  if (!state) return;
  $("#crumb").textContent = names[view];
  updateTopUser();
  document.querySelectorAll("aside [data-view]").forEach((el) => {
    el.classList.toggle(
      "sel",
      el.dataset.view === (view === "addons" ? "builds" : view),
    );
    el.title = el.textContent.trim();
    el.setAttribute("aria-label", el.textContent.trim());
  });
  const archiveOpen = $(".deleted-builds")?.open;
  const titleDraft = window.BuildTitle?.capture();
  $("#view").innerHTML = {
    home,
    builds,
    addons,
    profile,
    settings,
    gallery: () => window.ExperienceUI?.gallery() || "",
  }[view]();
  // A background creation or retry can be accepted by a full refresh before the next poll.
  if (Array.isArray(state.job?.builds)) window.DownloadProgressUI?.observe?.(state.job);
  window.ExperienceUI?.mount();
  window.SettingsUI?.mount();
  window.ProfileUI?.mount();
  window.BuildCareUI?.mount();
  window.DatapacksUI?.mount();
  window.PackHubUI?.mount();
  if (typeof prepareBrowsePage === "function") prepareBrowsePage();
  window.BuildTitle?.restore(titleDraft);
  window.UpdatesUI?.mount();
  if (archiveOpen && $(".deleted-builds")) $(".deleted-builds").open = true;
  for (const id of new Set([...buildRequests, ...buildPurgeJobs.keys()])) setBuildBusy(id, true);
  updatePlayButtons();
  if (view === "settings" && settingsSection === "general") updateModeHelp();
  if (view === "addons") mountInstalledIcons();
  if (view === "home") drawHarbor($("#harborScene"));
  if (view === "profile" && (state.skin || characterDraft().file)) preview();
}
async function preview() {
  let run = ++loadedSkin;
  try {
    const draft = characterDraft();
    const query = "?model=" + encodeURIComponent(draft.model);
    const blob = draft.file
      ? await api("/api/skin-preview" + query, {
          method: "POST",
          headers: { "Content-Type": "application/octet-stream" },
          body: draft.file,
        })
      : await api("/api/preview" + query);
    if (run !== loadedSkin || !$("#skinPreview")) return;
    const data = await new Promise((resolve) => {
      const fr = new FileReader();
      fr.onload = () => resolve(fr.result);
      fr.readAsDataURL(blob);
    });
    if (run === loadedSkin && $("#skinPreview")) $("#skinPreview").src = data;
  } catch (e) {
    notice(e.message, true);
  }
}
function modal(title, body, options = {}) {
  const d = $("#dialog");
  const actions = $("#dialogHeaderActions");
  actions.innerHTML = options.headerActions || "";
  actions.hidden = !options.headerActions;
  d.classList.toggle("dialog-large", options.size === "large");
  d.classList.toggle("dialog-content-sized", Boolean(options.contentSized));
  $("#dialogTitle").textContent = title;
  $("#dialogBody").innerHTML = body;
  $("#dialogBody").scrollTop = 0;
  if (!d.open) d.showModal();
  moveNotice();
  window.DownloadProgressUI?.relocate();
}
function closeDialog() {
  $("#dialog").close();
  moveNotice();
  window.DownloadProgressUI?.relocate();
}
function whenDialogClosed(dialog, scope, callback) {
  const onClose = () => {
    // Native close events are queued. An earlier modal can close immediately
    // before this scope opens in the shared dialog; keep its requests alive.
    if (dialog.open && scope.isConnected) return;
    dialog.removeEventListener("close", onClose);
    callback();
  };
  dialog.addEventListener("close", onClose);
}
// Group only the creation menu. Keep the manifest's publication order
// within each group and include local releases missing from older manifests.
function buildVersionOptions(releases, catalog, current) {
  const labels = new Map([
    ["release", bhAppText("Релиз")], ["snapshot", bhAppText("Снапшот")],
    ["old_beta", bhAppText("Бета")], ["old_alpha", bhAppText("Альфа")],
  ]);
  const versions = new Map(catalog.map(({id, type}) => [id, type]));
  for (const id of releases) {
    if (!versions.has(id)) versions.set(id, "release");
  }
  const group = type => type === "release" ? 0 : type === "snapshot" ? 1 : 2;
  const ordered = [...versions].sort(([, a], [, b]) => group(a) - group(b));
  const custom = globalThis.CSS?.supports("appearance", "base-select") &&
    globalThis.CSS.supports("selector(::picker(select))") && !globalThis.matchMedia?.("(forced-colors: active)").matches;
  return ordered.map(([id, type]) => {
    const value = esc(id), label = esc(labels.get(type) || bhAppText("Другие версии"));
    const name = value + " · " + label;
    return '<option value="' + value + '" data-type="' + esc(type) + '" data-label="' + label +
      '" aria-label="' + name + '"' + (id === current ? " selected" : "") +
      ">" + (custom ? value : name) + "</option>";
  }).join("");
}
const newBuildForms = new WeakMap();
function currentBuildForm(form) {
  return Boolean(form?.isConnected && $("#dialog").open && $("#newForm") === form);
}
function renderBuildVersions(form) {
  const data = newBuildForms.get(form);
  if (!data || !currentBuildForm(form)) return;
  const select = form.querySelector("#version");
  const current = select.value;
  const options = buildVersionOptions(data.releases, data.allVersions, current);
  if (options) select.innerHTML = options;
}
function updateBuildLoaderUI(form) {
  const data = newBuildForms.get(form);
  if (!data || !currentBuildForm(form)) return;
  const version = form.querySelector("#version").value;
  const select = form.querySelector("#loader"), selected = select.value;
  const rows = data.version === version ? data.report?.loaders || [] : [];
  const cleanroom = rows.find(item => item.id === "cleanroom");
  const experimental = select.querySelector('option[value="cleanroom"]');
  if (version === "1.12.2" && cleanroom?.supported === true && cleanroom?.visible === true) {
    if (!experimental) {
      const option = document.createElement("option");
      option.value = "cleanroom";
      option.textContent = loaders.cleanroom;
      select.append(option);
    }
  } else if (experimental) {
    experimental.remove();
  }
  for (const option of select.options) {
    const row = rows.find(item => item.id === option.value);
    option.disabled = row?.supported === false;
    option.textContent = loaders[option.value] +
      (row?.manual ? (bhAppText(" · требуется ручная установка")) : option.disabled ? (bhAppText(" · недоступен")) : "");
  }
  select.value = selected === "cleanroom" && !select.querySelector('option[value="cleanroom"]') ? "forge" : selected;
  const row = rows.find(item => item.id === select.value);
  const unsupported = row?.supported === false;
  const unknown = !row || row.supported === null;
  const status = form.querySelector("#loaderStatus");
  status.dataset.state = data.loading ? "loading" : unsupported ? "unsupported" : unknown ? "unknown" : "supported";
  status.hidden = !unsupported;
  status.textContent = unsupported ? row.message || loaders[select.value] +
    bhAppText(" недоступен для Minecraft ") + version + bhAppText(". Выбери другой загрузчик или Vanilla.") : "";
  form.querySelector("#buildVanillaChoice").hidden = !unsupported;
  form.elements.namedItem("createBuildSubmit").disabled = data.loading || data.submitting || unsupported || pendingBuild?.form === form;
}
async function loadBuildSteamNote(form) {
  const data = newBuildForms.get(form);
  if (!data || !currentBuildForm(form)) return;
  const status = form.querySelector("#buildSteamStatus");
  const version = form.querySelector("#version").value, loader = form.querySelector("#loader").value;
  if (data.allVersions?.some(row => row.id === version && row.type !== "release")) {
    // Also invalidate an in-flight response from the previous release.
    data.steamKey = "";
    status.hidden = true;
    status.textContent = "";
    return;
  }
  const key = version + "/" + loader;
  if (data.steamKey === key) return;
  data.steamKey = key;
  status.hidden = true;
  status.textContent = "";
  try {
    const query = new URLSearchParams({version, loader});
    const report = await api("/api/steam/compatibility?" + query);
    if (!currentBuildForm(form) || data.steamKey !== key) return;
    const tcp = loader === "vanilla" && version === "1.21.1" &&
      state?.roomFeaturesEnabled === true && state?.roomCapabilities?.platform === "windows-x64";
    if (report.supported === false && !tcp) {
      status.textContent = bhAppText("Для этой версии Minecraft подключение через Steam пока не реализовано.");
      status.hidden = false;
    }
  } catch { /* The local create route checks compatibility; this note never delays it. */ }
}
function loadBuildLoaders(form, force = false) {
  const data = newBuildForms.get(form);
  if (!data || !currentBuildForm(form)) return Promise.resolve(null);
  const version = form.querySelector("#version").value;
  if (!force && data.version === version && (data.promise || data.report || data.error))
    return data.report ? Promise.resolve(data.report) : data.promise || Promise.resolve(null);
  const ticket = ++data.request;
  if (data.version !== version) data.report = null;
  data.version = version;
  data.error = "";
  data.loading = !data.report;
  updateBuildLoaderUI(form);
  const isCurrent = () => currentBuildForm(form) && data.request === ticket && form.querySelector("#version").value === version;
  data.promise = (async () => {
    try {
      const query = new URLSearchParams({version});
      if (force) query.set("refresh", "1");
      const report = await api("/api/loaders?" + query);
      if (!isCurrent()) return null;
      if (report.version !== version || !Array.isArray(report.loaders)) throw new Error((bhAppText("Некорректный ответ каталога загрузчиков.")));
      data.report = report;
      return report;
    } catch (error) {
      if (isCurrent()) data.error = (bhAppText("Не удалось проверить каталог загрузчиков. Твой выбор сохранён."));
      return null;
    } finally {
      if (isCurrent()) {
        data.loading = false;
        data.promise = null;
        updateBuildLoaderUI(form);
      }
    }
  })();
  return data.promise;
}
async function loadReleases(force = false) {
  const select = $("#version"),
    status = $("#catalogStatus");
  if (!select) return;
  const form = select.closest("#newForm"), data = newBuildForms.get(form);
  const ticket = String(Number(select.dataset.request || 0) + 1);
  select.dataset.request = ticket;
  const refreshLoaders = force ? loadBuildLoaders(form, true) : null;
  try {
    const result = await api("/api/releases" + (force ? "?refresh=1" : "?cached=1"));
    if (!currentBuildForm(form) || select.dataset.request !== ticket) return;
    state.versions = result.versions;
    data.releases = result.versions;
    if (result.allVersions?.length) data.allVersions = result.allVersions;
    renderBuildVersions(form);
    loadBuildSteamNote(form);
    if (!force) loadBuildLoaders(form);
    status.hidden = true;
    status.textContent = result.stale
      ? result.message || (bhAppText("Не удалось обновить каталог Mojang. Доступны сохранённые версии."))
      : "";
    if (force) notice(result.stale ? status.textContent : (bhAppText("Список версий обновлён.")), Boolean(result.stale));
  } catch (error) {
    if (!currentBuildForm(form) || select.dataset.request !== ticket) return;
    status.hidden = !force;
    status.textContent =
      (bhAppText("Не удалось обновить каталог Mojang. Доступны сохранённые версии."));
    if (force) notice(status.textContent, true);
  } finally {
    if (refreshLoaders) await refreshLoaders;
    if (force && currentBuildForm(form) && select.dataset.request === ticket) await loadBuildLoaders(form);
  }
}
let pendingBuild = null;
function finishBuild(form, destination) {
  if (!form.isConnected || !$("#dialog").open) return;
  closeDialog();
  navigate(destination);
}
function createBox(preferredLoader = "forge") {
  modal(
    (bhAppText("Новая сборка")),
    (bhAppText('<form id="newForm" class="stack" autocomplete="off"><label>Название<input class="field" id="buildName" placeholder="Название сборки" maxlength="48" required autocomplete="off" spellcheck="false" autofocus></label><div class="field-group"><label>Версия Minecraft<select class="field" id="version" required>')) +
      buildVersionOptions(state.versions, [], "1.20.1") +
      bhAppText('</select></label><label>Загрузчик<select class="field" id="loader">') +
      Object.entries(loaders)
        .filter(([key]) => !["bta", "cleanroom"].includes(key))
        .map(
          ([k, v]) =>
            '<option value="' +
            k +
            '"' +
            (k === preferredLoader ? " selected" : "") +
            ">" +
            v +
            "</option>",
        )
        .join("") +
      (bhAppText('</select></label></div><div class="build-loader-compatibility"><p id="loaderStatus" class="note" aria-live="polite" hidden></p><button type="button" class="linkbtn" id="buildVanillaChoice" data-act="useVanilla" hidden>Выбрать Vanilla</button></div><p id="buildSteamStatus" class="note" role="status" hidden></p><p id="catalogStatus" class="note" hidden></p><div class="new-build-actions"><button class="btn main" type="submit" name="createBuildSubmit">')) + ic("plus") + (bhAppText('Создать сборку</button><button type="button" class="btn" data-act="versions">')) + ic("refresh") + (bhAppText('Обновить список версий</button></div></form>')),
    {contentSized: true},
  );
  const form = $("#newForm");
  newBuildForms.set(form, {releases: [...state.versions], allVersions: [], version: "", request: 0,
    report: null, promise: null, error: "", loading: false, submitting: false});
  loadBuildLoaders(form);
  loadBuildSteamNote(form);
  loadReleases();
}
async function startPlayRequest(id, {guestPreparationId = null, vanilla18Guest = false, isCurrent = () => state.active === id && view === "home"} = {}) {
  if (playSubmission || pendingPlayJob || selectingBuild || state.job?.busy || state.preparingProfiles?.includes(id) ||
      !state.profiles?.some(profile => profile.id === id) || !isCurrent()) return;
  playSubmission = true;
  updatePlayButtons();
  updateRunSnapshotCopyButtons();
  try {
    await window.LanguageUI?.flushPending();
    await window.SettingsUI?.flushSettings();
    await window.ProfileUI?.flushProfile();
    if (!isCurrent()) return;
    const selected = state.profiles.find(profile => profile.id === id);
    if (vanilla18Guest && (guestPreparationId || !localMode() || state.buildProfile !== "development" ||
        state.steam?.vanilla18Guest !== true || selected?.version !== "1.8" || selected.loader !== "vanilla" ||
        profileRunCount(id))) return;
    const matrix = hasRoomFeatures() && state.active === id &&
      globalThis.RoomCapabilitiesUI?.decode(state.roomCapabilities);
    const manualTcp = Boolean(selected?.version === "1.21.1" && selected.loader === "vanilla" &&
      matrix?.platform === "windows-x64" && matrix.selection.version === selected.version &&
      matrix.selection.loader === selected.loader &&
      matrix.routes.find(route => route.id === "tcp")?.capabilities.transport.status === "component");
    const confirmation = await confirmSteamCompatibility({id}, {isCurrent, manualTcp});
    if (!confirmation || !isCurrent()) return;
    return await runJob("play", {id, allowWithoutSteam: confirmation.allowWithoutSteam,
      ...(vanilla18Guest ? {vanilla18Guest: true} : {}),
      ...(guestPreparationId ? {guestPreparationId} : {})});
  } finally { playSubmission = false; updatePlayButtons(); updateRunSnapshotCopyButtons(); }
}
async function runJob(action, data = {}, ui = {}) {
  const origin = ui.origin;
  const requestGeneration = acceptedJobGeneration;
  const j = await act(action, data);
  if (action === "friendPreflight") {
    if (typeof j?.job !== "string" || !/^[a-f0-9]{10}$/.test(j.job))
      throw Error(bhAppText("Операция не удалась."));
    ui.accepted?.(j);
    if (requestGeneration !== acceptedJobGeneration) return j.job;
  }
  if (action === "roomJoinStart") {
    const joined = decodeRoomJoinState(j?.roomJoin), item = joined?.joins.find(row => row.id === j.itemId);
    if (!roomExchangeFields(j, ["roomJoin", "itemId", "job"]) || !roomExchangeId(j.itemId) ||
        typeof j.job !== "string" || !/^[a-f0-9]{10}$/.test(j.job) || !item || item.targetId !== data.targetId ||
        item.revision !== data.revision || item.operationId !== data.operationId || item.profileId !== data.profileId ||
        ui.roomJoinBinding && item.roomId !== ui.roomJoinBinding.roomId)
      throw Error(bhAppText("Не удалось выполнить действие подключения."));
    if (requestGeneration !== acceptedJobGeneration) return j.job;
    acceptRoomJoinMutation(j, ui.roomJoinRequest);
    ui.accepted?.(j);
  }
  const guestPreparation = ["startRunGuestPreparation", "resumeRunGuestPreparation", "roomExchangePrepare"].includes(action);
  if (guestPreparation) {
    if (!j || Array.isArray(j) || Object.keys(j).length !== 3 ||
        typeof j.operationId !== "string" || !/^[a-f0-9]{32}$/.test(j.operationId) ||
        !(j.job === null || typeof j.job === "string" && /^[a-f0-9]{10}$/.test(j.job)) || typeof j.replayed !== "boolean" ||
        action === "resumeRunGuestPreparation" && j.operationId !== data.operationId)
      throw Error(bhAppText("Не удалось начать подготовку гостевой сборки."));
    ui.accepted?.(j);
    if (requestGeneration !== acceptedJobGeneration) return j.job;
    // The intent survives even when its worker was not accepted. Replay and
    // a null job only refresh durable cards; they never resume the work.
    if (j.replayed || j.job === null) { await refresh(); return j.job; }
  }
  if (action === "createRunSnapshotSearchCopy") {
    if (!j || Array.isArray(j) || Object.keys(j).length !== 3 ||
        typeof j.job !== "string" || !/^[a-f0-9]{10}$/.test(j.job) ||
        typeof j.copyId !== "string" || !/^[a-f0-9]{32}$/.test(j.copyId) || typeof j.replayed !== "boolean")
      throw Error(bhAppText("Не удалось начать создание сборки."));
    ui.accepted?.(j);
    if (requestGeneration !== acceptedJobGeneration) {
      await ui.finish?.(null, {id: j.job, copyId: j.copyId});
      return j.job;
    }
    if (j.replayed) {
      await ui.replayed?.(j);
      return j.job;
    }
  }
  if (["roomExchangeRefresh", "roomExchangeReceive", "roomExchangeResume", "roomExchangeSearch", "roomExchangeConnect"].includes(action)) {
    if (!roomExchangeFields(j, ["job"]) || typeof j.job !== "string" || !/^[a-f0-9]{10}$/.test(j.job))
      throw Error(bhAppText("Не удалось выполнить действие обмена."));
    if (requestGeneration !== acceptedJobGeneration) return j.job;
    ui.accepted?.(j);
  }
  if (["createRunSnapshotCopy", "resumeRunSnapshotCopy", "discardRunSnapshotCopy", "prepareRunSnapshotCopy", "findRunSnapshotCandidates", "recheckRunSnapshotCandidate"].includes(action) &&
      (!j || typeof j.job !== "string" || !/^[a-f0-9]{10}$/.test(j.job)))
    throw Error(action === "findRunSnapshotCandidates" ? bhAppText("Не удалось начать поиск сборок.")
      : action === "recheckRunSnapshotCandidate" ? bhAppText("Не удалось начать проверку выбранной сборки.")
      : action === "prepareRunSnapshotCopy" ? bhAppText("Не удалось начать подготовку Minecraft.") : bhAppText("Не удалось начать создание сборки."));
  // A late acknowledgement cannot claim a newer job or revive an abandoned
  // selection after another operation has already been accepted.
  if (action === "recheckRunSnapshotCandidate" && requestGeneration !== acceptedJobGeneration) {
    await ui.finish?.(null, {id: j.job});
    return j.job;
  }
  acceptedJobGeneration++;
  lastJob = j.job;
  pendingRunGuestPreparation = guestPreparation ? {id: j.job, operationId: j.operationId} : null;
  window.DownloadProgressUI?.remember(j.job, action);
  if (action === "createRunSnapshotSearchCopy") {
    pendingRunSnapshotCopy = {id: j.job, copyId: j.copyId, snapshotId: data.snapshotId, searchJob: data.searchJob,
      operation: "search", origin, navigation: ui.navigation, follow: Boolean(ui.isCurrent?.()),
      finish: ui.finish, finishing: false, selected: false};
  } else if (action === "createRunSnapshotCopy") {
    const follow = Boolean(ui.isCurrent?.());
    pendingRunSnapshotCopy = {id: j.job, snapshotId: data.snapshotId, navigation: ui.navigation, follow};
    if (follow) closeDialog();
  } else if (["resumeRunSnapshotCopy", "discardRunSnapshotCopy"].includes(action)) {
    // Recovery comes from a persisted operation, not a live run selection.
    // Keep the current view and any dialog opened while acceptance was pending.
    pendingRunSnapshotCopy = {id: j.job, snapshotId: ui.snapshotId, copyId: data.copyId, follow: false};
  } else pendingRunSnapshotCopy = null;
  pendingRunSnapshotPreparation = action === "prepareRunSnapshotCopy"
    ? {id: j.job, profileId: data.profileId, snapshotId: data.snapshotId} : null;
  if (action === "findRunSnapshotCandidates") {
    pendingRunSnapshotCandidates = {id: j.job, snapshotId: data.snapshotId, follow: Boolean(ui.isCurrent?.()), finish: ui.finish};
  } else pendingRunSnapshotCandidates = null;
  pendingRunSnapshotCandidateRecheck = action === "recheckRunSnapshotCandidate"
    ? {id: j.job, snapshotId: data.snapshotId, profileId: data.profileId, searchJob: data.searchJob,
      origin, follow: Boolean(ui.isCurrent?.()), finish: ui.finish, finishing: false, selected: false} : null;
  if (action === "purgeBuild") buildPurgeJobs.set(data.id, j.job);
  if (action === "play" || action === "roomJoinStart") {
    lastPlayJob = j.job;
    pendingPlayJob = j.job;
    updatePlayButtons();
  }
  if (action === "installModrinth") {
    // Acceptance ends the selection/confirmation step. A newer dialog opened
    // while the request was pending belongs to the user and must stay open.
    const dialog = $("#dialog");
    if (dialog?.open && origin?.isConnected && dialog.contains(origin)) closeDialog();
  }
  notice((bhAppText("Подготовка…")), false, true);
  await tick();
  return j.job;
}
function failedLaunch(job) {
  return job?.action === "play" && job.id && job.ok === false && !job.busy && !job.cancelled;
}
async function offerMissingMods(failure) {
  const pid = failure.profile, request = navigationRequest;
  const current = () => request === navigationRequest && view === "addons" && kind === "errors" &&
    state.active === pid && failure.id === shownExit && !$("#dialog")?.open;
  let result;
  try { result = await act("missingMods", {id: pid, event: failure.id}); }
  catch { return; } // The recorded failure remains visible, including in another running window.
  if (!current() || !Array.isArray(result?.items) || !result.items.length) return;
  modal(bhAppText("Не хватает модов"),
    '<p>' + esc(bhAppText("Для запуска этой сборки нужны следующие моды.")) + '</p><ul class="repair-list">' +
    result.items.map(item => '<li><b>' + esc(item.id) + '</b> ' +
      (item.version === "*" ? "" : esc(item.version)) + '<small> · ' + esc(item.source) + '</small></li>').join("") +
    '</ul><button class="btn main" type="button" id="installMissingMods">' + ic("download") +
    esc(bhAppText("Установить моды")) + '</button>', {contentSized: true});
  const button = $("#installMissingMods");
  button.onclick = async () => {
    if (button.disabled || !button.isConnected) return;
    button.disabled = true;
    try {
      await runJob("installMissingMods", {id: pid, event: failure.id, revision: result.revision});
      if (button.isConnected && $("#dialog").open) closeDialog();
    } catch (error) { notice(error.message, true); button.disabled = false; }
  };
}
async function showGameExit(job) {
  const failure = failedLaunch(job) ? {id: "launch:" + job.id, profile: job.profileId} : job.gameExit;
  if (!failure?.id || failure.id === shownExit || job.busy || $("#dialog")?.open) return;
  const pid = failure.profile;
  if (!pid || !state.profiles.some(profile => profile.id === pid)) return;
  const request = navigationRequest;
  shownExit = failure.id;
  try {
    if (state.active !== pid) {
      await act("select", {id: pid});
      if (request !== navigationRequest || shownExit !== failure.id) return;
      await updateAppState(() => request === navigationRequest && shownExit === failure.id);
    }
    if (request !== navigationRequest || shownExit !== failure.id || state.active !== pid) return;
    if ($("#dialog")?.open) { shownExit = ""; return; }
    kind = "errors";
    navigate("addons");
    $("#buildErrorsPanel")?.scrollIntoView?.({block: "start"});
    if (failure.checkMissing === true) await offerMissingMods(failure);
  } catch (error) {
    if (shownExit === failure.id) shownExit = "";
    throw error;
  }
}
function schedulePoll() {
  clearTimeout(pollTimer);
  if (!state) return;
  // Hidden pages still need an occasional heartbeat for the local server's idle timeout.
  const delay = pollError ? 3000 : document.hidden
    ? 60000
    : state.job?.builds?.some(row => row.busy) ? 500
    : view === "friends" && state.job?.friendWorlds && !state.job.busy ? 1200
    : state.job?.busy || lastJob || window.UpdatesUI?.isActive() || window.DownloadProgressUI?.isActive()
      ? 900
      : state.gameRunning || state.runningProfiles?.length || state.job?.updater?.autoEnabled ||
        view === "friends" && (roomExchangeValue()?.capability.available || roomJoinNeedsPoll()) ||
        ["profile", "friends"].includes(view) && hasRoomAppearance() ? 3000 : 15000;
  pollTimer = setTimeout(tick, delay);
}
async function tick(wake = false) {
  if (activePoll) return;
  clearTimeout(pollTimer);
  activePoll = true;
  const generation = acceptedJobGeneration;
  const request = ++appRequestSequence;
  const worldRequest = beginRunWorldObservationRequest();
  const joinRequest = beginRoomJoinStateRequest();
  const appearanceRequest = beginRoomAppearanceStateRequest();
  const tcpRequest = globalThis.RoomTcpUI?.begin();
  let pollApplied = false;
  try {
    const j = await api("/api/job");
    // A job accepted while this request was in flight owns the next snapshot.
    // An older response must not replace its state, result or per-item progress.
    if (generation !== acceptedJobGeneration || request < appliedAppSequence) return;
    appliedAppSequence = request;
    pollApplied = true;
    pollError = "";
    acceptRunWorldObservations(j, request, generation, worldRequest);
    acceptRoomExchangeState(j, worldRequest.started);
    acceptRoomJoinState(j, joinRequest);
    acceptRoomAppearanceState(j, appearanceRequest);
    acceptRoomTcpState(j, tcpRequest);
    if (typeof j.gameRunning === "boolean") state.gameRunning = j.gameRunning;
    if (Array.isArray(j.runningProfiles)) state.runningProfiles = j.runningProfiles;
    if (j.runningCounts && typeof j.runningCounts === "object" && !Array.isArray(j.runningCounts)) state.runningCounts = j.runningCounts;
    if (Array.isArray(j.preparingProfiles)) state.preparingProfiles = j.preparingProfiles;
    if (typeof j.localGameRunning === "boolean") state.localGameRunning = j.localGameRunning;
    if (typeof j.launcherCount === "number") state.launcherCount = j.launcherCount;
    if (j.playActivity && (j.playActivity.available === false || j.playActivity.profileId === state.active)) {
      const activityChanged = JSON.stringify(state.playActivity) !== JSON.stringify(j.playActivity);
      state.playActivity = j.playActivity;
      if (activityChanged && view === "home") window.PlayActivityUI?.update(state.playActivity);
    }
    const created = j.builds?.some(row => !row.busy && row.ok &&
      !state.job?.builds?.some(old => old.id === row.id && !old.busy));
    state.job = j;
    globalThis.FriendConnectUI?.update();
    // Only a post-acceptance snapshot can reach here. Keep a newly accepted
    // play disabled until that snapshot arrives, even if an older poll is busy.
    pendingPlayJob = "";
    window.PackHubUI?.observeJob(j);
    const updateNav = document.querySelector('aside [data-view="settings"]');
    if (updateNav) updateNav.classList.toggle("has-update", Boolean(j.updateAvailable));
    updatePlayButtons();
    if (j.busy) {
      lastJob = j.id;
      notice(j.message, false, true);
    } else if (j.id && (lastJob === j.id || pendingRunSnapshotCopy?.id === j.id || pendingRunSnapshotCandidates?.id === j.id || pendingRunSnapshotPreparation?.id === j.id || pendingRunSnapshotCandidateRecheck?.id === j.id || pendingRunGuestPreparation?.id === j.id)) {
      // Keep a completed copy pending until its full profile refresh succeeds.
      // A transient /api/state failure must be retryable on the next job poll.
      const firstCompletion = lastJob === j.id;
      lastJob = "";
      if (j.id === profileJob) {
        if (j.ok && profileSubmission) {
          state.nickname = profileSubmission.nickname;
          state.realName = profileSubmission.realName;
          state.model = profileSubmission.model;
          if (profileSubmission.file) state.skin = true;
          if (profileDraft?.file === profileSubmission.file) profileDraft.file = null;
          for (const name of ["nickname", "model", "realName"]) {
            if (profileDraft?.revisions[name] === profileSubmission.revisions[name]) profileDraft.dirty[name] = false;
          }
          characterDraft();
        }
        profileJob = "";
        profileSubmission = null;
        window.ProfileUI?.flushPending();
      }
      // A fast exit may already have removed the process by this poll.
      // Suppress the successful operation by identity, in every language.
      const quiet = j.ok && (j.action === "play" || j.action === "afterGame" ||
        j.id === lastPlayJob && j.kind !== "room-join");
      if (firstCompletion && !quiet && !failedLaunch(j)) {
        const message = window.BatchUI?.message?.(j) ?? runSnapshotCopyMessage(j, j.message);
        notice(message, !j.ok);
      }
      if (j.id === lastPlayJob && j.ok && j.gameRunning)
        refreshAfterPlay = true;
      else await refresh();
      if (generation !== acceptedJobGeneration) return;
      await globalThis.FriendConnectUI?.finish(j);
      if (generation !== acceptedJobGeneration) return;
      await finishRunSnapshotCopy(j);
      finishRunSnapshotCandidates(j);
      finishRunSnapshotPreparation(j);
      await finishRunSnapshotCandidateRecheck(j);
      if (pendingRunGuestPreparation?.id === j.id) pendingRunGuestPreparation = null;
      if (pendingBuild && j.id === pendingBuild.id) {
        const { form, destination } = pendingBuild;
        pendingBuild = null;
        if (j.ok) finishBuild(form, destination);
        else updateBuildLoaderUI(form);
      }
    }
    if (created && ["home", "builds", "addons"].includes(view)) {
      const currentView = view;
      // A background completion must never replace the profile/settings editor or a modal draft.
      if (await updateAppState(() => view === currentView)) render();
      if (generation !== acceptedJobGeneration) return;
    }
    if (refreshAfterPlay && !document.hidden && (!j.gameRunning || wake)) {
      await refresh();
      if (generation !== acceptedJobGeneration) return;
      refreshAfterPlay = false;
    }
    // A full refresh above may have applied a newer snapshot, even without a
    // locally accepted job. Observers must use the state that was rendered.
    const current = state.job || j;
    await showGameExit(current);
    showStagedReview(current);
    observeProgress(current);
  } catch (e) {
    if (generation !== acceptedJobGeneration || (!pollApplied && request < appliedAppSequence)) return;
    failRunWorldObservations(request, generation, worldRequest);
    invalidateRoomExchange();
    failRoomJoinState(joinRequest);
    failRoomAppearanceState(appearanceRequest);
    globalThis.RoomTcpUI?.invalidate(tcpRequest);
    if (!e.connection && !window.UpdatesUI?.handoffPending() && pollError !== e.message) notice(e.message, true);
    pollError = e.message;
  } finally {
    activePoll = false;
    schedulePoll();
  }
}
async function putFile(file, type, id) {
  const q = new URLSearchParams({ kind: type, id, name: file.name });
  if (type === "mods") q.set("dependencies", "batch");
  const progressId = ["mods", "shaderpacks", "resourcepacks"].includes(type)
    ? "file-import:" + id + ":" + type + ":" + file.name : "";
  if (progressId) window.DownloadProgressUI?.begin(progressId, (bhAppText("Установка дополнения")), (bhAppText("Загружаем и проверяем ")) + file.name + "…");
  try {
    return await api("/api/file?" + q, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  } finally { if (progressId) window.DownloadProgressUI?.end(progressId); }
}
let uploadTarget = null;
async function dispatch(action) {
  for (const extension of [window.ExperienceUI, window.BuildCareUI, window.PackHubUI, window.UpdatesUI]) {
    if (extension?.dispatch && await extension.dispatch(action)) return;
  }
  switch (action) {
    case "refreshRoomAppearance":
      if (hasRoomAppearance() && !roomAppearanceSubmission) await roomAppearanceRequest("roomAppearanceRefresh", {});
      return;
    case "refreshRoomJoin":
      if (hasRoomJoin() && !roomJoinBusy() && roomJoinValue()) await roomJoinRequest("roomJoinRefresh", {});
      return;
    case "refreshRoomExchange":
      if (roomExchangeCanRefresh(roomExchangeValue()?.capability)) await roomExchangeJob("roomExchangeRefresh", {});
      return;
    case "previewHostRoom":
      return showRoomHostPreview();
    case "refreshRunSnapshots":
      if (hasRunSnapshots()) await refresh();
      return;
    case "compareRunSnapshotsUI":
      return showRunSnapshotCompare();
    case "runSharedInputsUI":
      return showRunSharedInputs();
    case "openDownloads":
      return act("openDownloads");
    case "reconnect":
      if (!state) return connect();
      await refresh();
      return tick(true);
    case "officialAccount":
      await navigateFresh("settings", "general");
      $("#mode").value = "prism";
      updateModeHelp();
      $("#mode").focus();
      return;
    case "close":
      return closeDialog();
    case "importBuild":
      $("#buildZipPick").click();
      return;
    case "create":
      return createBox();
    case "addons":
      return navigateFresh("addons");
    case "openMods":
      kind = "mods";
      return navigateFresh("addons");
    case "play": return startPlayRequest(state.active);
    case "vanilla18Guest": return startPlayRequest(state.active, {vanilla18Guest: true});
    case "versions":
      return loadReleases(true);
    case "useVanilla": {
      const form = $("#newForm");
      if (!currentBuildForm(form)) return;
      form.querySelector("#loader").value = "vanilla";
      updateBuildLoaderUI(form);
      loadBuildSteamNote(form);
      form.querySelector("#loader").focus();
      return;
    }
    case "folder":
      await act("folder", { id: state.active });
      return;
    case "cleanroomCopy": {
      const source = active();
      if (!source || source.version !== "1.12.2" || source.loader !== "forge" || state.capabilities?.cleanroom !== true) return;
      modal((bhAppText("Тестовая копия Cleanroom")), (bhAppText('<form id="cleanroomCopyForm" class="stack"><p>Моды, настройки и миры сборки «')) + esc(source.name) + (bhAppText('» будут скопированы в отдельную сборку. Проверяй совместимость и открывай миры в этой копии.</p><label>Название копии<input class="field" name="copyName" maxlength="48" required autocomplete="off" spellcheck="false" value="')) + esc((source.name + (bhAppText(" · Cleanroom тест"))).slice(0, 48)) + (bhAppText('"></label><div id="cleanroomCopyStatus" class="note" role="status">Проверяем состав сборки…</div><p class="note">Открытие мира и сохранение проверяются отдельно. Совместимость всех старых модов не гарантируется.</p><button class="btn main" type="submit" disabled>Создать тестовую копию</button></form>')), {contentSized: true});
      const form = $("#cleanroomCopyForm");
      const review = await api("/api/cleanroom/migration?" + new URLSearchParams({id: source.id}));
      if (!form.isConnected || !$("#dialog").open) return;
      form.querySelector("#cleanroomCopyStatus").innerHTML = (bhAppText('<p>В тестовой копии будут установлены: ')) + review.components.map(item => esc(item.name + " " + item.version)).join(" · ") + (bhAppText('.</p><p>Проверено модов: ')) + esc(review.mods.length) + (bhAppText('. Миров для копирования: ')) + esc(review.worlds.length) + '.</p>' +
        (review.issues.length ? '<ul>' + review.issues.map(issue => '<li><strong>' + esc(issue.file) + '</strong>: ' + esc(issue.message) + '</li>').join("") + '</ul>' : (bhAppText('<p>Известных проблем из проверенного списка не найдено. Это не заменяет запуск и проверку в игре.</p>')));
      form.querySelector('button[type="submit"]').disabled = false;
      form.addEventListener("submit", async event => {
        event.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        if (button.disabled || !form.isConnected) return;
        button.disabled = true;
        try {
          await runJob("cleanroomCopy", {id: source.id, name: form.elements.namedItem("copyName").value, fingerprint: review.fingerprint});
          if (form.isConnected && $("#dialog").open) closeDialog();
        } catch (error) {
          notice(error.message, true);
          if (form.isConnected) button.disabled = false;
        }
      });
      return;
    }
    case "gameRunsFolder":
      await act("gameRunsFolder", { id: state.active });
      return;
    case "openCatalog":
      return openModrinth(active(), kind);
    case "add":
      uploadTarget = { id: state.active, kind };
      $("#filePick").accept = kind === "mods" ? ".jar" : ".zip";
      $("#filePick").click();
      return;
    case "enableSteam":
      return runJob("enableSteam", { id: state.active });
    case "checkSteam":
      return showSteamCheck();
    case "prepareSteam":
    case "repairSteamSettings":
      closeDialog();
      return runJob(action, { id: state.active });
    case "friendPreflight":
      return showModExchange();
    case "copyFriendCode":
    case "copySteamCode": {
      const input = $(action === "copyFriendCode" ? "#myFriendCode" : "#steamModCode");
      if (!input?.value || !$("#dialog").open) return;
      input.focus();
      input.select();
      try {
        await navigator.clipboard.writeText(input.value);
        return notice((bhAppText("Код набора модов скопирован.")));
      } catch {
        return notice((bhAppText("Код выделен. Нажми Ctrl+C, чтобы скопировать.")));
      }
    }
    case "openSteam": {
      const result = await act("openSteam");
      if (result.steamAction === "install")
        notice((bhAppText("Открыта официальная страница установки Steam.")));
      return;
    }
    case "steamBuild":
      createBox("forge");
      $("#buildName").value = (bhAppText("Мир Steam"));
      return;
    case "officialSkin": {
      const signedIn = Boolean(state.account && state.mode === "direct");
      const body = signedIn
        ? (bhAppText("<p>Отправить сохранённый PNG и модель в профиль Minecraft <strong>")) +
          esc(state.account) +
          (bhAppText("</strong>? Этот скин увидят игроки на серверах, где ты входишь под этим Java-профилем.</p>"))
        : (bhAppText("<p>Скачай сохранённый PNG и открой свой Java-профиль на Minecraft.net. В разделе смены скина выбери модель ")) +
          (state.model === "slim" ? "Slim" : "Classic") +
          (bhAppText(" и загрузи этот файл. Затем зайди в игру под тем же аккаунтом.</p>"));
      return modal(
        (bhAppText("Скин Java-профиля")),
        body +
          '<div class="actions">' +
          btn("downloadSkin", (bhAppText("Скачать мой PNG")), "down") +
          (signedIn
            ? btn(
                "confirmOfficialSkin",
                (bhAppText("Применить к аккаунту")),
                "check",
                "main",
              )
            : (bhAppText('<a class="btn main" target="_blank" rel="noopener noreferrer" href="https://www.minecraft.net/msaprofile/mygames">Открыть Minecraft.net</a>'))) +
          "</div>",
      );
    }
    case "confirmOfficialSkin":
      closeDialog();
      return runJob("uploadSkin");
    case "downloadSkin": {
      const result = await act("saveSkin");
      return notice(result.message);
    }
    case "pickSkin":
      $("#skinPick").click();
      return;
    case "enableFabricSkin": {
      await window.ProfileUI?.flushProfile();
      if (active() && state.canUseFabricSkin) {
        return modal(
          (bhAppText("Установить Fabric для скина?")),
          (bhAppText("<p>Для скина в сборке «")) +
            esc(active().name) +
            (bhAppText("» нужен Fabric. Лаунчер установит его на ту же версию Minecraft, в папку твоих миров. Можно сохранить параметры в профиле без изменения сборки.</p>")) +
            '<div class="actions">' +
            btn("saveWithFabric", (bhAppText("Установить и сохранить")), "check", "main") +
            btn("close", (bhAppText("Отмена")), "close") +
            "</div>",
        );
      }
      return;
    }
    case "saveWithFabric":
      closeDialog();
      await window.ProfileUI?.flushProfile();
      return saveAppearance("fabric");
    case "retryProfile":
      return window.ProfileUI?.retry();
    case "retrySettings":
      return window.SettingsUI?.retry();
    case "uninstallLauncher": {
      if (state.uninstall?.available !== true) return;
      const button = document.querySelector('[data-act="uninstallLauncher"]'), status = $("#uninstallStatus");
      // The shared click handler has already disabled this button. Only our
      // own pending handoff should suppress a second uninstall request.
      if (!button || button.getAttribute("aria-busy") === "true") return;
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      try {
        await window.LanguageUI?.flushPending();
        await window.SettingsUI?.flushSettings();
        await window.ExperienceUI?.flushPreferences?.();
        await window.ProfileUI?.flushProfile();
        const result = await act("uninstallLauncher");
        if (result.closing === true) window.BlockHarborClosing = true;
        if (status?.isConnected) { status.hidden = false; status.textContent = result.message || (bhAppText("Закрываем BlockHarbor и открываем мастер удаления…")); }
      } catch (error) {
        if (button.isConnected) { button.disabled = false; button.removeAttribute("aria-busy"); }
        if (status?.isConnected) { status.hidden = false; status.textContent = error.message; }
      }
      return;
    }
    case "signin":
      await window.LanguageUI?.flushPending();
      await window.SettingsUI?.flushSettings();
      await window.ProfileUI?.flushProfile();
      return runJob("signin");
    case "logout":
      await act("logout");
      await refresh();
      return notice((bhAppText("Сессия завершена.")));
  }
}
async function saveAppearance(destination = "profile") {
  if (profileJob || profileSubmission) return;
  const draft = captureCharacterFields();
  draft.nickname = validatePlayerName(draft.nickname);
  const query = new URLSearchParams({
    nickname: draft.nickname,
    realName: draft.realName,
    model: draft.model,
    fabric: destination === "fabric" ? "1" : "0",
    skinDestination: destination,
  });
  if (destination === "fabric") query.set("id", state.active);
  profileSubmission = { ...draft, revisions: { ...draft.revisions } };
  updatePlayButtons();
  try {
    const j = await api("/api/profile?" + query, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: profileSubmission.file,
    });
    acceptedJobGeneration++;
    profileJob = lastJob = j.job;
    notice((bhAppText("Сохраняем параметры…")), false, true);
    await tick();
  } catch (error) {
    profileSubmission = null;
    throw error;
  } finally {
    updatePlayButtons();
    if (!profileJob) window.ProfileUI?.flushPending();
  }
}
document.addEventListener("input", (e) => {
  if (e.target.id === "nick") {
    editCharacter("nickname", e.target.value);
    const sharing = $("#skinSharingStatus");
    if (sharing) sharing.hidden = e.target.value.trim().toLowerCase() !== (state.nickname || "Player").toLowerCase();
  }
  if (e.target.id === "realName") editCharacter("realName", e.target.value);
});
document.addEventListener("change", (e) => {
  const form = e.target.closest("#newForm");
  if (form && ["version", "loader"].includes(e.target.id)) {
    if (e.target.id === "loader") updateBuildLoaderUI(form);
    else loadBuildLoaders(form);
    loadBuildSteamNote(form);
    return;
  }
  if (e.target.id === "skinModel") {
    editCharacter("model", e.target.value);
    if (state.skin || characterDraft().file) preview();
  }
});
let savingLanguage = false, pendingLanguageSave = null;
window.LanguageUI = {
  async flushPending() {
    const pending = pendingLanguageSave;
    if (!pending) return;
    let timeout;
    try {
      await Promise.race([pending, new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error(bhAppText("Не удалось сохранить язык. Попробуй ещё раз."))), 5000);
      })]);
    } finally { clearTimeout(timeout); }
  },
};
function captureGeneralDraft() {
  if (view !== "settings" || settingsSection !== "general") return [];
  return [...document.querySelectorAll("#settingsPanel input, #settingsPanel select, #settingsPanel textarea")]
    .filter(field => field.id && field.id !== "interfaceLanguage" && field.type !== "file")
    .map(field => ({id: field.id, value: field.value, checked: field.checked,
      focused: document.activeElement === field, start: field.selectionStart, end: field.selectionEnd}));
}
function restoreGeneralDraft(draft) {
  for (const saved of draft) {
    const field = document.getElementById(saved.id);
    if (!field) continue;
    field.value = saved.value;
    if (typeof saved.checked === "boolean") field.checked = saved.checked;
    if (saved.focused) {
      field.focus({preventScroll: true});
      if (Number.isInteger(saved.start) && typeof field.setSelectionRange === "function")
        field.setSelectionRange(saved.start, saved.end);
    }
  }
  if (draft.length && $("#mode")) updateModeHelp();
}
document.addEventListener("change", async (event) => {
  if (event.target.id !== "interfaceLanguage" || savingLanguage) return;
  const control = event.target, previous = state.language || "ru";
  const wasFocused = document.activeElement === control;
  const chosen = globalThis.BlockHarborI18n?.normalize(control.value) || "ru";
  if (chosen === previous) return;
  savingLanguage = true;
  control.disabled = true;
  const status = $("#languageSaveStatus");
  if (status) { status.textContent = ""; status.hidden = true; }
  try {
    // Locale updates never submit unrelated, potentially unsaved settings.
    pendingLanguageSave = api("/api/action", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: "settings", language: chosen}), keepalive: true});
    await pendingLanguageSave;
    appliedAppSequence = ++appRequestSequence;
    state = {...state, language: chosen};
    globalThis.BlockHarborI18n?.setLanguage(chosen);
    const draft = captureGeneralDraft();
    if (view === "profile") captureCharacterFields();
    const scroll = $("main").scrollTop;
    render();
    window.DownloadProgressUI?.observe(state.job);
    restoreGeneralDraft(draft);
    $("main").scrollTop = scroll;
    const selection = $("#interfaceLanguage");
    if (wasFocused && selection && (!document.activeElement || document.activeElement === document.body || document.activeElement === control))
      selection.focus({preventScroll: true});
    const saved = $("#languageSaveStatus");
    if (saved) { saved.textContent = ""; saved.hidden = true; }
  } catch (error) {
    control.value = previous;
    const failure = $("#languageSaveStatus");
    if (failure) { failure.textContent = (bhAppText("Не удалось сохранить язык. Попробуй ещё раз.")); failure.hidden = false; }
    notice(error.message, true);
  } finally {
    pendingLanguageSave = null;
    savingLanguage = false;
    const current = $("#interfaceLanguage");
    if (current) current.disabled = false;
  }
});
document.addEventListener("change", async (e) => {
  if (e.target.id === "mode") return updateModeHelp();
  if (e.target.id !== "homeBuild" || selectingBuild) return;
  buildSelectionIntent++;
  const selection = e.target;
  selectingBuild = true;
  selection.disabled = true;
  updatePlayButtons();
  try {
    await act("select", { id: selection.value });
    await refresh();
    notice((bhAppText("Выбрана сборка «")) + active().name + "»");
  } catch (error) {
    selection.value = state.active;
    notice(error.message, true);
  } finally {
    selectingBuild = false;
    selection.disabled = false;
    updatePlayButtons();
  }
});
document.addEventListener("click", async (e) => {
  const el = e.target.closest("button");
  if (!el || el.disabled) return;
  try {
    if (el.dataset.buildRetry || el.dataset.buildDismiss) {
      el.disabled = true;
      try {
        await act(el.dataset.buildRetry ? "retryBuild" : "dismissBuild",
          {id: el.dataset.buildRetry || el.dataset.buildDismiss});
        await refresh();
        schedulePoll();
      } finally { el.disabled = false; }
      return;
    }
    if (el.dataset.friendAction) return await globalThis.FriendConnectUI?.handle(el);
    if (el.dataset.tcpAction) return hasRoomFeatures() ? await globalThis.RoomTcpUI?.handle(el) : undefined;
    if (el.dataset.roomAppearance)
      return showRoomAppearanceDialog(el.dataset.roomAppearance, el.dataset.appearanceRun, el.dataset.appearanceSession,
        Number(el.dataset.appearanceRevision));
    if (el.dataset.roomJoin)
      return await roomJoinCardAction(el.dataset.roomJoin, el.dataset.roomJoinId, Number(el.dataset.roomJoinRevision));
    if (el.dataset.roomExchange)
      return await roomExchangeCardAction(el.dataset.roomExchange, el.dataset.roomId, Number(el.dataset.roomRevision));
    if (el.dataset.settingsSection) return await navigateFresh("settings", el.dataset.settingsSection);
    if (el.dataset.view) { if ($("#dialog").open) closeDialog(); return await navigateFresh(el.dataset.view); }
    if (el.dataset.kind) {
      kind = el.dataset.kind;
      return await navigateFresh("addons");
    }
    if (el.dataset.runSnapshotCopy) return showRunSnapshotCopy(el.dataset.runSnapshotCopy, el.dataset.snapshotId);
    if (el.dataset.runGuestResume) return await resumeRunGuestPreparation(el.dataset.runGuestResume);
    if (el.dataset.runGuestCancel) return await cancelRunGuestPreparation(el.dataset.runGuestCancel);
    if (el.dataset.runGuestSelect) return await useRunGuestPreparation(el.dataset.runGuestSelect);
    if (el.dataset.runGuestPlay) return await useRunGuestPreparation(el.dataset.runGuestPlay, true);
    if (el.dataset.runSnapshotPrepare) return await prepareRunSnapshotCopy(el.dataset.runSnapshotPrepare, el.dataset.snapshotId);
    if (el.dataset.runCopyResume) return await recoverRunSnapshotCopy(el.dataset.runCopyResume);
    if (el.dataset.runCopyDiscard) return await recoverRunSnapshotCopy(el.dataset.runCopyDiscard, true);
    if (el.dataset.runCandidates) return showRunSnapshotCandidates(el.dataset.runCandidates, el.dataset.snapshotId);
    if (el.dataset.favoriteBuild) {
      const id = el.dataset.favoriteBuild;
      const build = state.profiles.find((p) => p.id === id);
      if (!build || favoriteRequests.has(id)) return;
      favoriteRequests.add(id);
      el.disabled = true;
      el.setAttribute("aria-busy", "true");
      try {
        const result = await act("experienceFavorite", { id, favorite: !Boolean(build.favorite) });
        const current = state.profiles.find((p) => p.id === id);
        if (current) current.favorite = result.favorite ? 1 : 0;
        if (view === "builds") render();
        notice(result.message || (result.favorite ? (bhAppText("Сборка добавлена в избранное.")) : (bhAppText("Сборка убрана из избранного."))));
      } finally {
        favoriteRequests.delete(id);
        const button = document.querySelector('[data-favorite-build="' + CSS.escape(id) + '"]');
        if (button) {
          button.disabled = false;
          button.removeAttribute("aria-busy");
        }
        if (view === "builds" && (document.activeElement === document.body || document.activeElement === el)) {
          if (button && !button.closest("[hidden]")) button.focus();
          else $("#buildSearch")?.focus();
        }
      }
      return;
    }
    if (el.dataset.pick || el.dataset.buildSettings) {
      if (selectingBuild) return;
      buildSelectionIntent++;
      selectingBuild = true;
      try {
        const id = el.dataset.pick || el.dataset.buildSettings;
        if (id !== state.active) {
          await act("select", { id });
          await refresh();
        }
        if (el.dataset.buildSettings) {
          kind = "mods";
          return navigate("addons");
        }
        document.querySelector('[data-pick="' + CSS.escape(id) + '"]')?.focus();
        return notice((bhAppText("Выбрана сборка «")) + active().name + "»");
      } finally {
        selectingBuild = false;
        updatePlayButtons();
      }
    }
    if (el.dataset.exportBuild) {
      const build = state.profiles.find((p) => p.id === el.dataset.exportBuild);
      if (!build) return;
      return await withBuildRequest(build.id, async () => {
        const arrival = window.DownloadArrivalUI?.capture(el);
        const progressId = "build-export:" + build.id;
        const preparationMessage = build.loader === "neoforge"
          ? (bhAppText("Готовим файлы NeoForge и ZIP «")) + build.name + "»…"
          : (bhAppText("Собираем файлы «")) + build.name + "»…";
        window.DownloadProgressUI?.begin(progressId, (bhAppText("Подготовка ZIP")), preparationMessage);
        try {
          const result = await api("/api/build-export", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({id: build.id, worlds: false, saveToDownloads: true}),
          });
          if (result.saved !== true) throw Error((bhAppText("Лаунчер не подтвердил сохранение ZIP в «Загрузки».")));
          window.DownloadArrivalUI?.complete(arrival);
        } finally { window.DownloadProgressUI?.end(progressId); }
      });
    }
    if (el.dataset.purgeBuild) {
      const build = state.deletedProfiles.find(
        (p) => p.id === el.dataset.purgeBuild,
      );
      if (!build) return;
      return await withBuildRequest(build.id, () => runJob("purgeBuild", {id: build.id}));
    }
    if (el.dataset.removeBuild || el.dataset.restoreBuild) {
      const restore = Boolean(el.dataset.restoreBuild);
      const id = el.dataset.restoreBuild || el.dataset.removeBuild;
      const build = (restore ? state.deletedProfiles : state.profiles).find(
        (p) => p.id === id,
      );
      if (!build) return;
      return await withBuildRequest(id, async () => {
        await act(restore ? "restoreBuild" : "deleteBuild", { id });
        await refresh();
        notice(
          (bhAppText("Сборка «")) +
            build.name +
            (restore ? (bhAppText("» восстановлена.")) : (bhAppText("» перемещена в удалённые."))),
        );
        if (restore)
          document
            .querySelector('[data-pick="' + CSS.escape(id) + '"]')
            ?.focus();
        else
          document.querySelector('.build-pick, [data-act="create"]')?.focus();
      });
    }
    if (el.dataset.act) {
      el.disabled = true;
      try {
        await dispatch(el.dataset.act);
      } finally {
        if (!(el.dataset.act === "uninstallLauncher" && window.BlockHarborClosing))
          el.disabled = false;
        if (el.dataset.act === "play" || el.dataset.act === "enableSteam")
          updatePlayButtons();
      }
    }
  } catch (err) {
    notice(err.message, true);
    if ($("#dialog").open) {
      let node = $("#dialogError");
      if (!node) {
        node = document.createElement("p");
        node.id = "dialogError";
        $("#dialogBody").append(node);
      }
      node.textContent = err.message;
    }
  }
});
$("#dialogClose").addEventListener("click", closeDialog);
$("#dialog").addEventListener("close", moveNotice);
document.addEventListener("submit", async (e) => {
  if (e.target.id !== "newForm") return;
  e.preventDefault();
  const form = e.target,
    submit = form.elements.namedItem("createBuildSubmit");
  if (submit.disabled) return;
  const data = newBuildForms.get(form);
  const destination = view === "friends" ? "friends" : "addons";
  const draft = {
    name: form.querySelector("#buildName").value,
    version: form.querySelector("#version").value,
    loader: form.querySelector("#loader").value,
  };
  const isCurrent = () => form.isConnected && $("#dialog").open &&
    form.querySelector("#buildName").value === draft.name &&
    form.querySelector("#version").value === draft.version &&
    form.querySelector("#loader").value === draft.loader;
  data.submitting = true;
  updateBuildLoaderUI(form);
  try {
    const compatibility = await loadBuildLoaders(form);
    if (!isCurrent()) return;
    if (compatibility?.loaders.find(row => row.id === draft.loader)?.supported === false) return;
    // The non-blocking Steam warning is shown only for unavailable routes.
    form.querySelector("#catalogStatus").hidden = false;
    form.querySelector("#catalogStatus").textContent = (bhAppText("Создаём сборку…"));
    const result = await act("create", {...draft, allowWithoutSteam: true});
    if (result.creation) {
      finishBuild(form, "builds");
      await refresh();
      schedulePoll();
    } else if (result.job) {
      pendingBuild = { id: result.job, form, destination };
      acceptedJobGeneration++;
      lastJob = result.job;
      window.DownloadProgressUI?.remember(result.job, "create");
      notice((bhAppText("Создаём сборку…")), false, true);
      await tick();
    } else {
      await refresh();
      finishBuild(form, destination);
      notice((bhAppText("Сборка создана.")));
    }
  } catch (err) {
    if (currentBuildForm(form)) {
      form.querySelector("#catalogStatus").hidden = false;
      form.querySelector("#catalogStatus").textContent = err.message;
    }
    notice(err.message, true);
  } finally {
    data.submitting = false;
    updateBuildLoaderUI(form);
  }
});
// One upload per file, then one background job for the successful JARs.
// The server issues receipts for this window and build. Neither filenames
// from a previous picker nor a changed active build may redirect a drop.
async function addLocalFiles(files, target) {
  if (!files.length || !target) return;
  const {id, kind: type} = target;
  const receipts = [], errors = [];
  let count = 0;
  for (const file of files) {
    try {
      const result = await putFile(file, type, id);
      if (result?.receipt && type === "mods") receipts.push(result.receipt);
      count++;
    } catch (err) {
      errors.push(file.name + " — " + err.message);
    }
  }
  if (receipts.length) {
    try {
      await runJob("resolveLocalMods", {id, receipts});
    } catch (err) {
      errors.push(err.message);
    }
  }
  // A completed job already refreshed the view. Show committed local files
  // immediately, even while the catalog is still resolving libraries.
  if (!receipts.length || state.job?.busy || errors.length || lastJob) await refresh();
  if (!receipts.length || errors.length)
    notice([bhAppText("Добавлено файлов: ") + count + ".", ...errors].join(" "), !!errors.length);
}
$("#filePick").addEventListener("change", (event) => {
  const files = [...event.target.files], target = uploadTarget;
  uploadTarget = null;
  event.target.value = "";
  return addLocalFiles(files, target).catch(error => notice(error.message, true));
});
let buildImportModule = null;
function loadBuildImportUI() {
  if (buildImportModule) return buildImportModule;
  buildImportModule = new Promise((resolve, reject) => {
    const stylesheet = document.createElement("link");
    stylesheet.rel = "stylesheet";
    stylesheet.href = "/build-import.css";
    stylesheet.onload = () => {
      const script = document.createElement("script");
      script.src = "/build-import.js";
      script.onload = () => window.BuildImportUI?.open ? resolve(window.BuildImportUI) : reject(Error((bhAppText("Не удалось открыть импорт сборки."))));
      script.onerror = () => { script.remove(); stylesheet.remove(); reject(Error((bhAppText("Не удалось загрузить импорт сборки. Выбери архив ещё раз.")))); };
      document.head.append(script);
    };
    stylesheet.onerror = () => { stylesheet.remove(); reject(Error((bhAppText("Не удалось загрузить оформление импорта. Выбери архив ещё раз.")))); };
    document.head.append(stylesheet);
  }).catch(error => { buildImportModule = null; throw error; });
  return buildImportModule;
}
$("#buildZipPick").addEventListener("change", async (event) => {
  const picker = event.target;
  const file = picker.files[0];
  picker.value = "";
  if (!file || picker.disabled) return;
  if (!file.size || file.size > 8 * 1024 ** 3)
    return notice((bhAppText("Выбери ZIP или .mrpack размером до 8 ГБ.")), true);
  picker.disabled = true;
  try {
    const imports = await loadBuildImportUI();
    await imports.open(file);
  } catch (error) {
    notice(error.message, true);
  } finally {
    picker.disabled = false;
  }
});
$("#skinPick").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  return window.ProfileUI?.pickFile(file);
});
let connecting = false, reconnectTimer = 0;
async function connect() {
  if (connecting || window.BlockHarborClosing) return;
  clearTimeout(reconnectTimer);
  connecting = true;
  try {
    await refresh();
    if (state.job.busy) {
      lastJob = state.job.id;
      notice(state.job.message, false, true);
    }
    else await showGameExit(state.job);
    observeProgress(state.job);
    schedulePoll();
  } catch (error) {
    $("#view").innerHTML = head(
      error.connection ? (bhAppText("Подключаемся к BlockHarbor")) : (bhAppText("Не удалось открыть лаунчер")),
      "",
      esc(error.message),
    );
    const retry = document.createElement("button");
    retry.className = "btn";
    retry.textContent = (bhAppText("Повторить"));
    retry.onclick = connect;
    $("#view").append(retry);
    if (error.connection) reconnectTimer = setTimeout(connect, 2000);
    else notice(error.message, true);
  } finally { connecting = false; }
}
connect();
document.addEventListener("visibilitychange", () => {
  invalidateRunWorldObservations();
  invalidateRoomExchange();
  invalidateRoomJoin(true);
  invalidateRoomAppearance(true);
  if (document.hidden) schedulePoll();
  else if (state) tick(true);
});
window.addEventListener("focus", () => {
  if (state && !document.hidden) {
    invalidateRunWorldObservations();
    invalidateRoomExchange();
    invalidateRoomJoin(true);
    invalidateRoomAppearance(true);
    tick(true);
  }
});

window.addEventListener("load", () => { if (state) render(); });
