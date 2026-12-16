/* One-click entry via the existing short-lived, authenticated room services.
   Only the window that requested preparation can offer to install or join. */
(() => {
  "use strict";
  let pending = null, submitting = false, discovering = false;
  const text = s => esc(bhAppText(s));
  const visible = () => view === "friends" && hasRoomFeatures();
  const current = request => visible() && navigationRequest === request.nav && !document.hidden;
  const button = (action, id, label, disabled, extra = "") =>
    '<button type="button" class="btn" data-friend-action="' + action + '" data-friend-id="' + id + '" ' +
    extra + (disabled ? " disabled" : "") + ">" + text(label) + "</button>";
  const card = (name, body, controls) => '<li class="friend-row"><div><strong>' + esc(name) +
    '</strong>' + (body ? '<div class="note">' + esc(body) + '</div>' : '') + '</div>' + controls + '</li>';
  const peer = (value, id) => value?.peers.find(item => item.id === id && item.available);
  const runs = () => capturedRunSnapshots().filter(run => runWorldObservationState(run) === "open");
  const waiting = () => pending?.nav === navigationRequest;
  const changed = () => bhAppText("Приглашение изменилось. Нажми «Подключиться» заново.");
  // Presence is a short-lived hint from a Steam friend. Only the normal offer
  // below can authorize a connection or open the file approval dialog.
  const session = () => typeof state === "undefined" ? {} : state || {};
  function presence(value) {
    const data = session().job?.friendWorlds;
    if (!roomExchangeLive() || !Array.isArray(data?.friends)) return [];
    return data.friends.filter(row => row && roomExchangeId(row.peerId) && peer(value, row.peerId) &&
      (row.token === null || roomExchangeId(row.token)) &&
      typeof row.requested === "boolean" && typeof row.waiting === "boolean");
  }
  const gameOpen = () => !!(session().localGameRunning || session().job?.localGameRunning);
  function render() {
    const value = roomExchangeValue(), joins = roomJoinValue(), activeJoins = new Set();
    const busy = waiting() || submitting || roomJoinBusy() || roomExchangeBusy();
    const rows = [], offered = new Set(), invited = new Set(), online = presence(value);
    const signals = session().job?.friendWorlds?.local;
    const local = Array.isArray(signals) ? signals : [];
    const worlds = runs().filter(run => !signals || local.some(row =>
      row.runId === run.runId && row.reason === "ready"));
    let hint = "";
    for (const join of joins?.joins || []) {
      // A confirmed join is terminal for polling, but stays visible while playing.
      if (roomJoinTerminal.has(join.phase) && !(join.phase === "joined" && gameOpen())) continue;
      activeJoins.add(join.roomId);
      rows.push(card(join.label, roomJoinPhaseText(join), join.canCancel ?
        roomJoinButton("cancel", join.id, join.revision, "Отменить подключение", "close", roomJoinSubmission) : ""));
    }
    for (const room of value?.rooms || []) {
      const owner = peer(value,room.peerId);
      if (room.owned || !owner || room.status !== "available") continue;
      offered.add(owner.id);
      if (activeJoins.has(room.id)) continue;
      if (gameOpen()) hint = "У гостя Minecraft запустится после подключения. Если игра уже открыта, сохрани мир и закрой её.";
      rows.push(card(owner.name, room.label, button("connect", room.id, "Подключиться",
        busy || gameOpen() || !joins?.capability.supported,
        'data-revision="' + room.revision + '" data-friend-peer="' + owner.id + '"')));
    }
    for (const offer of value?.offers || []) {
      if (!offer.owned || offer.status !== "offered") continue;
      invited.add(offer.peerId);
      rows.push(card(roomJoinPeerName(offer.peerId), offer.label,
        button("revoke",offer.id,"Отозвать приглашение",submitting,'data-revision="' + offer.revision + '"')));
    }
    if (joins?.capability.supported && roomExchangeLive()) {
      for (const item of online) {
        if (!item.token || offered.has(item.peerId)) continue;
        if (gameOpen()) hint = "У гостя Minecraft запустится после подключения. Если игра уже открыта, сохрани мир и закрой её.";
        rows.push(card(peer(value,item.peerId).name, bhAppText("Мир открыт для друзей Steam") + " · NeoForge 1.21.1",
          button("ask",item.peerId,item.waiting ? "Запрос отправлен" : "Запросить вход",
            busy || item.waiting, 'data-friend-token="' + item.token + '"')));
      }
      for (const friend of value?.peers || []) {
        if (!friend.available || invited.has(friend.id)) continue;
        const wants = online.some(item => item.peerId === friend.id && item.requested);
        for (const run of worlds) {
          const description = [wants && bhAppText("Просит приглашение в твой мир"),
            worlds.length > 1 && runSnapshotLabel(run)].filter(Boolean).join(" · ");
          rows.push(card(friend.name, description,
            button("invite",friend.id,"Пригласить и поделиться файлами сборки",busy,
            'data-friend-run="' + run.runId + '" data-friend-snapshot="' + run.snapshotId + '"')));
        }
        if (!worlds.length && !offered.has(friend.id) && !online.some(item => item.peerId === friend.id && item.token))
          rows.push(card(friend.name, bhAppText("Друг в сети. Ожидаем открытия мира или приглашения."), ""));
      }
    }
    if (activeJoins.size) hint = "";
    else if (discovering && !rows.length) hint = "Поиск друзей в Steam…";
    else if (!value?.capability?.available && value?.capability)
      hint = "Не удалось подключиться к Steam. Проверь вход в аккаунт и обнови список.";
    else if (local.some(r => r.reason === "open-lan-required") && !worlds.length && !hint)
      hint = "Открой мир для сети и выбери «Друзья Steam». Затем вернись в это окно.";
    else if (!worlds.length && !hint && local.some(r => r.reason !== "waiting" && r.reason !== "ready"))
      hint = "Войди в Steam перед запуском Minecraft и перезапусти игру через BlockHarbor.";
    else if (!worlds.length && !hint && gameOpen() && !local.length)
      hint = "Для входа через лаунчер нужна сборка NeoForge 1.21.1 с загрузчиком 21.1.267. Для других версий используй адрес мира.";
    else if (!hint && !rows.length) hint = "Войдите в Steam и откройте «Друзья» в BlockHarbor на обоих ПК.";
    else if (!hint && !worlds.length && !offered.size && !online.length && !activeJoins.size && !invited.size)
      hint = "Вход через лаунчер доступен для NeoForge 1.21.1. Открой мир в режиме «Друзья Steam».";
    const failed = (joins?.joins || []).filter(j => j.phase === "failed").at(-1);
    if (failed && !activeJoins.size && typeof roomJoinReasonText === "function")
      hint = roomJoinReasonText(failed.reason) || hint;
    const actions = '<div class="friend-actions">' + button("refresh","","Обновить список",busy || discovering) +
      button("address","","По адресу",submitting) + '</div>';
    return actions + (hint ? '<p class="note friend-guide" role="status">' + text(hint) + '</p>' : "") +
      (rows.length ? '<ul class="panel friend-list">' + rows.join("") + '</ul>' : "");
  }
  function update() {
    if (!visible()) return;
    const host = $("[data-friend-root]");
    if (!host) return;
    const html = render();
    if (html !== host.dataset.rendered) {
      host.innerHTML = html;
      host.dataset.rendered = html;
    }
  }
  async function discover() {
    if (discovering || !visible() || !roomExchangeCanRefresh(roomExchangeValue()?.capability)) return;
    discovering = true; update();
    try {
      // Only a deliberate trip to Friends starts discovery. No file or
      // appearance permissions are granted by finding available peers.
      if (state.roomTcp?.supported) await globalThis.RoomTcpUI?.handle({dataset:{tcpAction:"refresh"}});
      else if (!roomExchangeBusy()) await roomExchangeJob("roomExchangeRefresh", {});
      if (visible() && !roomJoinBusy() && roomJoinValue()) await roomJoinRequest("roomJoinRefresh");
    } catch (error) {
      if (visible()) notice(error.message,true);
    } finally { discovering=false; update(); schedulePoll(); }
  }
  function validate(r) {
    if (!current(r) || !roomExchangeLive()) return false;
    const v=roomExchangeValue();
    return !!peer(v,r.peerId) && v.rooms.some(item => item.id === r.roomId && item.peerId === r.peerId &&
      item.revision === r.revision && !item.owned && item.status === "available");
  }
  async function prepare(r,approvalId) {
    if (!validate(r)) throw Error(changed());
    if (waiting() || roomJoinBusy() || roomExchangeBusy()) return;
    await runJob("roomExchangeConnect",{peerId:r.peerId,roomId:r.roomId,revision:r.revision,...(approvalId ? {approvalId} : {})},
      {accepted:reply=>{pending={...r,id:reply.job}; update();}});
  }
  function addressDialog() {
    const pid = session().active;
    const selected = session().profiles?.find(row => row.id === pid);
    if (gameOpen() || session().runningProfiles?.includes(pid) || !selected || selected.loader === "vanilla")
      return modal(bhAppText("По адресу"), '<p>' +
        text("В Minecraft открой «Сетевая игра» → «Прямое подключение» и вставь адрес из чата хозяина.") + '</p>');
    modal(bhAppText("По адресу"), '<form class="stack" data-friend-server><strong>' + esc(selected.name) +
      '</strong><label>' + text("Адрес мира из чата Minecraft") +
      '<input class="field" name="address" maxlength="96" placeholder="s-…-….steam" autocomplete="off" required></label>' +
      '<button class="btn main" type="submit">' + text("Добавить в список серверов") + '</button></form>');
    const form = $("[data-friend-server]");
    form.addEventListener("submit",async event => {
      event.preventDefault();
      const save = form.querySelector("button");
      if (save.disabled || !form.isConnected || !visible() || session().active !== pid) return;
      save.disabled = true;
      try {
        await act("shareAddServer", {id:pid, label:bhAppText("Мир друга"), address:form.elements.address.value.trim()});
        if (form.isConnected) closeDialog();
        notice(bhAppText("После запуска Minecraft открой «Сетевая игра» → «Мир друга»."));
      } catch (error) { notice(error.message,true); }
      finally { save.disabled = false; }
    });
  }
  async function handle(control) {
    if (!visible() || submitting || !control.isConnected) return;
    const {friendAction:action,friendId:id,revision:rev,friendPeer:peerId,friendRun:runId,friendSnapshot:snapshotId}=control.dataset;
    if (action==="refresh") return discover();
    if (action==="address") return addressDialog();
    const v=roomExchangeValue(),revision=Number(rev);
    if (!v || !roomExchangeId(id)) return;
    submitting=true; update();
    try {
      if (action==="ask") {
        const item = presence(v).find(row => row.peerId === id && row.token && row.token === control.dataset.friendToken);
        if (!item || item.waiting) return;
        await act("friendInviteRequest",{peerId:id,token:item.token});
        if (visible()) await tick(true);
      } else if (action==="connect" && !gameOpen()) {
        await prepare({nav:navigationRequest,peerId,roomId:id,revision});
      } else if (action==="invite" && peer(v,id) && roomExchangeLive() &&
                 runs().some(run=>run.runId===runId && run.snapshotId===snapshotId)) {
        await roomExchangeRequest("roomExchangeInvite",{runId,snapshotId,peerId:id});
      } else if (action==="revoke" && v.offers.some(o=>o.id===id && o.owned && o.revision===revision)) {
        try {
          if (roomJoinValue()?.hosts.some(row=>row.offerId===id && row.canRevoke))
            await roomJoinRequest("roomJoinRevoke",{offerId:id,revision});
        } finally { await roomExchangeRequest("roomExchangeRevoke",{offerId:id,revision}); }
      }
    } finally { submitting=false; update(); schedulePoll(); }
  }
  function prompt(r,answer) {
    if (!roomExchangeFields(answer,["approvalId","files","bytes"]) || !roomExchangeId(answer.approvalId) ||
        !Array.isArray(answer.files) || answer.files.length<1 || answer.files.length>4000 ||
        !answer.files.every(item=>typeof item==="string" && item.length && item.length<=1024) ||
        !roomExchangeCount(answer.bytes,8*1024**3)) throw Error(changed());
    modal(bhAppText("Для подключения нужны дополнительные файлы."),
      '<p><strong>'+esc(roomJoinPeerName(r.peerId))+'</strong> · '+esc(fmt(answer.bytes))+'</p>' +
      '<ul class="friend-files">'+answer.files.map(path=>'<li><bdi>'+esc(path)+'</bdi></li>').join("")+'</ul>' +
      '<p class="note">'+text("Устанавливай моды только от тех, кому доверяешь. Лаунчер подготовит отдельную сборку и подключится к миру.")+
      '</p><div class="dialog-actions"><button type="button" class="btn main" data-friend-install>'+ic("download")+
      text("Установить моды")+'</button></div>',{contentSized:true});
    const install=$("[data-friend-install]");
    install.addEventListener("click", async () => {
      if (!install.isConnected || submitting || !$("#dialog").open || install.disabled) return;
      install.disabled=true; submitting=true;
      try {
        closeDialog();
        await prepare(r,answer.approvalId);
      } catch(error) { notice(error.message,true); }
      finally { submitting=false; update(); }
    });
  }
  async function finish(job) {
    if (!pending || pending.id!==job.id || job.busy) return;
    const r=pending;
    pending=null; update();
    if (!job.ok || job.cancelled || !current(r) || $("#dialog").open) return;
    try {
      if (!validate(r) || job.kind!=="friend-connect") throw Error(changed());
      const a=job.friendConnect;
      if (a?.approvalId) return prompt(r,a);
      if (!roomExchangeFields(a,["roomId","targetId","revision","operationId","profileId"]) ||
          !roomExchangeId(a.targetId) || !roomExchangeId(a.profileId) || !roomExchangeId(a.operationId) ||
          a.roomId!==r.roomId || a.revision!==r.revision) throw Error(changed());
      const generation=acceptedJobGeneration;
      if (roomJoinBusy()) return;
      roomJoinSubmission=true; playSubmission=true; updatePlayButtons(); update();
      try {
        await window.LanguageUI?.flushPending();
        await window.SettingsUI?.flushSettings();
        await window.ProfileUI?.flushProfile();
        if (generation!==acceptedJobGeneration || !validate(r) || roomJoinOtherWork() || $("#dialog").open) return;
        roomJoinMutationVersion++;
        await runJob("roomJoinStart",{targetId:a.targetId,revision:a.revision,operationId:a.operationId,profileId:a.profileId},
          {roomJoinRequest:beginRoomJoinStateRequest(),roomJoinBinding:r});
      } finally { roomJoinSubmission=false; playSubmission=false; updatePlayButtons(); update(); }
    } catch(error) { notice(error.message,true); }
  }
  globalThis.FriendConnectUI={render,update,handle,finish,discover};
})();
