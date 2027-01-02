"use strict";

// Rust owns Steam, lobby membership, tunnel addresses and mod plan tokens.
// The Windows shell quietly starts an installed client. Connecting the
// helper enables LAN discovery. Steam join clicks are processed in Rust.
const Coop = (() => {
  const panel = document.querySelector("#coop");
  const dialog = document.querySelector("#coopDialog");
  // Incoming invitations are always children of the network page. The
  // navigation button only carries a dot, never names or room identifiers.
  const banner = document.createElement("div");
  banner.id = "coopBanner";
  banner.className = "panel";
  banner.setAttribute("role","status");
  banner.hidden = true;
  const locales = localeNames;
  const preference = "bh4:coop:language";
  let lang = "ru";
  try {
    const saved = localStorage.getItem(preference) || localStorage.getItem("bh4:sync:language") || localStorage.getItem("bh4:ui:language");
    if (Object.hasOwn(coopText, saved)) lang = saved;
  } catch { /* Optional on machines with disabled storage. */ }

  let state = {connected: false, role: "idle", phase: "off"};
  // The transport reserves its own host slot in addition to guest slots.
  const players = 64;
  let port = "", code = "";
  let plan, compareTried = false, detected = false, nextDetect = 0;
  let profileId, hadGame = false;
  let friendQuery = "", visibleFriends = 24, friendsOpen = true;
  const invitedUntil = new Map();
  const hosting = () => state.connected && state.role === "host" &&
    state.phase === "hosting" && /^\d{1,20}$/.test(state.lobby);
  const canInvite = () => hosting() ? state.invitationsOpen !== false :
    state.connected && state.role === "guest" && state.phase === "ready" &&
    state.canInvite === true && validCode(state.lobby);
  const full = () => !!state.full || state.guests.length >= players - 1;
  let timer, revision = 0, pending = "", error = "", drawn, seen;
  const t = key => coopText[lang]?.[key] || coopText.ru[key];
  const st = key => syncText[lang]?.[key] || syncText.ru[key];
  const room = () => state.role === "guest" || state.role === "host";
  // The latest library selection is a browsing preference only. Room
  // commands and sync tokens stay bound to the original session.
  let routed = "", libraryChoice, routingRevision;
  const switchingRoom = () => routingRevision === revision;
  const target = () => routed || (room() && state.profile) || active()?.id || gameSession()?.id || "";
  const openRooms = () => state.rooms || [];
  const choices = () => model?.profiles.filter(p=>p.id===target() || p.id===active()?.id ||
    gameFor(p.id) || openRooms().some(r=>r.profile===p.id)) || [];
  async function switchRoom(id) {
    if (pending || !id || !model?.profiles.some(p=>p.id===id)) return;
    if (target()===id && routed===id) return;
    cancelWait();
    clearSteamNotice();
    team.route(id);
    routed=id;
    // Keep the picker usable while a slow Steam response is in flight. The
    // rest of the visible card still belongs to the previous room.
    routingRevision = ++revision;
    cancelDiscovery();
    port=code=error=pollError="";
    drawn=seen=plan=null;
    compareTried=detected=false;
    invitedUntil.clear();
    if (dialog.open) dialog.close();
    state={connected:state.connected,role:"idle",phase:"idle",friends:[],guests:[],rooms:openRooms()};
    await poll();
  }
  const instance = () => model?.profiles.find(p => p.id === target());
  const playing = () => !!gameFor(target());
  const canPlay = () => state.connected && canAttempt();
  const canAttempt = () => !switchingRoom() && !!instance()?.installed && (!busy() ||
    (backgroundJob() && playing() && job.id !== target()));
  const call = (action, fields = {}) => invoke("coop", {id: target(), op: {action, ...fields}});
  const size = (n, locale = lang) => {
    const mib = n >= 1048576;
    const value = mib ? n / 1048576 : Math.ceil(n / 1024);
    const unit = locale === "ru" ? ["КиБ", "МиБ"] : ["KiB", "MiB"];
    return value.toLocaleString(locale, {maximumFractionDigits: 1}) + " " + unit[Number(mib)];
  };
  const rows = createSyncRows({el, t: st, size, getView: () => plan});

  function el(tag, text = "", cls = "", id = "") {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (id) node.id = "coop" + id;
    if (text) node.textContent = text;
    return node;
  }
  function button(id, text, click, icon, cls = "btn", disabled = false) {
    const node = el("button", "", cls, id);
    node.type = "button";
    if (icon) node.innerHTML = ic(icon);
    node.append(text);
    node.disabled = disabled || !!pending;
    node.onclick = click;
    return node;
  }
  function row(...children) {
    const node = el("div", "", "coop-row");
    node.append(...children);
    return node;
  }
  function box(...children) {
    const node = el("div", "", "panel coop-box");
    node.append(...children);
    return node;
  }
  // A status snapshot must not detach the page. Keep untouched controls
  // connected (including the browser's open select, IME and text selection).
  function reconcile(parent, nodes) {
    const keep=new Set(nodes);
    for (const child of [...parent.children]) if (!keep.has(child)) child.remove();
    let anchor=parent.firstElementChild;
    for (const node of nodes) {
      if (node===anchor) anchor=anchor.nextElementSibling;
      else if (parent.moveBefore && node.parentNode===parent) parent.moveBefore(node,anchor);
      else parent.insertBefore(node,anchor);
    }
  }
  // Scope reuse to the currently displayed keys. Never resurrect controls
  // for a previous owner/room, even if a later visit has the same label.
  function retain(cache,id,fields,create) {
    const key=JSON.stringify([lang,BlockHarborLocales.has(lang),...fields]);
    const old=cache.get(id);
    if (old && old.key===key) return old.node;
    const node=create();
    cache.set(id,{key,node});
    return node;
  }
  function prune(cache,live) {
    for (const key of cache.keys()) if (!live.has(key)) cache.delete(key);
  }
  function write(node,text) {
    if (node.textContent!==text) node.textContent=text;
  }
  function head(title, info) {
    const node = el("div", "", "coop-head");
    node.append(el("h2", title));
    if (info) node.append(el("p", info));
    return node;
  }
  function tick(id, caption, value, change) {
    const node = el("label", "", "sync-tick");
    const input = el("input", "", "", id);
    input.type = "checkbox";
    input.checked = value;
    input.onchange = () => change(input.checked);
    node.append(input, el("span", caption));
    return node;
  }
  function field(id, label, value, length, change) {
    const input = el("input", "", "field", id);
    input.dir = "ltr";
    input.autocomplete = "off";
    input.inputMode = "numeric";
    input.maxLength = length;
    input.placeholder = input.ariaLabel = t(label);
    input.value = value;
    input.oninput = () => change(input.value.trim());
    return input;
  }
  function message(value) {
    const raw = String(value?.message || value);
    return Object.hasOwn(coopText.ru, raw) ? t(raw) : /^[A-Z_]+$/.test(raw) ? t("error") : raw;
  }
  function confirm(text, tip, action) {
    if (dialog.open) return;
    const cancel = button("Cancel", t("cancel"), () => dialog.close());
    cancel.autofocus = true;
    const yes = button("Confirm", text, () => {
      dialog.close();
      action();
    }, "", "btn danger");
    dialog.replaceChildren(el("h2", text, "", "Prompt"), el("p", tip), row(cancel, yes));
    dialog.showModal();
  }
  async function copy(value, control) {
    try {
      await navigator.clipboard.writeText(value);
      if (!control.isConnected) return;
      control.replaceChildren(t("copied"));
      control.insertAdjacentHTML("afterbegin", ic("check"));
      clearTimeout(control.resetCopy);
      control.resetCopy = setTimeout(() => {
        if (!control.isConnected) return;
        control.replaceChildren(t("copyCode"));
        control.insertAdjacentHTML("afterbegin", ic("copy"));
      }, 1600);
    } catch {
      if (!control.isConnected || dialog.open) return;
      const area = el("textarea", "", "field");
      area.readOnly = true;
      area.value = value;
      area.dir = "ltr";
      dialog.replaceChildren(el("h2", t("copyHint"), "", "Prompt"), area,
        button("Cancel", t("cancel"), () => dialog.close()));
      dialog.showModal();
      area.select();
    }
  }

  // An interrupted session can be offered again after connecting.
  // Never reuse a port, peer identity, approval, launch token or mod comparison.
  const resumeKey = "bh4:coop:return:1";
  let savedAt = 0;
  function returnHint(next) {
    try {
      if (next.role === "guest" && next.phase === "ready" &&
          (state.phase !== "ready" || Date.now() - savedAt > 60000)) {
        savedAt = Date.now();
        localStorage.setItem(resumeKey, JSON.stringify({
          profile: next.profile, lobby: next.lobby, until: savedAt + 15 * 60000
        }));
      } else if (pending === "leave" || next.role === "host" ||
                 ["KICKED", "BANNED", "NOT_ALLOWED", "HOST_CLOSED"].includes(next.error)) {
        if (state.role !== next.role) localStorage.removeItem(resumeKey);
      } else if (!state.connected && next.connected && next.role === "idle" && !code) {
        const last = JSON.parse(localStorage.getItem(resumeKey) || "null");
        if (!last) return;
        localStorage.removeItem(resumeKey);
        // A delayed Steam reply can arrive on Home, which may display
        // a different build. Only restore the hint for this room's build.
        const profile = instance()?.id;
        if (profile && Number.isFinite(last.until) && last.until > Date.now() &&
            last.profile === profile && typeof last.lobby === "string" &&
            /^\d{1,20}$/.test(last.lobby) && next.friends.some(f => f.lobby === last.lobby)) {
          code = last.lobby;
          // Prefill the field only. Joining still requires explicit consent.
        }
      }
    } catch { /* An empty field works when local storage is unavailable. */ }
  }

  function apply(next) {
    returnHint(next);
    if (next.role !== state.role || next.lobby !== state.lobby || next.profile !== state.profile ||
        (next.token && state.token && next.token !== state.token)) {
      cancelDiscovery();
      error = "";
      plan = null;
      compareTried = false;
      friendQuery = "";
      visibleFriends = 24;
      invitedUntil.clear();
      if (next.role === "host") friendsOpen = true;
      if (dialog.open) dialog.close();
    }
    // Keep feedback for every invite in this room without blocking a retry
    // forever, or leaving the button disabled after a friend has left.
    for (const [id, until] of invitedUntil) {
      if (performance.now() >= until || next.guests.some(g => g.id === id && !g.canReinvite)) {
        invitedUntil.delete(id);
        drawn = null;
      }
    }
    // A retry is not recovery. Keep an explicit SDK failure readable for
    // five seconds unless the client actually connects or a new reason wins.
    if (steamNotice && ((!state.connected && next.connected) ||
        (next.steamStage && next.steamStage !== state.steamStage &&
         !(steamNotice === "unavailable" && next.steamStage === "starting")))) clearSteamNotice();
    // A disconnected status is also the normal state while Steam starts.
    // Keep typed values through polls, but never reuse a departed room.
    if (!next.connected && room()) {
      cancelDiscovery();
      code = port = "";
      detected = false;
      selectedHost = null;
    }
    if (next.phase !== "compare") {
      compareTried = false;
      if (state.phase === "compare") {
        error = "";
        if (dialog.open && $("#coopReview")) dialog.close();
      }
    }
    const steamChanged = state.connected !== next.connected;
    state = next;
    team.apply(state);
    if (steamChanged) refreshSteamVersion();
    if (state.phase !== "compare") plan = null;
  }

  // Only an explicit, still-valid action can cross the Steam readiness
  // barrier. Never persist an intent, or retry a command already sent.
  const steamMessages = new Map([
    ["missing", "steamMissing"], ["waitingLogin", "steamLogin"],
    ["stopped", "steamStopped"], ["unavailable", "steamUnavailable"]
  ]);
  const steamFailure = key => ["STEAM_UNAVAILABLE", "STEAM_LOGIN_REQUIRED"].includes(key);
  const validPort = () => !port || (/^\d+$/.test(port) && Number(port) >= 1024 && Number(port) <= 65535);
  const validCode = value => /^\d{1,20}$/.test(value);
  let waiting = null, steamNotice = "";
  let steamContext = 0, viewingCoop = false;
  function endSteamInteraction() {
    // A delayed IPC failure must not surface after a return from the tray
    // or a new visit to Multiplayer. Keep the actual Steam session alive.
    ++steamContext;
    cancelWait();
    clearSteamNotice();
  }
  function clearSteamNotice() {
    if (steamNotice) DownloadDock.warn("", "steam");
    steamNotice = "";
  }
  function steamWarning(stage) {
    steamNotice = stage;
    DownloadDock.warn(t(stage === "timeout" ? "steamTimeout" :
      steamMessages.get(stage) || "steamUnavailable"), "steam");
  }
  function cancelWait() {
    if (!waiting) return;
    clearTimeout(waiting.timeout);
    waiting = null;
    drawn = seen = null;
  }
  function stillRequested(q) {
    if (page !== "coop" || window.LauncherActivity.hidden || target() !== q.id ||
        !canAttempt() || pending || gameFor(q.id)?.pid !== q.pid) return false;
    const {action, fields} = q;
    if (action === "accept") {
      const invite = state.invite;
      return (!room() || (state.role === "guest" && state.lobby === fields.lobby)) &&
        invite && !invite.accepted && invite.peer === fields.peer && invite.lobby === fields.lobby;
    }
    if (room()) return false;
    if (action === "host") return validPort() && port === q.port && detected === q.detected;
    if (!validCode(code) || fields.lobby !== code) return false;
    return action === "join" ? !selectedHost : selectedHost === fields.peer &&
      openLobbies().some(f => f.id === fields.peer && f.lobby === fields.lobby);
  }
  function resumeRequest() {
    const q = waiting;
    if (!q) return;
    if (!stillRequested(q)) return cancelWait();
    // After exhausted probes, Windows can publish a fresh background
    // retry in the same turn as the failure. Do not replay that request.
    if (q.check || (refreshQueued && state.steamStage !== "unavailable")) return;
    if (performance.now() >= q.until) {
      cancelWait();
      steamWarning("timeout");
    } else if (state.connected) {
      cancelWait();
      send(q.action, q.fields);
    } else if (["initial", "starting", "ready"].includes(state.steamStage)) {
      q.show = true;
    } else {
      cancelWait();
      steamWarning(state.steamStage || (state.error === "STEAM_LOGIN_REQUIRED" ? "waitingLogin" : "unavailable"));
    }
  }
  function requestPlay(action, fields) {
    if (waiting || pending || !canAttempt() || page !== "coop") return;
    clearSteamNotice();
    if (state.connected) return send(action, fields);
    const q = {action, fields, id:target(), pid:gameFor(target())?.pid, port, detected,
      check:true, show:false, until:performance.now()+150000};
    if (!stillRequested(q)) return;
    error = pollError = "";
    waiting = q;
    q.timeout = setTimeout(() => {
      if (waiting !== q) return;
      if (stillRequested(q)) steamWarning("timeout");
      cancelWait();
      sync();
    }, 150000);
    sync();
    // Never consume an old offline snapshot for this click.
    if (statusRead) refreshQueued = true;
    else poll();
  }

  // Desktop owns client launch and SDK retries, including while in the
  // tray. Reloading this document only reads the current session.
  let entered = false, refreshQueued = false;
  function refreshSteam() {
    if (!model || window.LauncherActivity.hidden || pending) return;
    if (window.__BH_DESK || state.connected || waiting) poll();
    else if (page === "coop") send("connect");
  }
  window.addEventListener("bh-steam-state", () => {
    // A native transition can overtake a snapshot. Coalesce a burst of
    // notifications into one fresh read after the old one completes.
    if (pending || statusRead) refreshQueued = true;
    else refreshSteam();
  });
  function flushRefresh() {
    if (!refreshQueued || pending || statusRead) return;
    refreshQueued = false;
    refreshSteam();
  }
  window.addEventListener("focus", refreshSteam);
  document.addEventListener("visibilitychange", refreshSteam);

  // Discovery must not serialize Steam status, typing or the Host button.
  // The background observer uses the same tracked JVM lookup while in tray.
  const portWarning = createFieldWarning("coopPort", "Порт не найден.");
  let probing = false, probeVersion = 0, lastGamePid, manualProbe;
  function cancelDiscovery() {
    ++probeVersion;
    manualProbe = undefined;
    portWarning.clear();
  }
  // A manual lookup is read-only. Do not rebuild or disable both cards,
  // interrupt Steam polling, or overwrite a port typed while waiting.
  async function findPort() {
    if (page !== "coop" || pending || waiting || room() || !canAttempt()) return;
    const id = target(), ticket = revision, generation = ++probeVersion;
    manualProbe = generation;
    let result, failure;
    try {
      result = await call("detect");
    } catch (e) {
      failure = String(e?.message || e);
    }
    if (manualProbe !== generation) return;
    manualProbe = undefined;
    if (ticket !== revision || id !== target() || page !== "coop" || room() || !canAttempt()) return;
    nextDetect = performance.now() + 1000;
    if (failure && failure !== "WORLD_NOT_OPEN") {
      portWarning.clear();
      DownloadDock.warn(message(failure), "coop");
      return;
    }
    if (result?.port) {
      portWarning.clear();
      port = String(result.port);
      detected = true;
    } else {
      if (detected) port = "";
      detected = false;
      portWarning.show();
    }
    if (error === "WORLD_NOT_OPEN") error = "";
    drawn = null;
    sync();
  }
  async function refreshPort() {
    if (waiting || window.LauncherActivity.hidden || probing || manualProbe !== undefined || pending || room() || !state.connected || !playing() ||
        (port && !detected) || performance.now() < nextDetect) return;
    const ticket = revision, generation = probeVersion, id = target();
    probing = true;
    nextDetect = performance.now() + 1000;
    const result = await call("detect").catch(() => null);
    probing = false;
    if (ticket !== revision || generation !== probeVersion || id !== target() ||
        page !== "coop" || !playing() || room() || !state.connected || (port && !detected)) return;
    // Replace a closed world's port, even if the JVM itself has not exited.
    const nextPort = result?.port ? String(result.port) : "";
    if (nextPort) portWarning.clear();
    if (port === nextPort) return;
    port = nextPort;
    detected = !!port;
    if (detected && error === "WORLD_NOT_OPEN") error = "";
    drawn = null;
    sync();
  }

  // Only the UI snapshot is optional. The native Steam observer, LAN
  // tunnel and skin transport have their own lifetime. Finish any join
  // handshake that still needs the UI before stopping its timer.
  const joining = () => state.role === "guest" &&
    ["joining","waiting","reconnecting","syncing","compare"].includes(state.phase);
  // Poll failures expire on recovery. An unrelated successful status
  // must not dismiss a failed invitation or other user action.
  let statusRead, pollError = "";
  function schedule() {
    clearTimeout(timer);
    if (!pending && (!window.LauncherActivity.hidden || joining())) {
      if (state.connected || waiting) timer = setTimeout(poll, 1000);
      else if (window.__BH_DESK) timer = setTimeout(poll, 20000);
    }
  }
  function poll() {
    const ticket = revision;
    if (statusRead?.ticket === ticket) return statusRead.promise;
    const promise = readStatus(ticket).finally(() => {
      if (statusRead?.promise === promise) statusRead = null;
      flushRefresh();
    });
    statusRead = {ticket, promise};
    return promise;
  }
  async function readStatus(ticket) {
    const requested = waiting?.check ? waiting : null;
    try {
      const next = requested && window.__BH_DESK
        ? await invoke("coop", {id:requested.id, op:{action:"status"}, steamAction:true})
        : await call("status");
      if (ticket !== revision) return;
      apply(next);
      if (requested === waiting && requested) requested.check = false;
      pollError = "";
    } catch (e) {
      if (ticket !== revision) return;
      const key = String(e?.message || e);
      pollError = state.connected ? key : "";
      if (waiting && (!waiting.check || requested === waiting) && !refreshQueued) {
        if (stillRequested(waiting)) steamWarning(key === "STEAM_LOGIN_REQUIRED" ? "waitingLogin" : "unavailable");
        cancelWait();
      }
    }
    if (routingRevision === ticket) routingRevision = undefined;
    resumeRequest();
    if (!window.LauncherActivity.hidden || joining()) sync();
    schedule();
  }
  window.addEventListener("bh-activity", ({detail:hidden}) => {
    clearTimeout(timer);
    if (hidden) {
      endSteamInteraction();
      if (joining()) schedule();
      return;
    }
    refreshSteam();
  });
  async function send(action, fields = {}) {
    if (pending || switchingRoom()) return;
    const context = steamContext;
    if (["join","joinFriend","accept","leave","disconnect"].includes(action)) team.cancel();
    pending = action;
    pollError = "";
    revision++;
    clearTimeout(timer);
    if (action !== "compare") error = "";
    if (action === "compare" || action === "fix") {
      compareTried = true;
      if (action === "compare") plan = null;
    }
    sync();
    try {
      if (action === "compare" || action === "fix") {
        const id = target();
        if (state.role !== "guest" || state.phase !== "compare" || state.profile !== id) return;
        const result = action === "compare" ? await call(action)
          : await foreground("mods", id, st("fix"),
            () => invoke("mods", {id, op: {action: "syncFix", ...fields}}),
            token => invoke("mods", {id, op: {action: "discard", token}}));
        if (!result || id !== target()) return;
        plan = result;
        if (plan.plan?.allowed && plan.token) {
          apply(await call("ready", {token: plan.token}));
        }
      } else {
        apply(await call(action, fields));
        if (["invite", "reinvite"].includes(action) && fields.peer && canInvite() && fields.lobby === state.lobby)
          invitedUntil.set(fields.peer, performance.now() + 12000);
        if (action === "inviteGroup" && hosting() && fields.lobby === state.lobby && fields.owner === state.selfId)
          team.result(state.inviteResult, fields.peers);
      }
    } catch (e) {
      const key = String(e?.message || e);
      if (steamFailure(key) && ["host","join","joinFriend","accept"].includes(action)) {
        // Steam may have exited after an online snapshot. Ask for the
        // cause only. A sent command must never be automatically replayed.
        let cause = key === "STEAM_LOGIN_REQUIRED" ? "waitingLogin" : "unavailable";
        const id = target();
        if (window.__BH_DESK) {
          try {
            const next = await invoke("coop", {id, op:{action:"status"}, steamAction:true});
            if (id === target()) {
              apply(next);
              if (!next.connected && steamMessages.has(next.steamStage)) cause = next.steamStage;
            }
          } catch { /* An unknown IPC failure is not proof of a missing client. */ }
        }
        if (context === steamContext && !window.LauncherActivity.hidden &&
            page === "coop" && id === target()) steamWarning(cause);
      } else {
        error = action === "connect" ? "" : key;
      }
      if (action === "fix") {
        // The consumed token is no longer usable even if a download failed.
        compareTried = false;
        plan = null;
      }
    } finally {
      pending = "";
      sync();
      schedule();
      flushRefresh();
    }
  }

  function bannerSync() {
    const invite = state.invite && validCode(state.invite.lobby) && validCode(state.invite.peer) && (!room() ||
      (state.role === "guest" && state.invite.lobby === state.lobby)) && state.invite;
    const request = state.role === "host" && state.guests.some(g => g.phase === "waiting");
    const visible = !!invite && !invite.accepted;
    $("#networkPlay").toggleAttribute("data-incoming", visible || request);
    const key = JSON.stringify([lang, visible, invite, pending, !!waiting, target(), canAttempt(), state.role, state.lobby,BlockHarborLocales.has(lang)]);
    if (key === seen) return;
    seen = key;
    banner.hidden = !visible;
    banner.replaceChildren();
    if (!visible) return;
    // Bind both decisions to the exact invitation rendered. A late click
    // cannot dismiss or accept a different sender after a status change.
    const decide = action => {
      if ((room() && (state.role !== "guest" || state.lobby !== invite.lobby)) || !accept.isConnected || state.invite?.peer !== invite.peer ||
          state.invite?.lobby !== invite.lobby || state.invite?.accepted ||
          (action === "accept" && !canAttempt())) return;
      const fields = {lobby: invite.lobby, peer: invite.peer};
      if (action === "accept") requestPlay(action, fields);
      else {
        cancelWait();
        send(action, fields);
      }
    };
    const accept = button("Accept", t("approve"), () => decide("accept"), "check", "btn main", !!waiting || !canAttempt());
    const dismiss = button("Dismiss", t("reject"), () => decide("dismiss"), "close");
    const content = head(t("invitation"));
    content.append(el("bdi", invite.name));
    banner.append(row(content, accept, dismiss));
  }
  function joinGame() {
    if (target() !== active()?.id) {
      return button("Select",instance().name,()=>update({action:"selectContext",id:target()}).catch(report),"layers","btn",busy());
    }
    if (needsProfile()) return button("Player", t("profile"), () => editPlayer(), "user", "btn main", busy());
    return button("Play", t("play"), () => {
      if (state.phase !== "ready" || state.profile !== target() || !state.token) return;
      const match = /^1\.(\d+)(?:\.|-|$)/.exec(active().version);
      const legacy = !!match && Number(match[1]) < 20;
      start("launch", undefined, undefined, {address: "", token: state.token, coop: true, legacy});
    }, "play", "btn main", busy());
  }
  function entryCard(id, title, icon) {
    const heading = el("h2", "", "coop-title", id + "Title");
    heading.innerHTML = ic(icon);
    heading.append(t(title));
    const card = el("section", "", "panel coop-box coop-entry", id);
    card.setAttribute("aria-labelledby", heading.id);
    card.append(heading);
    return card;
  }
  function hostForm() {
    const card = entryCard("Host", "hostTitle", "world");
    const valid = validPort;
    const input = field("Port", "port", port, 5, value => {
      if (waiting?.action === "host") { cancelWait(); queueMicrotask(sync); }
      cancelDiscovery();
      if (!value) nextDetect = 0;
      port = value;
      detected = false;
      if (error === "WORLD_NOT_OPEN") error = "";
      changed();
    });
    input.disabled = room() || !!pending || switchingRoom();
    const hint = el("p", "", "", "PortHint");
    input.setAttribute("aria-describedby", hint.id + " coopPortWarning");
    hint.setAttribute("role", "status");
    const detect = button("Detect", t("automatic"), () => {
      if (detect.isConnected) findPort();
    }, "refresh", "btn", room() || !!waiting || !canAttempt());
    const lane = row(input, detect);
    lane.classList.add("coop-input");
    const startButton = button("Start", t(pending === "host" ? "connecting" : "start"), () => {
      if (startButton.isConnected && !room() && canAttempt() && valid()) requestPlay("host", {
        // Revalidate an automatic port against the game PID in Rust. The
        // default room never opts the host into sending hashes to Modrinth.
        port: port && !detected ? Number(port) : null, limit: players - 1, online: false, strict: true
      });
    }, "users", "btn main");
    function changed() {
      startButton.disabled = room() || !!pending || !!waiting || !canAttempt() || !valid();
      portWarning.paint(input, !valid());
      // The port itself is the result of discovery. Only malformed manual
      // input needs explanatory text. Never move both cards as LAN starts.
      write(hint,valid() ? "" : t("badPort"));
      hint.className = "coop-range";
      hint.hidden = !hint.textContent;
    }
    card.syncPort=()=>{
      if (input.value.trim()!==port) input.value=port;
      changed();
    };
    card.append(lane, startButton, hint);
    return card;
  }
  // Only a Rich Presence record published by BlockHarbor is eligible.
  // Never turn an unrelated Spacewar session into a join target.
  function openLobbies() {
    return state.connected && !room() ? (state.friends || []).filter(f =>
      f.online && /^\d{1,20}$/.test(f.id) && /^\d{1,20}$/.test(f.lobby)) : [];
  }
  let selectedHost = null;
  function guestForm() {
    const card = entryCard("Guest", "guestTitle", "users");
    let choices = openLobbies();
    const go = button("Join", t(["join", "joinFriend"].includes(pending) ? "connecting" : "join"), () => {
      if (!go.isConnected || room() || !canAttempt() || !validCode(code)) return;
      if (!selectedHost) requestPlay("join", {lobby:code});
      else if (openLobbies().some(f => f.id === selectedHost && f.lobby === code))
        requestPlay("joinFriend", {lobby:code, peer:selectedHost});
    }, "arrow", "btn main");
    const changed = () => go.disabled = room() || !!pending || !!waiting || !canAttempt() || !validCode(code);
    const hosts = el("select", "", "field", "OpenLobbies");
    const input = field("Code", "lobby", code, 20, value => {
      if (waiting?.action === "join") { cancelWait(); queueMicrotask(sync); }
      code = value;
      selectedHost = null;
      hosts.value = "";
      changed();
    });
    input.disabled = room() || !!pending || switchingRoom();
    input.onkeydown = e => { if (e.key === "Enter") go.click(); };
    const lane=row(input);
    lane.classList.add("coop-input");
    hosts.setAttribute("aria-label", t("openLobbies"));
    hosts.onchange = () => {
      if (!hosts.isConnected || pending || room()) return;
      const current = choices.find(f=>f.id===hosts.value);
      selectedHost = current?.id || null;
      input.value = code = current?.lobby || "";
      changed();
    };
    let previous;
    card.syncLobbies = () => {
      choices=openLobbies();
      if (selectedHost && (room() || !choices.some(f => f.id === selectedHost && f.lobby === code))) {
        // A changed or closed room must not silently turn a friend choice
        // into a raw code owned by someone else.
        selectedHost = null;
        code = "";
      }
      if (input.value.trim()!==code) input.value=code;
      const key=JSON.stringify(choices.map(f=>[f.id,f.name]));
      if (key!==previous) {
        previous=key;
        if (choices.length) {
          const options=new Map([...hosts.options].map(o=>[o.value,o]));
          const fresh=[{id:"",name:t("openLobbies")},...choices].map(f=>{
            const old=options.get(f.id);
            return old && old.text===f.name ? old : new Option(f.name,f.id);
          });
          reconcile(hosts,fresh);
          if (hosts.parentNode!==lane) lane.append(hosts);
        } else hosts.remove();
      }
      if (hosts.value!==(selectedHost || "")) hosts.value=selectedHost || "";
      changed();
    };
    card.append(lane,go);
    return card;
  }
  function person(name, detail) {
    const label = el("div", "", "coop-person");
    const glyph = el("span", "", "coop-avatar");
    glyph.innerHTML = ic("user");
    const data = el("div");
    data.append(el("bdi", name));
    if (detail) data.append(detail);
    label.append(glyph, data);
    return label;
  }
  function friends() {
    const present = new Set();
    const lobby = state.lobby;
    let atCapacity = full();
    const roster = () => atCapacity ? [] : state.friends.filter(f => f.online && !present.has(f.id))
      .sort((a,b)=>Number(team.pinned(b.id))-Number(team.pinned(a.id)));
    let list=[];
    const card = el("section", "", "panel", "Friends");
    const header = el("h2");
    const toggle = el("button", "", "", "FriendsToggle");
    toggle.type = "button";
    toggle.setAttribute("aria-label", t("friends"));
    toggle.append(el("span", t("friends")), el("span", String(list.length), "coop-count"));
    toggle.insertAdjacentHTML("beforeend", ic("down"));
    const group = el("div", "", "coop-group", "FriendsList");
    toggle.setAttribute("aria-controls", group.id);
    const expand = open => {
      friendsOpen = open;
      group.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
    };
    expand(friendsOpen);
    toggle.onclick = () => expand(!friendsOpen);
    header.append(toggle);
    card.append(header, group);
    card.setAttribute("aria-labelledby", toggle.id);
    const body = el("div", "", "coop-friends"), cache=new Map();
    const empty=el("p");
    let filter;
    const drawList = () => {
      const key = friendQuery.trim().toLocaleLowerCase(lang);
      const matches = key ? list.filter(f => f.name.toLocaleLowerCase(lang).includes(key)) : list;
      const next=[],live=new Set();
      if (!matches.length) {
        live.add("empty");
        next.push(retain(cache,"empty",[],()=>el("p",t("noMatch"))));
      }
      for (const f of matches.slice(0, visibleFriends)) {
        const sent = invitedUntil.has(f.id);
        live.add(f.id);
        next.push(retain(cache,f.id,[f.name,sent,team.contact(f.id),team.pinKey(f.id),
          state.removed?.includes(f.id),pending],()=>{
          const control = button("Invite" + f.id, t(sent ? "invited" : "invite"), () => {
            if (!control.isConnected || !canInvite() || state.lobby !== lobby || full() ||
                invitedUntil.has(f.id) || !state.friends.some(peer => peer.id === f.id && peer.online) ||
                state.guests.some(guest => guest.id === f.id)) return;
            send("invite", {lobby, peer: f.id});
          }, sent ? "check" : "share", "btn", sent);
          control.classList.add("coop-friend");
          const hint = state.removed?.includes(f.id) ? el("p",t("reinvite"),"coop-reinvite") : null;
          const pin = team.pinButton(f.id,"Friend"+f.id);
          const member = person(f.name,hint || team.presence(team.contact(f.id)));
          return pin ? row(member,pin,control) : row(member,control);
        }));
      }
      if (matches.length > visibleFriends) {
        live.add("more");
        next.push(retain(cache,"more",[pending],()=>button("More",t("more"),()=>{
          visibleFriends+=24;
          drawList();
        },"down","linkbtn")));
      }
      reconcile(body,next);
      prune(cache,live);
    };
    card.syncFriends=()=>{
      present.clear();
      for (const guest of state.guests) present.add(guest.id);
      atCapacity=full();
      list=roster();
      write(toggle.querySelector(".coop-count"),String(list.length));
      if (friendsOpen===group.hidden) expand(friendsOpen);
      if (!list.length && (!filter || !friendQuery && document.activeElement!==filter)) {
        write(empty,t(atCapacity ? "FULL" : "noFriends"));
        reconcile(group,[empty]);
        cache.clear();
        return;
      }
      if (!filter && (list.length>8 || friendQuery)) {
        filter = el("input", "", "field", "Search");
        filter.type = "search";
        filter.maxLength = 128;
        filter.value = friendQuery;
        filter.placeholder = filter.ariaLabel = t("search");
        filter.oninput = () => {
          friendQuery = filter.value;
          visibleFriends = 24;
          drawList();
        };
      }
      if (filter && filter.value!==friendQuery) filter.value=friendQuery;
      drawList();
      reconcile(group,filter?[filter,body]:[body]);
    };
    return card;
  }
  function measures(stats) {
    // No placeholder diagnostics while a handshake is still in progress.
    const details = [];
    if (Number.isFinite(stats?.pingMs)) details.push(t("ping") + " " + stats.pingMs + " " + t("ms"));
    if (Number.isFinite(stats?.lossPct))
      details.push(t("loss") + " " + stats.lossPct.toLocaleString(lang, {maximumFractionDigits: 1}) + "%");
    if (stats?.route === "relay") details.push(t("relay"));
    return details.join(" · ");
  }
  function metrics(stats) {
    const node = el("p", measures(stats), "coop-stats");
    node.hidden = !node.textContent;
    return node;
  }
  function peer(g, index) {
    const actions = row();
    const item = el("div", "", "coop-peer");
    const props = {peer: g.id};
    // A delayed click (including a ban confirmation) cannot target a guest
    // with the same Steam ID in a different session.
    const profile = target(), roomId = state.lobby, token = state.token;
    const current = () => item.isConnected && hosting() && target() === profile &&
      state.lobby === roomId && state.token === token && state.guests.some(peer => peer.id === g.id);
    const waiting = g.phase === "waiting";
    const stage = t(waiting ? "request" : g.phase === "ready" ? "onlineGame" : "sync");
    const detail = el("div", "", "coop-peer-status");
    const status = el("p", waiting ? stage + " · SteamID " + g.id : stage, "coop-peer-phase");
    status.dataset.phase = g.phase;
    detail.append(status, metrics(g.stats));
    const identity = person(g.name, detail);
    if (waiting) {
      actions.append(button("Approve" + index, t("approve"),
        () => current() && send("approve", {...props, remember: false}), "check", "btn main"),
        button("Reject" + index, t("reject"), () => current() && send("reject", props)));
    } else {
      if (g.canReinvite) {
        const lobby = state.lobby, sent = invitedUntil.has(g.id);
        const retry = button("Reinvite" + index, t(sent ? "invited" : "invite"), () => {
          if (retry.isConnected && hosting() && state.lobby === lobby && !invitedUntil.has(g.id) &&
              state.guests.some(peer => peer.id === g.id && peer.canReinvite)) {
            send("reinvite", {lobby, peer:g.id});
          }
        }, sent ? "check" : "share", "btn", sent);
        actions.append(retry);
      }
      actions.append(button("Kick" + index, t("kick"), () => current() && send("kick", props)));
    }
    actions.append(button("Ban" + index, t("ban"), () =>
      current() && confirm(t("ban"), g.name + " · " + t("banHint"), () => current() && send("ban", props)), "", "btn danger"));
    item.append(row(identity, actions));
    return item;
  }
  function hostRoom() {
    const card = entryCard("Host", "hostTitle", "world");
    const admitted = 1 + state.guests.filter(g => g.phase !== "waiting").length;
    const counter = el("span", t("players") + " · " + admitted + " / " + players, "", "Players");
    const title = row(card.firstChild, counter);
    card.append(title);
    const lobby = state.lobby;
    if (hosting()) {
      // Keep the decimal string intact. Steam lobby identifiers exceed the
      // largest integer that JavaScript can represent exactly.
      const value = el("strong", lobby, "", "Lobby");
      value.dir = "ltr";
      const label = el("p", t("lobby"), "", "LobbyLabel");
      const details = el("div", "", "coop-address");
      details.append(label, value);
      const copyButton = button("CopyLobby", t("copyCode"), () => {
        if (copyButton.isConnected && hosting() && state.lobby === lobby) copy(lobby, copyButton);
      }, "copy");
      copyButton.setAttribute("aria-describedby", label.id + " " + value.id);
      const lane = row(details, copyButton);
      lane.classList.add("coop-lobby");
      card.append(lane);
    } else {
      const status = el("p", t("connecting"), "coop-creating");
      status.setAttribute("role", "status");
      card.append(status);
    }
    const stop = button("Leave", t("stop"), () => {
      if (card.isConnected && state.role === "host" && state.lobby === lobby) send("leave");
    }, "", "btn danger");
    if (hosting()) {
      const open = state.invitationsOpen === false;
      const change = button("Admissions", t(open ? "openInvites" : "closeInvites"), () => {
        if (change.isConnected && hosting() && state.lobby === lobby &&
            open === (state.invitationsOpen === false)) send("setInvitations", {lobby, open});
      });
      const actions = row(change, stop);
      actions.classList.add("coop-host-actions");
      card.append(actions);
    } else card.append(stop);
    return card;
  }
  let readyKey = "", readyDifferences = [];
  function syncReadyDifferences() {
    // The native observer also verifies games while this WebView is sleeping.
    // Read a compact report once per accepted connection, never on every poll.
    const key = () => state.role === "guest" && state.phase === "ready" && state.differenceRevision
      ? JSON.stringify([state.profile, state.lobby, state.token, state.differenceRevision]) : "";
    const next = key();
    if (next === readyKey) return;
    readyKey = next;
    readyDifferences = [];
    if (next) call("differences", {token:state.token}).then(items => {
      if (next !== readyKey || next !== key() || !Array.isArray(items)) return;
      readyDifferences = items;
      drawn = null;
      sync();
    }).catch(() => {
      // A stale session can disappear between poll and display. Avoid a
      // tight retry loop, and allow the next room to request its own list.
      setTimeout(() => {
        if (next === readyKey) readyKey = "";
      }, 5000);
    });
  }
  // Required files and server-only guest extras block the tunnel. A local
  // renderer or HUD can differ without becoming an action in the review.
  function guestPlan() {
    const blocked = state.phase === "compare" && plan && !plan.plan?.allowed;
    const info = state.phase === "ready" ? readyDifferences : [];
    if (!blocked && !info.length) return;
    const title = el("h2", t("differences"), "", "DifferenceTitle");
    const header = row(title);
    const card = box(header);
    card.classList.add("coop-plan");
    card.id = "coopDifferences";
    card.setAttribute("aria-labelledby", title.id);
    if (blocked && plan.incompatible) {
      const game = plan.manifest.game;
      const label = [t("leave"), t("create")].join(" · ");
      header.append(button("Create", label, () => confirm(label, t("stopHint"), async () => {
        await send("leave");
        if (!room() && !busy()) openEditor(null, game);
      }), "plus", "btn", busy()));
      card.append(el("p", [st("incompatible"), loaders[game.loader] || game.loader, game.loaderVersion,
        "Minecraft " + game.minecraft].filter(Boolean).join(" · ")));
      return card;
    }
    const server = el("section", "", "coop-side", "ServerMods");
    const client = el("section", "", "coop-side", "ClientMods");
    const columns = el("div", "", "coop-diff-columns");
    columns.append(server, client);
    server.append(el("h3", t("serverMod")));
    client.append(el("h3", t("clientMod")));
    function line(column, name, detail, group) {
      const item = el("div", "", "coop-diff-line");
      const label = el("bdi", name);
      item.append(label, el("small", detail));
      item.dataset.group = group;
      column.append(item);
    }
    function optional(id, host, guest) {
      const details = [host && t("visitHost") + " · " + host, guest && st("local") + " · " + guest];
      line(client, id, details.filter(Boolean).join("  /  "), "clientOnly");
    }
    for (const item of info) optional(item.id, item.host, item.guest);
    if (blocked) {
      const result = plan.plan;
      const fix = button("Fix", t("repairDifference"), review, "puzzle", "btn main",
        !result.canFix || !plan.token || busy() || playing());
      fix.setAttribute("aria-haspopup", "dialog");
      header.append(fix);
      const swaps = new Map(result.items.filter(i => i.status === "mismatch" &&
        i.action === "quarantine").map(i => [i.target, plan.locals[i.local]]));
      for (const item of result.items) {
        const local = plan.locals[item.local], remote = plan.manifest.files[item.target];
        if (item.action === "none") {
          if (["optional", "client-only"].includes(item.status) &&
              (!remote || !local || remote.hashes?.sha512 !== local.sha512)) {
            optional(remote?.modId || local?.ids?.[0] || local?.path, remote?.version, local?.version);
          }
          continue;
        }
        if (item.status === "mismatch" && item.action === "quarantine") continue;
        const remove = item.action === "quarantine";
        const file = remove || !remote ? local : remote;
        const previous = swaps.get(item.target);
        const version = !remove && previous ? previous.version + " → " + file.version : file.version;
        const key = item.action === "manual" ? "manual" :
          remove ? "quarantine" : item.action === "enable" ? "actEnable" : item.action;
        line(server, file.modId || file.ids?.[0] || file.path,
          [version, st(key)].filter(Boolean).join(" · "), key);
      }
      if (!result.canFix) card.append(el("p", t("manualDifference"), "sync-attention"));
      else if (playing()) card.append(el("p", t("closeGame")));
      else if (result.downloadBytes) card.append(el("p", st("total") + " · " + size(result.downloadBytes)));
    }
    for (const side of [client, server]) {
      if (side.childElementCount === 1) side.append(el("p", "—"));
    }
    card.append(columns);
    return card;
  }
  function review() {
    if (dialog.open || busy() || !plan?.plan?.canFix || state.phase !== "compare") return;
    const {plan: {items, downloadBytes}, token} = plan;
    const body = el("div", "", "", "Review");
    const title = el("h2", st("fixTitle"), "", "Prompt");
    const info = el("p", [instance().name, st("total"), size(downloadBytes)].join(" · "), "mod-destination");
    const cancel = button("Cancel", t("cancel"), () => dialog.close());
    cancel.autofocus = true;
    const apply = button("Confirm", st("apply"), () => {
      dialog.close();
      if (plan?.token === token && !busy()) send("fix", {token, large: !!$("#coopLarge")?.checked});
    }, "", "btn main");
    body.append(el("p", st("safety")), ...items.filter(i => i.action !== "none").map(i => rows.actionRow(i, true)));
    if (downloadBytes > 500 * 1024 * 1024) {
      apply.disabled = true;
      body.append(tick("Large", st("large"), false, value => apply.disabled = !value));
    }
    dialog.replaceChildren(title, info, body, row(cancel, apply));
    dialog.showModal();
    body.scrollTop = 0;
  }
  function guestPanel() {
    const card = entryCard("Guest", "guestTitle", "users");
    const phase = {
      waiting: "connecting", syncing: "sync", compare: plan ? "admissionPaused" : "sync",
      ready: playing() ? "onlineGame" : "ready", reconnecting: "reconnecting"
    }[state.phase] || "connecting";
    const status = el("p", t(phase), "", "GuestStatus");
    status.dataset.phase = state.phase;
    status.setAttribute("role", "status");
    // Before Steam returns the actual owner, the name can be the local
    // player's. Never render it, the join token or the local tunnel port.
    const identity = phase === "connecting" || !state.name ? null : el("bdi", state.name, "coop-host-name");
    const info = row();
    if (identity) info.append(identity);
    info.classList.add("coop-session");
    if (/^\d{1,20}$/.test(state.lobby)) {
      const code = el("bdi", state.lobby, "", "GuestLobby");
      code.dir = "ltr";
      const details = el("div", "", "coop-guest-code");
      details.append(el("p", t("lobby")), code);
      info.append(details);
    }
    const connection = row(status, metrics(state.stats));
    connection.classList.add("coop-connection");
    const session = el("div", "", "coop-session-info");
    if (info.childElementCount) session.append(info);
    session.append(connection);
    card.append(session);
    const lobby = state.lobby;
    const actions = row();
    actions.classList.add("coop-guest-actions");
    if (state.profile && !instance()) {
      card.append(el("p", t("switchProfile"), "coop-error"));
    } else if (state.phase === "ready" && state.port && state.token && !playing() && instance()?.installed) {
      actions.append(joinGame());
    }
    actions.append(button("Leave", t("leave"), () => {
      if (card.isConnected && state.role === "guest" && state.lobby === lobby) send("leave");
    }, "", "btn danger"));
    card.append(actions);
    const profile = instance();
    if (state.phase === "ready" && state.port && state.token && profile?.installed &&
        isVanilla18(profile) && (!playing() || !gameFor(target())?.lanPatch)) {
      // Both launch routes use the same client. An older running process
      // has to exit first, even if the Steam connection is ready now.
      card.append(el("p", t(playing() ? "vanilla18Restart" : "vanilla18Join"), "", "Vanilla18"));
    }
    return card;
  }
  // Local history is independent of the Steam connection and busy indicator.
  // Keep history connected across room refreshes so details stay open.
  const visits = el("section", "", "panel", "Visits");
  const visitPreview = 2;
  let visitsOpen = false;
  let visitItems = [], visitRequest = 0, visitKey = null, visitFailed = false, clearing = false;
  const team=createCoopTeam({el,row,reconcile,retain,prune,button,person,t,dialog,call,send,switchRoom,renderVisits,
    invitedUntil,refresh:()=>{drawn=null;sync();},
    get:()=>({state,pending,hosting:hosting(),full:hosting() && (!canInvite() || full()),target:target(),poll})});
  const visitCache=new Map();
  let historyOwner="";
  function renderVisits() {
    team.render();
    const expanded = new Set([...visits.querySelectorAll("details[open]")].map(node => node.dataset.visitId));
    visits.lang = lang;
    const clear = button("ClearVisits", t("visitClear"), () => refreshVisits(true), "trash");
    clear.disabled = clearing || !visitItems.length;
    const title = el("h2", t("visitTitle"), "", "VisitTitle");
    visits.setAttribute("aria-labelledby", title.id);
    const next=[retain(visitCache,"header",[clear.disabled],()=>row(title,clear))];
    next[0].querySelector("button").disabled=clear.disabled;
    const live=new Set(["header","empty","toggle"]);
    if (!visitItems.length && !visitFailed && visitLoaded) next.push(retain(visitCache,"empty",[],()=>el("p", t("visitEmpty"), "empty")));
    // History arrives newest first. Only render the preview until expanded,
    // keeping the complete snapshot for Clear and revision reconciliation.
    const overflow = visitItems.length > visitPreview;
    if (!overflow) visitsOpen = false;
    for (const item of visitsOpen ? visitItems : visitItems.slice(0, visitPreview)) {
      const key="visit:"+item.id;
      live.add(key);
      next.push(retain(visitCache,key,[item,team.visitState(item)],()=>{
        const card = el("article", "", "diagnostic-finding");
        const when = new Date(item.visited).toLocaleString(lang, {dateStyle:"medium", timeStyle:"short"});
        const heading = el("h3");
        heading.append(el("bdi", item.server), " · ", el("bdi", item.profile));
        const timestamp = el("small", when);
        timestamp.setAttribute("aria-label", t("visitDate") + " " + when);
        const info = el("p");
        info.append(t("visitHost") + " ", el("bdi", item.host), " · ", t("visitGuest") + " ", el("bdi", item.guest), " · ", timestamp);
        const details = el("details");
        details.dataset.visitId = item.id;
        details.open = expanded.has(item.id);
        const values = el("dl");
        for (const [label, value] of [["visitLoader", loaders[item.loader] || item.loader], ["visitVersion", item.version],
            ["visitServer", item.server], ["visitHost", item.host], ["visitGuest", item.guest], ["visitDate", when]]) {
          const field = el("dd");
          field.append(el("bdi", value));
          values.append(el("dt", t(label)), field);
        }
        details.append(el("summary", t("visitDetails")), values);
        const header=el("div","","coop-history-heading");
        const summary=el("div","","coop-history-summary");
        summary.append(heading,info);
        header.append(summary);
        team.decorate(header,details,item);
        card.append(header,details);
        return card;
      }));
    }
    if (overflow) {
      const toggle = button("ToggleVisits", t(visitsOpen ? "visitCollapse" : "visitExpand"), () => {
        visitsOpen = !visitsOpen;
        renderVisits();
        visits.querySelector("#coopToggleVisits").focus();
      }, "down");
      toggle.disabled = false; // This local action never depends on Steam.
      toggle.setAttribute("aria-expanded", String(visitsOpen));
      next.push(retain(visitCache,"toggle",[visitsOpen],()=>toggle));
    }
    prune(visitCache,live);
    reconcile(visits,next);
  }
  let visitLoaded=false, visitRetryAt=0;
  async function refreshVisits(clear = false) {
    if (clearing) return;
    const ticket = ++visitRequest;
    visitRetryAt = 0;
    clearing = clear;
    if (clear) team.cancel();
    if (clear) visits.querySelector("#coopClearVisits").disabled = true;
    try {
      const records = clear
        ? await call("clearHistory", {keys: visitItems.map(item => item.id)})
        : await call("serverHistory");
      if (ticket !== visitRequest) return;
      if (!Array.isArray(records)) throw new Error("VISIT_HISTORY");
      visitItems = records;
      visitLoaded=true;
      visitFailed = false;
      DownloadDock.clearAlert("visits");
    } catch {
      if (ticket === visitRequest) {
        // Reuse the normal lobby poll after a transient database read error.
        // Never repeat a clear, or extend a warning on every failed retry.
        if (!clear) visitRetryAt = performance.now() + 1000;
        if (page === "coop" && (clear || !visitFailed)) DownloadDock.warn(t("visitFailed"),"visits");
        visitFailed = true;
      }
    } finally {
      if (ticket === visitRequest) {
        clearing = false;
        renderVisits();
      }
    }
  }
  function syncVisits() {
    if (historyOwner!==team.account()) {
      historyOwner=team.account();
      ++visitRequest;
      visitItems=[];
      visitRetryAt=0;
      visitLoaded=false;
      visitCache.clear();
      visitKey=null;
      visitFailed=clearing=visitsOpen=false;
      renderVisits();
    }
    const key = [team.revision(),state.visitRevision || 0].join("/");
    if (!clearing && (visitKey !== key || (visitRetryAt && performance.now() >= visitRetryAt))) {
      visitKey = key;
      refreshVisits();
    }
    team.paint();
  }

  const blocks=new Map(),guestRows=new Map(),forms=el("div","","coop-forms");
  // The same scroll owner survives every Steam status snapshot.
  const details=el("div","","coop-details","Details");
  let lastIssue = "";
  function draw() {
    const focus = panel.contains(document.activeElement) ? document.activeElement.id : "";
    const selection = focus && document.activeElement.selectionStart != null
      ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
    // Passive Steam availability is not an action error. Preserve actual
    // host/join/invite failures even if the next status read succeeds.
    const issue = [error, pollError, state.error].find((reason, i) => {
      const key = String(reason?.message || reason);
      if (i && steamFailure(key)) return false;
      return reason && !["WORLD_NOT_OPEN", "HOST_CLOSED"].includes(key);
    });
    const profiles=choices();
    const heading=retain(blocks,"head",[target(),!!pending,!!waiting?.show,profiles.map(p=>[p.id,p.name,
      openRooms().find(r=>r.profile===p.id)?.lobby])],()=>{
      const heading = el("div", "", "page-head", "Heading");
      heading.append(el("h1", t("network")));
      if (profiles.length>1) {
        const picker=el("select","","field coop-room-picker","RoomPicker");
        picker.setAttribute("aria-label",window.BlockHarborLanguage?.text("Сборка") || "Сборка");
        for (const p of profiles) {
          const entry=openRooms().find(r=>r.profile===p.id);
          picker.append(new Option(p.name+(entry?.lobby ? " · "+entry.lobby : ""),p.id));
        }
        picker.value=target();
        picker.disabled=!!pending;
        picker.onchange=()=>switchRoom(picker.value);
        heading.append(picker);
      }
      if (waiting?.show) {
        const status = el("p", t("steamWaiting"));
        status.setAttribute("role", "status");
        const stop = button("CancelWait", t("cancel"), () => {
          if (!stop.isConnected) return;
          cancelWait();
          sync();
          schedule();
        });
        heading.append(row(status, stop));
      }
      return heading;
    });
    const sections=[];
    const reason=issue ? message(issue) : "";
    if (reason!==lastIssue) {
      lastIssue=reason;
      DownloadDock.warn(reason,"coop");
    }
    const host = state.connected && state.role === "host";
    const guest = state.connected && state.role === "guest";
    const identity=[state.selfId,target(),state.connected,state.role,state.lobby,state.token];
    const controls=[...identity,pending,!!waiting,canAttempt()];
    const left=retain(blocks,"host",[...controls,hosting(),state.invitationsOpen,!!instance()],()=>{
      const card=host ? hostRoom() : hostForm();
      if (host && state.profile && !instance()) card.append(el("p", t("switchProfile"), "coop-error"));
      return card;
    });
    left.syncPort?.();
    if (host) write(left.querySelector("#coopPlayers"),
      t("players")+" · "+(1+state.guests.filter(g=>g.phase!=="waiting").length)+" / "+players);
    const right=retain(blocks,"guest",guest?[...controls,state.phase,state.name,state.profile,state.port,
      !!plan,instance(),active()?.id,needsProfile(),busy(),playing(),gameFor(target())?.lanPatch]:controls,
      guest?guestPanel:guestForm);
    right.syncLobbies?.();
    reconcile(forms,[left,right]);
    sections.push(banner,team.note);
    if (guest) {
      const differences=retain(blocks,"plan",[...identity,state.phase,plan,readyDifferences,pending,busy(),playing()],guestPlan);
      if (differences) sections.push(differences);
    } else blocks.delete("plan");
    if (hosting()) {
      if (state.guests.length) {
        const members=retain(blocks,"peers",identity,()=> {
          const parent=box(el("h3",t("guests")));
          parent.id="coopGuests";
          return parent;
        });
        const rows=state.guests.map((g,i)=>retain(guestRows,g.id,[...identity,i,
          g.name,g.phase,g.canReinvite,invitedUntil.has(g.id),pending],()=>peer(g,i)));
        prune(guestRows,new Set(state.guests.map(g=>g.id)));
        reconcile(members,[members.firstElementChild,...rows]);
        sections.push(members);
      } else guestRows.clear();
    } else {
      guestRows.clear();
      blocks.delete("peers");
    }
    if (canInvite()) {
      const friendsCard=retain(blocks,"friends",identity,friends);
      friendsCard.syncFriends();
      sections.push(friendsCard);
    } else blocks.delete("friends");
    sections.push(team.surface,visits);
    reconcile(details,sections);
    reconcile(panel,[heading,forms,details]);
    const restored = focus && document.getElementById(focus);
    if (restored && document.activeElement!==restored) {
      restored.focus({preventScroll: true});
      if (selection) restored.setSelectionRange(...selection);
    }
  }
  let requestedLobbyLanguage;
  function sync() {
    if (viewingCoop && page !== "coop") endSteamInteraction();
    viewingCoop = page === "coop";
    if (!entered && model && (window.__BH_DESK || page === "coop")) {
      entered = true;
      if (page==="coop" || window.__BH_DISPLAYED) setTimeout(refreshSteam,0);
      else window.addEventListener("bh-home-painted",refreshSteam,{once:true});
    }
    if (!window.__BH_DESK && page !== "coop") entered = false;
    const selected=workingProfile()?.id;
    if (!pending && selected && libraryChoice!==selected) {
      const was=libraryChoice;
      libraryChoice=selected;
      if (was && selected!==target() && (state.connected || waiting)) {
        switchRoom(selected);
      } else if (!state.connected || !room()) routed=selected;
    }
    if (waiting && !stillRequested(waiting)) cancelWait();
    const p = instance();
    const entry = $("#networkPlay");
    // The sidebar belongs to the main UI. A separate legacy lobby
    // language only needs a dictionary once multiplayer is actually open.
    const navLanguage = window.BlockHarborLanguage?.code || "ru";
    const label = coopText[navLanguage]?.network || coopText.ru.network;
    if (entry.getAttribute("aria-label") !== label) entry.setAttribute("aria-label",label);
    if (entry.lastElementChild.textContent !== label) entry.lastElementChild.textContent = label;
    if (page === "coop" && !BlockHarborLocales.has(lang) && requestedLobbyLanguage !== lang) {
      const desired = requestedLobbyLanguage = lang;
      BlockHarborLocales.load(desired).then(ok => {
        if (lang !== desired) return;
        if (!ok) lang = window.BlockHarborLanguage?.code || "ru";
        if (page === "coop" && model) {
          drawn = seen = null;
          sync();
        }
      });
    }
    const pid = gameFor(target())?.pid;
    if (profileId !== p?.id) {
      clearSteamNotice();
      code = "";
      selectedHost = null;
    }
    if (profileId !== p?.id || hadGame !== !!playing() || lastGamePid !== pid) {
      cancelDiscovery();
      lastGamePid = pid;
      profileId = p?.id;
      if (error === "WORLD_NOT_OPEN") error = "";
      detected = false;
      nextDetect = 0;
      port = "";
      drawn = null;
    }
    hadGame = !!playing();
    $("#homeBuild").disabled = !!(interfaceLocked() || pendingSelections || selectionLocked());
    for (const node of [panel, banner, dialog]) {
      if (node.lang!==lang) node.lang=lang;
      const dir=lang==="ar"?"rtl":"ltr";
      if (node.dir!==dir) node.dir=dir;
    }
    team.sync();
    bannerSync();
    Skins.network(state);
    Maintenance.sync();
    if (page !== "coop") {
      cancelDiscovery();
      // Manual changes made in the build editor invalidate a previous plan.
      if (state.phase === "compare" && !pending) {
        compareTried = false;
        plan = null;
        if (dialog.open && $("#coopReview")) dialog.close();
      }
      visitKey = null;
      lastIssue = "";
      drawn = null;
      return;
    }
    refreshPort();
    syncVisits();
    syncReadyDifferences();
    if (state.phase === "compare" && !compareTried && !pending && state.profile === p?.id && canPlay()) {
      send("compare");
      return;
    }
    // Changing only ping/loss must not disrupt typing, focus or file details.
    const key = JSON.stringify([lang, state, team.presenceVersion(), pending, !!waiting, !!waiting?.show, error, pollError, p, choices().map(v=>[v.id,v.name]), needsProfile(), busy(), playing(), canAttempt(), gameFor(target())?.lanPatch],
      (k, v) => k === "stats" || k==="contacts" || k==="inviteResult" || k === "invite" || k === "skins" || k === "png"
        ? undefined : k === "friends" && !canInvite() ? openLobbies() : v);
    if (drawn !== key) {
      drawn = key;
      draw();
    }
    // Reused cards may receive new metrics in the same snapshot.
    {
      const data = state.role === "host" ? state.guests.map(g => g.stats) : [state.stats];
      panel.querySelectorAll(".coop-stats").forEach((node, i) => {
        const text = measures(data[i]);
        if (text !== node.textContent) {
          node.textContent = text;
          node.hidden = !text;
        }
      });
    }
  }
  function skinLanguage(value) {
    if (Object.hasOwn(locales, value) && typeof value === "string") {
      lang = value;
      try { localStorage.setItem(preference, lang); } catch { /* Session only. */ }
    }
    return lang;
  }
  // A cold launch may have started while WebView2 was suspended in the tray.
  const reconcileGuest = () => {
    if (!document.hidden && state.role === "guest" && !job) adoptGuestGame();
  };
  window.addEventListener("focus", reconcileGuest);
  document.addEventListener("visibilitychange", reconcileGuest);
  let presentation = 0;
  window.addEventListener("bh-invite-friends", async event => {
    const id = event.detail;
    if (id != null && !/^[1-9]\d{0,19}$/.test(id)) return;
    const attempt = ++presentation;
    // A hidden WebView may still be completing an old IPC call. Wait for
    // the exact native lobby, without reviving a closed or replaced room.
    for (let retry = 0; retry < 12; retry++) {
      if (attempt !== presentation) return;
      if (!pending && model) await poll();
      if (attempt !== presentation || pending === "leave") return;
      // Guest referrals must use this picker's exact target. Opening Steam's
      // generic overlay would not tell the owner which friend was invited.
      const matching=openRooms().find(r=>r.lobby===id && (r.role==="host" || r.role==="guest"));
      if (matching && !pending && matching.profile!==target()) await switchRoom(matching.profile);
      if (attempt!==presentation) return;
      if (!pending && canInvite() && model) {
        if (id == null ? hosting() : id===state.lobby) break;
      }
      if (id == null || retry === 11) return;
      await new Promise(resolve => setTimeout(resolve, 180));
    }
    friendQuery = "";
    friendsOpen = true;
    drawn = null;
    show("coop");
    requestAnimationFrame(() => {
      if (page !== "coop" || !canInvite() || (id != null && id !== state.lobby)) return;
      const control = panel.querySelector(".coop-friend") || $("#coopFriendsToggle");
      control?.scrollIntoView({block: "center"});
      control?.focus({preventScroll: true});
    });
  });
  function selectionLocked() {
    return ["host","join","joinFriend","accept","fix","compare"].includes(pending);
  }
  function openMenu() {
    drawn = null;
    show("coop");
  }
  return {sync, locales, language: skinLanguage, selectionLocked, openMenu,
    connected:() => state.connected, owns:id => room() && state.profile === id || openRooms().some(r=>r.profile===id)};

})();
