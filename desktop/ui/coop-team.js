"use strict";

// Steam identities are decimal strings end-to-end. A name in a legacy visit
// is display text only. The current Steam account must resolve each recipient.
function createCoopTeam({el, row, reconcile, retain, prune, button, person, t, dialog, get, call, send,
    refresh, switchRoom, renderVisits, invitedUntil}) {
  const people = new Map();
  let owner = "", rosterKey = "", pinVersion = 0;
  let pins = new Set(), saving = false, expanded = false, batch, notice, noticeTimer;
  let chooser, lastKey, contactVersion = 0, presenceVersion = 0;
  const surface = el("section","","panel","Recent");
  const note = el("div","","panel","TeamNote");
  note.setAttribute("role","status");
  const eligible = contact => contact && ["online","playing"].includes(contact.status);
  const inRoom = id => get().hosting && (people.get(id)?.member || get().state.guests.some(g => g.id===id));
  const removed = id => get().state.removed?.includes(id);
  const idsOnly = peers => [...new Set(peers)].filter(id =>
    typeof id==="string" && id!==owner && people.has(id) && !removed(id));
  const recipients = peers => idsOnly(peers).filter(id =>
    eligible(people.get(id)) && !inRoom(id) && !invitedUntil.has(id));
  function feedback(key, sent=0, skipped=0) {
    clearTimeout(noticeTimer);
    if (key && (key!=="teamInvited" || skipped)) {
      DownloadDock.warn(t(key)+(sent?" · "+sent:"")+(skipped?" · "+t("teamSkipped")+" · "+skipped:""),"team");
      key=null;
    }
    notice = key ? {key,sent,skipped} : null;
    if (notice) noticeTimer = setTimeout(()=>{notice=null;refresh();},12000);
    lastKey=null;
  }
  function cancel(key) {
    batch=null;
    feedback(key);
  }
  function result(value,ids) {
    const sent = new Set((value?.sent||[]).filter(id=>ids.includes(id)));
    for (const id of sent) invitedUntil.set(id, performance.now()+12000);
    feedback(sent.size ? "teamInvited" : "teamFail",sent.size,ids.length-sent.size);
  }
  function dispatch(ids) {
    const {state,hosting,full,pending}=get();
    // Filters at click time can be stale after waiting for a world to open.
    // Intersect again, without ever adding a peer to the original selection.
    ids=recipients(ids);
    if (!hosting || !owner || state.selfId!==owner || full || pending || !ids.length) {
      feedback("teamFail");
      refresh();
      return;
    }
    // Clear before the asynchronous IPC. A second poll or activation event
    // must never submit this intent again, even on a partial Steam failure.
    batch=null;
    feedback(null);
    send("inviteGroup",{lobby:state.lobby,owner,peers:ids});
  }
  function advance() {
    const {state,hosting,target,pending}=get();
    if (!batch || batch.selecting) return;
    const b=batch;
    if (performance.now()>=b.until) return cancel("teamExpired");
    if (!state.connected || owner!==b.owner || target!==b.profile ||
        !model?.profiles.some(p=>p.id===b.profile && p.installed) || state.role==="guest" ||
        (state.profile && state.profile!==b.profile) || (b.lobby && state.lobby!==b.lobby) ||
        (b.token && state.token!==b.token)) return cancel("teamGone");
    if (state.role==="host" && state.token) b.token=state.token;
    const pid=gameFor(b.profile)?.pid;
    if (b.pid && pid && pid!==b.pid) return cancel("teamGone");
    if (pid) b.pid=pid;
    if (!hosting && (b.pid || b.launched) && !pid && !busy() && !window.LauncherActivity.hidden) return cancel("teamGone");
    if (!hosting || pending || state.profile!==b.profile) return;
    // Bind the intent to this exact lobby even across an intervening turn.
    b.lobby=state.lobby;
    if (b.flushing) return;
    b.flushing=true;
    queueMicrotask(()=>{
      if (batch!==b) return;
      b.flushing=false;
      const now=get();
      if (now.pending) return;
      if (!now.hosting || now.target!==b.profile || now.state.profile!==b.profile ||
          now.state.lobby!==b.lobby || owner!==b.owner || now.state.selfId!==owner ||
          (b.token && now.state.token!==b.token) || performance.now()>=b.until) {
        cancel("teamGone");
        return refresh();
      }
      batch=null;
      dispatch(b.ids);
    });
  }
  async function prepare(profile,ids,account) {
    if (batch || get().pending || owner!==account || !profile || !ids.length) return;
    const id=profile.id;
    const b=batch={profile:id,name:profile.name,ids,owner,selecting:true,
      pid:gameFor(id)?.pid,until:performance.now()+10*60*1000};
    feedback(null);
    refresh();
    try {
      if (workingProfile()?.id!==id) await update({action:"selectContext",id});
      if (batch!==b) return;
      if (workingProfile()?.id!==id || !workingProfile()?.installed) throw Error();
      if (get().target!==id) await switchRoom(id);
      else await get().poll();
      if (batch!==b) return;
      const current=get();
      if (current.target!==id || !current.state.connected || current.state.selfId!==account ||
          current.state.role==="guest") throw Error();
      b.selecting=false;
      if (!current.hosting && !gameFor(id) && current.state.role==="idle") {
        if (needsProfile()) {
          cancel(null);
          editPlayer();
          return;
        }
        await requestPlay(id, undefined, workingProfile);
        if (batch!==b) return;
        b.launched=true;
        if (!(gameFor(id) || (job?.id===id && job.kind==="launch") || get().hosting)) throw Error();
      }
      advance();
    } catch {
      if (batch===b) cancel("teamGone");
    } finally { refresh(); }
  }
  function pick(ids,previous) {
    const {state,pending}=get();
    if (!owner || pending || batch || dialog.open) return;
    const account=owner;
    const profiles=model.profiles.filter(p=>p.installed &&
      !state.rooms?.some(r=>r.profile===p.id && r.role==="guest") &&
      !(state.role==="guest" && state.profile===p.id));
    const select=el("select","","field","TeamProfile");
    select.setAttribute("aria-label",t("teamPick"));
    for (const p of profiles) {
      const prior=p.id===previous;
      select.append(new Option([p.name,(loaders[p.loader]||p.loader)+" "+p.version,prior?t("teamLast"):""]
        .filter(Boolean).join(" · "),p.id,false,prior));
    }
    if (!profiles.some(p=>p.id===previous) && profiles.some(p=>p.id===active()?.id)) select.value=active().id;
    const heading=el("h2",t("teamPick"),"","Prompt");
    const recipientsLine=el("p","","","TeamRecipients");
    for (const id of ids) {
      if (recipientsLine.childElementCount) recipientsLine.append(", ");
      recipientsLine.append(el("bdi",people.get(id).name));
    }
    const hint=el("p","","","TeamHelp");
    const dismiss=button("TeamDismiss","",()=>dialog.close(),"close","tool");
    dismiss.setAttribute("aria-label",t("cancel"));
    const ok=button("TeamConfirm","",()=>{
      if (!ok.isConnected || !dialog.open || owner!==account || pendingSelections || get().pending || busy()) return;
      const current=recipients(ids);
      const selected=model.profiles.find(p=>p.id===select.value && p.installed);
      if (!selected || !current.length) {
        dialog.close();
        feedback("teamFail");
        refresh();
        return;
      }
      dialog.close();
      prepare(selected,current,account);
    },"","btn main");
    const draw=()=>{
      const open=get().state.rooms?.find(r=>r.profile===select.value && r.role==="host");
      select.hidden=!profiles.length;
      const tip=!profiles.length?t("teamNeed"):open?t("lobby")+" · "+open.lobby:t("teamNext");
      const label=t(open?"teamActive":gameFor(select.value)?"teamAwait":"teamReady");
      if (hint.textContent!==tip) hint.textContent=tip;
      if (ok.textContent!==label) ok.textContent=label;
      ok.hidden=!profiles.length;
      ok.disabled=!!get().pending || !!pendingSelections || busy() || !recipients(ids).length;
    };
    const head=row(heading,dismiss);
    head.classList.add("coop-team-title");
    select.onchange=draw;
    chooser=draw;
    dialog.replaceChildren(head,recipientsLine,select,hint,ok);
    dialog.addEventListener("close",()=>{chooser=null;},{once:true});
    draw();
    dialog.showModal();
  }
  function inviteControl(peers,previous,id,group=false) {
    const ids=idsOnly(peers);
    if (!ids.length) return null;
    const {state,hosting,full}=get();
    const available=recipients(ids);
    const sent=ids.some(p=>invitedUntil.has(p)) && !available.length;
    const label=group?t("teamAll"):sent?t("invited"):t("invite");
    const account=owner, room=hosting && state.lobby;
    const control=button(id,label,()=>{
      const now=get();
      if (!control.isConnected || owner!==account || now.pending || batch ||
          (now.hosting && now.state.lobby)!==room) return;
      const selected=recipients(ids);
      if (room && !now.full && selected.length) dispatch(selected);
      else if (!room && selected.length) pick(selected,previous);
    },sent?"check":group?"users":"share","btn",!!batch || !available.length || (hosting && full) || state.role==="guest");
    control.classList.add("coop-team-invite");
    return control;
  }
  function presence(contact) {
    if (!contact) return null;
    const status=inRoom(contact.id)?"here":contact.status;
    const key={here:"teamHere",online:"teamOnline",playing:"teamPlaying",offline:"teamOffline"}[status];
    return el("span",t(key||"teamOffline"),"coop-presence "+(key?status:"offline"));
  }
  function pinButton(id,suffix) {
    if (!owner || !people.has(id)) return null;
    const pinned=pins.has(id), account=owner;
    const control=button("Pin"+suffix,"",async()=>{
      if (!control.isConnected || account!==owner || saving || !people.has(id)) return;
      const seq=++pinVersion;
      saving=true;
      refresh();
      try {
        const list=await call("pinFriend",{owner:account,peer:id,pinned:!pinned});
        if (seq===pinVersion && owner===account) pins=new Set(list);
      } catch {
        if (seq===pinVersion) { feedback("teamPinFail"); refresh(); }
      } finally {
        if (seq===pinVersion) { saving=false; refresh(); }
      }
    },"star","tool coop-pin",saving);
    control.setAttribute("aria-label",t(pinned?"teamUnpin":"teamPin")+" · "+people.get(id).name);
    control.setAttribute("aria-pressed",String(pinned));
    return control;
  }
  // Recent play is stored independently from the clearable server list.
  // Polling does not renew an expiry, and an older account's delayed reply
  // must not overwrite the new owner's contact list.
  let recentPlayers=[], recentKey="", recentVersion=0, expiryTimer, expiresAt=Infinity;
  function expireRecent() {
    clearTimeout(expiryTimer);
    const now=Date.now();
    recentPlayers=recentPlayers.filter(peer=>peer.expires>now);
    expiresAt=recentPlayers.reduce((at,peer)=>Math.min(at,peer.expires),Infinity);
    if (Number.isFinite(expiresAt)) {
      expiryTimer=setTimeout(expireRecent,Math.min(86400000,expiresAt-now));
    }
    paintRecent();
  }
  function syncRecent() {
    if (!owner) return;
    // Timers may have been suspended while minimized to the tray.
    if (Date.now()>=expiresAt) expireRecent();
    const key=contactVersion+"/"+(get().state.visitRevision||0);
    if (recentKey===key) return;
    recentKey=key;
    const token=++recentVersion;
    call("recentPlayers",{owner}).then(players=>{
      if (token!==recentVersion || !Array.isArray(players)) return;
      recentPlayers=players;
      expireRecent();
    }).catch(()=>{
      // Retry a temporarily busy local database on the next snapshot.
      if (token===recentVersion) recentKey="";
    });
  }
  function recentRows() {
    const all=new Map(), now=Date.now();
    for (const peer of recentPlayers) {
      if (peer.expires>now && !all.has(peer.id) && !removed(peer.id) && people.has(peer.id))
        all.set(peer.id,peer.profileId);
    }
    for (const id of pins) if (people.has(id) && !removed(id) && !all.has(id)) all.set(id,null);
    return [...all].sort(([a],[b])=>Number(pins.has(b))-Number(pins.has(a)));
  }
  function companion(id,previous,suffix) {
    const contact=people.get(id);
    const entry=row(person(contact.name,presence(contact)),pinButton(id,suffix));
    if (!inRoom(id)) {
      const invite=inviteControl([id],previous,"RecentInvite"+suffix);
      if (invite) entry.append(invite);
    }
    return entry;
  }
  const recent=new Map();
  function peerKey(id) {
    return [people.get(id),inRoom(id),invitedUntil.has(id),removed(id)];
  }
  function inviteState(ids) {
    const {state,pending,hosting,full}=get();
    return [owner,pending,hosting,full,state.role,state.lobby,!!batch,ids.map(peerKey)];
  }
  function paintRecent() {
    // The host already has a live list with pin and invite controls. Never
    // repeat those rows, or connected guests, in the recent players panel.
    const {state,hosting}=get();
    const shown=new Set(hosting || state.canInvite?state.friends.filter(f=>f.online).map(f=>f.id):[]);
    const list=recentRows().filter(([id])=>!shown.has(id) && !inRoom(id));
    if (surface.hidden===!!list.length) surface.hidden=!list.length;
    if (!list.length) {
      reconcile(surface,[]);
      recent.clear();
      return;
    }
    const next=[retain(recent,"head",[list.length>4,expanded,get().pending],()=>{
      const header=row(el("h2",t("recentTeam")));
      if (list.length>4) {
        const more=button("RecentMore",t(expanded?"visitCollapse":"more"),()=>{
          expanded=!expanded;
          paintRecent();
          $("#coopRecentMore")?.focus();
        },"down","linkbtn");
        more.setAttribute("aria-expanded",String(expanded));
        header.append(more);
      }
      return header;
    })];
    const live=new Set(["head"]);
    for (const [id,previous] of list.slice(0,expanded?list.length:4)) {
      live.add(id);
      next.push(retain(recent,id,[previous,pins.has(id),saving,inviteState([id])],
        ()=>companion(id,previous,"Recent"+id)));
    }
    prune(recent,live);
    reconcile(surface,next);
  }
  function decorate(header,details,item) {
    const ids=idsOnly((item.peers||[]).map(p=>p.id));
    if (!ids.length) return;
    const action=inviteControl(ids,item.profileId,"HistoryInvite"+item.id,true);
    action.classList.add("coop-history-action");
    header.append(action);
    // Keep names in the expanded entry read-only. Personal actions belong to
    // the live contacts list. Build long rosters only when they are requested.
    const fill=()=>{
      if (!details.open || details.querySelector(".coop-history-team")) return;
      const roster=el("section","","coop-history-team");
      roster.append(el("h3",t("teamList")));
      const list=el("ul");
      for (const id of ids) if (people.has(id)) {
        const name=el("li","","coop-person");
        name.append(el("bdi",people.get(id).name));
        list.append(name);
      }
      roster.append(list);
      details.append(roster);
    };
    details.addEventListener("toggle",fill);
    if (details.open) fill();
  }
  let noteKey;
  function paintNote() {
    const key=JSON.stringify([t("teamWait"),batch?.name,batch?.ids.length,notice,get().pending]);
    if (key===noteKey) return;
    noteKey=key;
    note.replaceChildren();
    note.hidden=!notice && !batch;
    if (batch) {
      const summary=el("div","","coop-head");
      const group=el("p");
      group.append(el("bdi",batch.name)," · "+t("teamWaiting")+" · "+batch.ids.length);
      summary.append(el("h3",t("teamWait")),group);
      note.append(row(summary,button("TeamCancel",t("teamCancel"),()=>{cancel();refresh();},"close")));
    } else if (notice) {
      const n=notice;
      note.append(el("p",t(n.key)+(n.sent?" · "+n.sent:"")+(n.skipped?" · "+t("teamSkipped")+" · "+n.skipped:"")));
    }
  }
  function loadPins() {
    const seq=++pinVersion;
    if (!owner) return;
    call("pinnedFriends").then(ids=>{
      if (seq!==pinVersion || !Array.isArray(ids)) return;
      pins=new Set(ids);
      refresh();
    }).catch(()=>{if (seq===pinVersion) { feedback("teamPinFail"); refresh(); }});
  }
  function apply(next) {
    const account=next.connected && next.selfId || "";
    if (owner!==account) {
      if (chooser && dialog.open) dialog.close();
      recent.clear();
      ++recentVersion;
      clearTimeout(expiryTimer);
      expiresAt=Infinity;
      recentPlayers=[];
      recentKey="";
      if (batch && !batch.selecting) cancel("teamGone");
      else feedback(null);
      owner=account;
      pins.clear();
      saving=expanded=false;
      ++pinVersion;
      rosterKey="";
      lastKey=null;
    }
    if (!owner) {
      people.clear();
      return;
    }
    // Reuse the native one-second snapshot without sorting and JSON-encoding
    // thousands of friends on every status update.
    const contacts=next.contacts||[];
    let changed=rosterKey!==owner || people.size!==contacts.length;
    let statusChanged=changed;
    for (const contact of contacts) {
      if (typeof contact.id!=="string" || contact.id===owner) continue;
      const old=people.get(contact.id);
      if (!old) changed=true;
      if (!old || old.name!==contact.name || old.status!==contact.status ||
          old.member!==contact.member) statusChanged=true;
    }
    if (statusChanged) {
      people.clear();
      for (const contact of contacts)
        if (typeof contact.id==="string" && contact.id!==owner) people.set(contact.id,contact);
      ++presenceVersion;
    }
    if (changed) {
      rosterKey=owner;
      contactVersion++;
      if (!saving) loadPins();
    }
  }
  function sync() {
    advance();
    if (dialog.open && chooser) chooser();
  }
  function paint() {
    syncRecent();
    const {state,pending,hosting,full}=get();
    const key=JSON.stringify([owner,pending,t("teamPin"),presenceVersion,state.removed,hosting,state.lobby,
      state.guests?.map(g=>g.id),full,[...pins],saving,[...invitedUntil.keys()],batch?.profile,notice]);
    if (key===lastKey) return;
    lastKey=key;
    renderVisits();
  }
  function render() {
    paintRecent();
    paintNote();
  }
  return {apply,sync,paint,render,decorate,result,pinButton,presence,
    contact:id=>people.get(id),pinned:id=>pins.has(id),
    account:()=>owner, revision:()=>contactVersion,presenceVersion:()=>presenceVersion,
    route:id=>{if (batch && batch.profile!==id) cancel("teamGone");},
    cancel:()=>{ if (batch) cancel(); },
    surface,note,
    pinKey:id=>[pins.has(id),saving],
    visitState:item=>inviteState((item.peers||[]).map(p=>p.id))};
}
