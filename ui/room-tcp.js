(function (root) {
  "use strict";
  const FORMAT = "BlockHarborTcpRooms/1", RECIPE = "minecraft-1.21.1-vanilla-tcp-v1";
  const POLICY = "minecraft-authentication-unchanged-v1", TTL = 5500;
  const esc = value => String(value).replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
  const t = source => root.BlockHarborI18n?.source(source) ?? source;
  const id = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
  const text = (value, limit) => typeof value === "string" && value.length > 0 && Array.from(value).length <= limit && !/[\x00-\x1f\x7f]/.test(value);
  const label = value => text(value, 80) && value.trim() === value;
  const peerName = value => text(value, 128);
  const fields = (value, keys) => !!value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
  const rows = (value, bound, key, valid) => Array.isArray(value) && value.length <= bound &&
    new Set(value.map(row => row?.[key])).size === value.length && value.every(valid);
  function decode(value) {
    if (!fields(value, ["format", "supported", "recipe", "identityPolicy", "liveGameAcceptance", "runs", "hosts", "rooms", "connections"]) ||
        value.format !== FORMAT || typeof value.supported !== "boolean" || value.recipe !== RECIPE ||
        value.identityPolicy !== POLICY || value.liveGameAcceptance !== "NOT_RUN") return null;
    if (!rows(value.runs, 128, "runId", row => fields(row, ["runId", "profileId", "slot", "label", "state", "worldSessionId", "canHost", "canJoin"]) &&
        id(row.runId) && id(row.profileId) && Number.isInteger(row.slot) && row.slot >= 0 && row.slot < 128 && label(row.label) &&
        ["waiting", "menu", "open", "remote", "unavailable", "closed"].includes(row.state) && (row.worldSessionId === null || id(row.worldSessionId)) &&
        typeof row.canHost === "boolean" && typeof row.canJoin === "boolean" && (!row.canHost || row.state === "open" && id(row.worldSessionId)) &&
        row.canJoin === (row.state === "menu"))) return null;
    if (!rows(value.hosts, 8, "id", row => fields(row, ["id", "runId", "worldSessionId", "label", "peers"]) && id(row.id) && id(row.runId) &&
        id(row.worldSessionId) && label(row.label) && rows(row.peers, 8, "id", peer => fields(peer, ["id", "name"]) && id(peer.id) && peerName(peer.name)))) return null;
    if (!rows(value.rooms, 64, "id", row => fields(row, ["id", "peerId", "peerName", "label"]) &&
        id(row.id) && id(row.peerId) && peerName(row.peerName) && label(row.label))) return null;
    if (!rows(value.connections, 32, "id", row => fields(row, ["id", "roomId", "runId", "label", "address", "phase"]) &&
        id(row.id) && id(row.roomId) && id(row.runId) && label(row.label) && ["waiting-game", "tcp-connected", "closed"].includes(row.phase) &&
        (row.address === null || typeof row.address === "string" && /^127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(row.address) && Number(row.address.split(":")[1]) <= 65535) &&
        (row.phase !== "closed" || row.address === null))) return null;
    return JSON.parse(JSON.stringify(value));
  }
  let options = {}, accepted = null, acceptedAt = 0, present = false, sequence = 0, applied = 0, mutation = 0, busy = false, expiry = 0;
  function begin() { return {sequence: ++sequence, mutation, started: performance.now()}; }
  function current() { return accepted && performance.now() - acceptedAt <= TTL ? accepted : null; }
  function accept(payload, request) {
    if (!request || request.mutation !== mutation || request.sequence < applied) return false;
    if (!Object.hasOwn(payload || {}, "roomTcp")) return false;
    present = true; applied = request.sequence;
    accepted = Number.isFinite(request.started) && performance.now() - request.started <= TTL ? decode(payload.roomTcp) : null;
    acceptedAt = request.started;
    clearTimeout(expiry); expiry = setTimeout(update, TTL + 10); update(); return !!accepted;
  }
  function invalidate(request) {
    if (request && (request.mutation !== mutation || request.sequence < applied)) return;
    if (request) applied = request.sequence;
    mutation++;
    accepted = null; clearTimeout(expiry); update();
  }
  function peers() {
    const value = options.getExchange?.();
    return Array.isArray(value?.peers) ? value.peers.filter(row => id(row.id) && peerName(row.name) && row.available === true).slice(0, 8) : [];
  }
  function button(action, text, attrs = "", disabled = false) {
    return '<button type="button" class="btn" data-tcp-action="' + action + '" ' + attrs + (disabled || busy ? " disabled" : "") + '>' + esc(t(text)) + '</button>';
  }
  function runLabel(row) { return row.label + " · " + t("Окно") + " " + (row.slot + 1); }
  function render(contextual = false) {
    if (!present) return "";
    const value = current();
    if (contextual && !value?.supported) return "";
    let body = '<p class="note">' + esc(t("Minecraft 1.21.1 · Vanilla. У обоих игроков должна быть эта версия игры.")) + '</p>';
    if (!value) return '<section class="panel room-tcp"><h3>' + esc(t("Vanilla через Steam")) + '</h3><p role="status">' + esc(t("Обнови состояние комнат перед подключением.")) + '</p>' + button("refresh", "Обновить комнаты") + '</section>';
    if (!value.supported) return '<details class="panel room-tcp"><summary>' + esc(t("Vanilla через Steam")) + '</summary><p class="note">' + esc(t("Этот способ подключения доступен в Windows x64.")) + '</p></details>';
    const friends = peers(), guests = value.runs.filter(row => row.canJoin);
    body += '<p class="note">' + esc(t("Хозяин открывает мир для сети и разрешает вход выбранному другу. Гость подключается по локальному адресу ниже. Правила входа Minecraft сохраняются.")) + '</p>';
    body += button("refresh", "Обновить комнаты");
    if (!value.runs.length) body += '<p class="note">' + esc(t("Запусти Vanilla 1.21.1 встроенным способом из этой версии лаунчера.")) + '</p>';
    if (contextual) body = "";
    for (const run of value.runs) {
      if (contextual && !(run.canHost && friends.length)) continue;
      body += '<article class="tcp-card"><strong>' + esc(runLabel(run)) + '</strong>';
      if (run.canHost) {
        body += '<label>' + esc(t("Кому разрешить вход")) + '<select class="field" data-tcp-peer="' + run.runId + '"><option value="">' + esc(t("Выбери друга")) + '</option>' +
          friends.map(peer => '<option value="' + peer.id + '">' + esc(peer.name) + '</option>').join("") + '</select></label>' +
          button("grant", "Разрешить вход", 'data-tcp-run="' + run.runId + '"', !friends.length);
      } else {
        body += '<p class="note">' + esc(t(run.state === "menu" ? "Готово к подключению. Для своего мира: зайди в него и выбери «Открыть для сети»." :
          run.state === "open" ? "В меню Minecraft выбери «Открыть для сети»." : "Ожидаем подтверждение игрового окна.")) + '</p>';
      }
      body += '</article>';
    }
    for (const host of value.hosts) {
      body += '<article class="tcp-card"><strong>' + esc(host.label) + '</strong><span>' + esc(t("Доступ к твоему миру")) + '</span>';
      for (const peer of host.peers) body += '<div class="tcp-actions"><span>' + esc(peer.name) + '</span>' + button("revoke", "Отозвать доступ", 'data-tcp-host="' + host.id + '" data-tcp-peer-id="' + peer.id + '"') + '</div>';
      body += button("close", "Закрыть доступ всем", 'data-tcp-host="' + host.id + '"') + '</article>';
    }
    if (!contextual && !value.rooms.length) body += '<p class="note">' + esc(t("Доступные миры появятся здесь после разрешения хозяина.")) + '</p>';
    for (const room of value.rooms) {
      body += '<article class="tcp-card"><strong>' + esc(room.label) + '</strong><span>' + esc(room.peerName) + '</span>';
      if (contextual && guests.length === 1) body += '<input type="hidden" data-tcp-guest="' + room.id + '" value="' + guests[0].runId + '">';
      else if (guests.length) body += '<label>' + esc(t("Игровое окно для входа")) + '<select class="field" data-tcp-guest="' + room.id + '">' + guests.map(run => '<option value="' + run.runId + '">' + esc(runLabel(run)) + '</option>').join("") + '</select></label>';
      else body += '<p class="note">' + esc(t("Открой Vanilla 1.21.1 и останься в главном меню.")) + '</p>';
      body += button("connect", "Подготовить подключение", 'data-tcp-target="' + room.id + '"', !guests.length || value.connections.some(row => row.roomId === room.id && row.phase !== "closed")) + '</article>';
    }
    for (const connection of value.connections) {
      if (contextual && connection.phase === "closed") continue;
      body += '<article class="tcp-card"><strong>' + esc(connection.label) + '</strong><p role="status">' + esc(t(connection.phase === "closed" ? "Подключение закрыто." :
        connection.phase === "tcp-connected" ? "TCP-соединение установлено. Результат входа смотри в Minecraft." : "Адрес готов. В Minecraft: «Сетевая игра → Прямое подключение».")) + '</p>';
      if (connection.address) body += '<div class="tcp-actions"><code>' + esc(connection.address) + '</code>' + button("copy", "Скопировать адрес", 'data-tcp-connection="' + connection.id + '"') + '</div>';
      if (connection.phase !== "closed") body += button("disconnect", "Отключиться", 'data-tcp-connection="' + connection.id + '"');
      body += '</article>';
    }
    if (contextual) return body ? '<section class="panel tcp-body">' + body + '</section>' : "";
    body += '<p class="note">' + esc(t("Этот канал передаёт игровые TCP-данные. Приватные скины комнаты, автоматический вход и отдельный голосовой канал здесь пока недоступны.")) + '</p>';
    return '<details class="panel room-tcp"><summary>' + esc(t("Vanilla через Steam")) + '</summary><div class="tcp-body">' + body + '</div></details>';
  }
  function update() {
    const target = root.document?.querySelector("[data-room-tcp-root]");
    if (!target) return;
    const html = render(target.dataset.contextual === "true");
    if (target.dataset.signature === html) return;
    const open = target.querySelector("details")?.open;
    const selected = Array.from(target.querySelectorAll("select"), control => [control.getAttribute("data-tcp-peer") || control.getAttribute("data-tcp-guest"), control.value]);
    target.innerHTML = html; target.dataset.signature = html;
    if (open && target.querySelector("details")) target.querySelector("details").open = true;
    for (const [key, value] of selected) {
      const control = target.querySelector('[data-tcp-peer="' + key + '"], [data-tcp-guest="' + key + '"]');
      if (control?.options && Array.from(control.options).some(option => option.value === value)) control.value = value;
    }
  }
  async function handle(control) {
    const action = control?.dataset?.tcpAction;
    if (!action || busy || !options.act) return;
    const value = current(), area = root.document?.querySelector("[data-room-tcp-root]");
    let name, params = {};
    if (action === "refresh") name = "roomTcpRefresh";
    else {
      if (!value?.supported) return;
      if (action === "grant") {
        const row = value.runs.find(run => run.runId === control.dataset.tcpRun && run.canHost);
        const peerId = row && area.querySelector('[data-tcp-peer="' + row.runId + '"]')?.value;
        if (!row || !peers().some(peer => peer.id === peerId)) return;
        name = "roomTcpGrant"; params = {runId: row.runId, worldSessionId: row.worldSessionId, peerId};
      } else if (action === "revoke" || action === "close") {
        const row = value.hosts.find(host => host.id === control.dataset.tcpHost);
        if (!row) return;
        name = action === "close" ? "roomTcpClose" : "roomTcpRevoke"; params = {hostId: row.id};
        if (action === "revoke") {
          if (!row.peers.some(peer => peer.id === control.dataset.tcpPeerId)) return;
          params.peerId = control.dataset.tcpPeerId;
        }
      } else if (action === "connect") {
        const row = value.rooms.find(room => room.id === control.dataset.tcpTarget);
        const runId = row && area.querySelector('[data-tcp-guest="' + row.id + '"]')?.value;
        if (!row || !value.runs.some(run => run.runId === runId && run.canJoin)) return;
        name = "roomTcpConnect"; params = {targetId: row.id, runId};
      } else if (action === "disconnect" || action === "copy") {
        const row = value.connections.find(item => item.id === control.dataset.tcpConnection && item.phase !== "closed");
        if (!row) return;
        if (action === "copy") {
          if (row.address) { await root.navigator.clipboard.writeText(row.address); options.notice?.(t("Адрес скопирован.")); }
          return;
        }
        name = "roomTcpDisconnect"; params = {connectionId: row.id};
      } else return;
    }
    busy = true; mutation++; update();
    try {
      const reply = await options.act(name, params);
      if (!fields(reply, ["ok", "roomTcp", "roomExchange"]) || reply.ok !== true || !decode(reply.roomTcp)) throw new Error(t("Не удалось подтвердить состояние комнаты."));
      mutation++; options.onExchange?.(reply); accept(reply, begin());
    } catch (error) {
      invalidate(); options.notice?.(error.message, true);
    } finally { busy = false; update(); options.schedule?.(); }
  }
  root.RoomTcpUI = {decode, begin, accept, invalidate, render, update, handle,
                    configure(value) { options = value; }, has() { return present; }};
})(globalThis);
