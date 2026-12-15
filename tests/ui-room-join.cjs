// Production M4 UI with a controlled local API, never a Steam/GameMain claim.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const i18n = require("../ui/i18n.js");
const source = fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8");
const [PEER, ROOM, OFFER, TARGET, OPERATION, PROFILE, JOIN, RUN, PEER2, ROOM2, OFFER2, TARGET2, OPERATION2, PROFILE2, JOIN2] =
  Array.from({length: 15}, (_, index) => (index + 1).toString(16).padStart(32, "0"));
const HASH = "a".repeat(64), JOB = "0123456789";
const clone = value => JSON.parse(JSON.stringify(value));
const flush = () => new Promise(resolve => setImmediate(resolve));
const host = (changes = {}) => ({offerId: OFFER, revision: 1, peerId: PEER, label: "Same world", phase: "available",
  reason: "ready", canGrant: true, canRevoke: false, ...changes});
const room = (changes = {}) => ({targetId: TARGET, roomId: ROOM, offerId: OFFER, revision: 1, peerId: PEER,
  label: "Same world", snapshotId: HASH, phase: "ready", reason: "ready", canJoin: true,
  preparations: [{operationId: OPERATION, profileId: PROFILE, label: "Prepared instance"},
    {operationId: OPERATION2, profileId: PROFILE2, label: "Another prepared instance"}], ...changes});
const join = (changes = {}) => ({id: JOIN, targetId: TARGET, roomId: ROOM, revision: 1, operationId: OPERATION,
  profileId: PROFILE, label: "Same world", runId: null, slot: null, phase: "requested", reason: "waiting",
  canCancel: true, transportConnected: false, gameJoined: false, ...changes});
const dto = () => ({format: "BlockHarborRoomJoin/1", capability: {supported: true, recipe: "minecraft-1.21.1-neoforge-21.1.267",
  adapter: "e4steam-0.3.8", liveGameAcceptance: "NOT_RUN", reason: "ready"}, hosts: [host()], rooms: [room()], joins: []});
const exchange = () => ({format: "BlockHarborRoomExchange/1", capability: {available: true,
  provider: "authenticated-fixture", reason: null, liveSteam: "NOT_RUN"}, peers: [
    {id: PEER, name: "First peer", available: true}, {id: PEER2, name: "Second peer", available: true}], rooms: [], offers: [],
  receives: [{id: TARGET, peerId: PEER, roomId: ROOM, offerId: OFFER, revision: 1, label: "Same world", phase: "ready",
    fileCount: 1, byteCount: 3, receivedFiles: 1, receivedBytes: 3, allowExecutable: true, allowCatalog: false,
    roomAvailable: true, canPrepare: true}]});
function node() {
  let html = "", text = "";
  return {hidden: false, disabled: false, dataset: {}, setAttribute() {}, removeAttribute() {}, addEventListener() {},
    replaceChildren() {html = text = "";}, get innerHTML() {return html;}, set innerHTML(value) {html = String(value); text = "";},
    get textContent() {return text;}, set textContent(value) {text = String(value); html = "";}};
}
function harness(value = dto()) {
  const requests = [], notices = [], modals = [], nodes = new Map(), listeners = new Map(), timers = new Map();
  let form = null, clock = 100, nextTimer = 0;
  const dummy = {...node(), focus() {}, classList: {toggle() {}}, querySelector() {return this;}};
  const dialog = {open: false, close() {this.open = false;}, addEventListener() {}, removeEventListener() {}};
  const listen = (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]);
  const context = {
    BlockHarborI18n: i18n, performance: {now: () => clock}, CSS: {escape: value => value},
    document: {hidden: false, body: {}, querySelector: selector => nodes.get(selector) || dummy,
      querySelectorAll: () => [], addEventListener: listen},
    window: {addEventListener: listen, scrollTo() {}, DownloadProgressUI: {remember() {}, relocate() {}, isActive() {return false;}}},
    location: {hash: "#fixture", pathname: "/"}, sessionStorage: {getItem: () => "fixture", setItem() {}}, history: {replaceState() {}},
    setTimeout(fn, delay) {timers.set(++nextTimer, {fn, delay}); return nextTimer;}, clearTimeout(id) {timers.delete(id);},
    URLSearchParams, AbortController, fetch: () => new Promise(() => {}),
    request(url, options = {}) {return new Promise((resolve, reject) => requests.push({url,
      data: options.body ? JSON.parse(options.body) : null, resolve, reject}));},
    showModal(title, html) {
      if (form) form.isConnected = false;
      const fields = {}, submit = node(), status = node();
      for (const match of html.matchAll(/<select[^>]*name="([^"]+)"[^>]*>([\s\S]*?)<\/select>/g))
        fields[match[1]] = {value: match[2].match(/value="([^"]*)"/)[1]};
      form = {isConnected: true, fields, elements: {namedItem: name => fields[name] || null}, submit, status, listeners: {},
        addEventListener(type, fn) {this.listeners[type] = fn;},
        querySelector(selector) {return ({'[type="submit"]': submit, '[data-room-join-status]': status})[selector];}};
      nodes.set("#roomJoinForm", form); dialog.open = true; modals.push({title, html, form});
    }, notify: (...args) => notices.push(args),
  };
  nodes.set("#dialog", dialog);
  vm.createContext(context);
  vm.runInContext(source, context);
  const execute = text => vm.runInContext(text, context);
  context.fixture = {buildProfile: "development", active: PROFILE, language: "ru",
    profiles: [{id: PROFILE, name: "Prepared instance"}, {id: PROFILE2, name: "Another prepared instance"}],
    steam: {}, job: {busy: false}, gameRunning: false, runningProfiles: [], preparingProfiles: [], roomJoin: value,
    roomExchange: exchange(), runSnapshots: {phase: "M1a", compatibility: "unconfirmed", shareable: false, runs: []}};
  context.productionCompletion = {notice: execute("notice"), tick: execute("tick")};
  execute('state = fixture; view = "friends"; api = request; modal = showModal; notice = notify; tick = async () => {}; refresh = async () => {}; acceptRoomExchangeState(state, performance.now()); acceptRoomJoinState(state, beginRoomJoinStateRequest());');
  return {execute, context, state: context.fixture, requests, notices, modals, dialog, timers,
    get form() {return form;}, set clock(value) {clock = value;}, get clock() {return clock;},
    decode(value) {context.input = value; return execute("decodeRoomJoinState(input)");},
    accept(value, request) {context.input = {roomJoin: value}; context.requestInfo = request;
      return execute("acceptRoomJoinState(input, requestInfo || beginRoomJoinStateRequest())");},
    open(id = TARGET, revision = 1) {context.selectedTarget = id; context.selectedRevision = revision;
      execute("showRoomJoinStart(selectedTarget, selectedRevision)");},
    submit() {return form.listeners.submit({preventDefault() {}});},
    replace() {form.isConnected = false; nodes.delete("#roomJoinForm"); dialog.open = true;},
    emit(type) {return Promise.all((listeners.get(type) || []).map(fn => fn({})));},
  };
}
function ack(value = dto(), changes = {}) {
  value.joins = [join(changes)];
  return {roomJoin: value, itemId: JOIN, job: JOB};
}

test("join DTO copies its bounded public rows and requires the pinned M4 recipe", () => {
  const h = harness(), value = dto(), decoded = h.decode(value);
  decoded.rooms[0].preparations[0].label = "Changed";
  decoded.hosts[0].phase = "granted";
  assert.equal(value.rooms[0].preparations[0].label, "Prepared instance");
  assert.equal(value.hosts[0].phase, "available");
  assert.equal(decoded.capability.liveGameAcceptance, "NOT_RUN");
  for (const change of [x => x.capability.recipe = "any", x => x.capability.adapter = "auto",
    x => x.capability.liveGameAcceptance = "PASS", x => x.capability.reason = null]) {
    const invalid = dto(); change(invalid); assert.equal(h.decode(invalid), null);
  }
});

test("malformed IDs, private data, duplicate rows and contradictory authority fail closed", () => {
  const h = harness();
  const changes = [x => x.path = "/private/root", x => x.hosts[0].ticket = "secret",
    x => x.hosts[0].peerId = "76561198000000000", x => x.hosts[0].revision = true,
    x => x.hosts[0].revision = 2 ** 53, x => x.hosts[0].canGrant = 1, x => x.hosts[0].label = " world ",
    x => x.hosts[0].reason = "arbitrary runtime text", x => x.hosts.push(clone(x.hosts[0])),
    x => x.hosts[0].canRevoke = true, x => x.hosts[0].phase = "unavailable",
    x => x.rooms[0].snapshotId = "x".repeat(64), x => x.rooms[0].preparations[0].path = "/private/profile",
    x => x.rooms[0].preparations.push(clone(x.rooms[0].preparations[0])), x => x.rooms[0].preparations = [],
    x => x.rooms[0].phase = "permission-required", x => x.rooms[0].canJoin = "true",
    x => x.rooms.push(clone(x.rooms[0])), x => x.rooms = Array(65).fill(x.rooms[0]),
    x => x.capability.supported = false, x => x.rooms[0].label = "world\nsecret"];
  for (const change of changes) {const value = dto(); change(value); assert.equal(h.decode(value), null, String(change));}
});

test("transport, process and receipt states cannot be promoted to joined", () => {
  const h = harness();
  for (const phase of ["requested", "launching", "awaiting-game", "authorizing", "connecting"]) {
    const value = dto(); value.joins = [join({phase, runId: RUN, slot: 1, transportConnected: phase === "connecting"})];
    assert.ok(h.decode(value)); h.accept(value);
    assert.doesNotMatch(h.execute("roomJoinPanel()"), /Вход в мир подтверждён/);
    value.joins[0].gameJoined = true; assert.equal(h.decode(value), null);
  }
  const complete = dto(); complete.joins = [join({phase: "joined", reason: "joined", runId: RUN, slot: 127,
    transportConnected: true, gameJoined: true, canCancel: false})];
  h.accept(complete); assert.match(h.execute("roomJoinPanel()"), /Вход в мир подтверждён/);
  for (const change of [x => x.runId = null, x => x.slot = 128, x => x.slot = false, x => x.canCancel = true,
    x => x.transportConnected = false, x => x.reason = "waiting", x => x.gameJoined = false,
    x => x.phase = "disconnected", x => x.profileId = "wrong"])
    {const value = clone(complete); change(value.joins[0]); assert.equal(h.decode(value), null, String(change));}
  h.clock += 5000;
  assert.doesNotMatch(h.execute("roomJoinPanel()"), /Вход в мир подтверждён/);
  assert.match(h.execute("roomJoinPanel()"), /Состояние подключения нужно обновить/);
});

test("file consent alone never authorizes M4 and offline preparation is preserved", async () => {
  const value = dto(); value.rooms[0] = room({phase: "permission-required", reason: "permission-required", canJoin: false});
  const h = harness(value);
  assert.match(h.execute("roomJoinPanel()"), /data-room-join="start"[^>]* disabled/);
  h.open(); assert.equal(h.form, null); assert.equal(h.requests.length, 0);
  h.clock += 6000;
  assert.doesNotMatch(h.execute("roomJoinPanel()"), /data-room-join="prepare"[^>]* disabled/);
  h.execute("showRoomExchangeSearch = target => { globalThis.prepared = target; }");
  await h.execute('roomJoinCardAction("prepare", "' + TARGET + '", 1)');
  assert.equal(h.context.prepared.id, TARGET);
  assert.equal(h.requests.length, 0);
});

test("each same-name host grant addresses one offer and never sends files or starts a game", async () => {
  const value = dto(); value.hosts.push(host({offerId: OFFER2, peerId: PEER2, revision: 2}));
  const h = harness(value), request = h.execute('roomJoinCardAction("grant", "' + OFFER2 + '", 2)');
  assert.deepEqual(h.requests[0].data, {action: "roomJoinGrant", offerId: OFFER2, revision: 2});
  value.hosts[1] = host({offerId: OFFER2, peerId: PEER2, revision: 2, phase: "granted", canGrant: false, canRevoke: true});
  h.requests[0].resolve({roomJoin: value, itemId: OFFER2}); await request;
  assert.equal(h.requests.length, 1); assert.equal(h.modals.length, 0);
  assert.equal(h.execute("roomJoinValue().hosts[0].phase"), "available");
  h.clock += 6000;
  const revoke = h.execute('roomJoinCardAction("revoke", "' + OFFER2 + '", 2)');
  assert.deepEqual(h.requests[1].data, {action: "roomJoinRevoke", offerId: OFFER2, revision: 2});
  h.requests[1].resolve({roomJoin: dto(), itemId: OFFER2}); await revoke;
  assert.equal(h.requests.length, 2);
});

test("join submits only the chosen exact target and prepared operation without a Play fallback", async () => {
  const value = dto(); value.rooms.push(room({targetId: TARGET2, roomId: ROOM2, offerId: OFFER2, peerId: PEER2, revision: 2}));
  const h = harness(value), flushed = [];
  h.context.window.LanguageUI = {async flushPending() {flushed.push("language");}};
  h.context.window.SettingsUI = {async flushSettings() {flushed.push("settings");}};
  h.context.window.ProfileUI = {async flushProfile() {flushed.push("profile");}};
  h.open(TARGET2, 2); h.form.fields.preparation.value = OPERATION2;
  const pending = h.submit(); await flush();
  assert.deepEqual(flushed, ["language", "settings", "profile"]);
  assert.deepEqual(h.requests[0].data, {action: "roomJoinStart", targetId: TARGET2, revision: 2, operationId: OPERATION2, profileId: PROFILE2});
  assert.equal(h.execute("playSubmission && roomJoinSubmission"), true);
  await h.submit(); assert.equal(h.requests.length, 1);
  h.requests[0].resolve(ack(value, {targetId: TARGET2, roomId: ROOM2, revision: 2, operationId: OPERATION2, profileId: PROFILE2}));
  await pending;
  assert.equal(h.dialog.open, false); assert.equal(h.execute("pendingPlayJob"), JOB);
  assert.equal(h.state.active, PROFILE); assert.equal(h.state.gameRunning, false);
  assert.equal(h.requests.length, 1); assert.doesNotMatch(h.execute("roomJoinPanel()"), /Вход в мир подтверждён/);
});

test("source, session, selection and navigation changes during settings flush abandon the old launch", async () => {
  const invalidations = [
    h => {const value = dto(); value.rooms[0].roomId = ROOM2; h.accept(value);},
    h => {const value = dto(); value.rooms[0].offerId = OFFER2; h.accept(value);},
    h => {const value = dto(); value.rooms[0].snapshotId = "b".repeat(64); h.accept(value);},
    h => {const value = dto(); value.rooms[0].preparations[0].profileId = PROFILE2; h.accept(value);},
    h => {const value = dto(); value.rooms[0].canJoin = false; h.accept(value);},
    h => {h.form.fields.preparation.value = OPERATION2;}, h => {h.clock += 6000;},
    h => h.execute('navigationRequest++; view = "home";'), h => h.replace(),
    h => h.execute('acceptedJobGeneration++;'), h => {h.state.job.busy = true;},
    h => h.execute('roomExchangeSubmission = true;'), h => h.execute('runGuestPreparationSubmission = true;'),
  ];
  for (const invalidate of invalidations) {
    const h = harness(); let release;
    h.context.window.SettingsUI = {flushSettings: () => new Promise(resolve => {release = resolve;})};
    h.open(); const pending = h.submit(); await flush(); invalidate(h); release(); await pending;
    assert.equal(h.requests.length, 0, String(invalidate));
    assert.equal(h.execute("roomJoinSubmission || playSubmission"), false);
  }
});

test("late join acknowledgement preserves a replacement dialog and ignores a newer accepted job", async () => {
  for (const newerJob of [false, true]) {
    const h = harness(); h.open(); const pending = h.submit(); await flush(); h.replace();
    if (newerJob) h.execute('acceptedJobGeneration++; lastJob = "abcdef0123";');
    h.requests[0].resolve(ack()); await pending;
    assert.equal(h.dialog.open, true);
    assert.equal(h.execute("lastJob"), newerJob ? "abcdef0123" : JOB);
    assert.equal(h.execute("roomJoinValue().joins.length"), newerJob ? 0 : 1);
  }
});

test("malformed or mismatched start ACK cannot own the game job or display joined", async () => {
  for (const change of [x => x.extra = true, x => x.job = "wrong", x => x.itemId = JOIN2,
    x => x.roomJoin.joins[0].targetId = TARGET2, x => x.roomJoin.joins[0].roomId = ROOM2, x => x.roomJoin.joins[0].revision = 2,
    x => x.roomJoin.joins[0].operationId = OPERATION2, x => x.roomJoin.joins[0].profileId = PROFILE2,
    x => x.roomJoin.joins[0].privateTicket = "secret"]) {
    const h = harness(); h.open(); const pending = h.submit(); await flush(); const response = ack(); change(response);
    h.requests[0].resolve(response); await pending;
    assert.equal(h.dialog.open, true); assert.equal(h.execute("pendingPlayJob"), "");
    assert.equal(h.execute("roomJoinValue().joins.length"), 0);
    assert.match(h.form.status.textContent, /Не удалось выполнить действие подключения/);
    assert.equal(h.requests.length, 1);
  }
});

test("cancel owns only its join operation even while a launch job is busy", async () => {
  const value = dto(); value.joins = [join({runId: RUN, slot: 0, phase: "awaiting-game"}),
    join({id: JOIN2, targetId: TARGET2, roomId: ROOM2, phase: "launching"})];
  const h = harness(value); h.state.job = {id: JOB, busy: true};
  const pending = h.execute('roomJoinCardAction("cancel", "' + JOIN2 + '", 1)');
  assert.deepEqual(h.requests[0].data, {action: "roomJoinCancel", joinId: JOIN2});
  value.joins[1] = {...value.joins[1], phase: "cancelled", reason: "cancelled", canCancel: false};
  h.requests[0].resolve({roomJoin: value, itemId: JOIN2}); await pending;
  assert.equal(h.execute("roomJoinValue().joins[0].phase"), "awaiting-game");
  assert.equal(h.execute("roomJoinValue().joins[1].phase"), "cancelled");
  assert.equal(h.requests.length, 1); assert.equal(h.state.job.id, JOB);
});

test("request-start leases expire, ignore late old reads and never renew by rendering", () => {
  const h = harness(), old = h.execute("beginRoomJoinStateRequest()");
  h.clock += 50; const current = h.execute("beginRoomJoinStateRequest()"), value = dto();
  value.rooms[0].phase = "unavailable"; value.rooms[0].reason = "world-changed"; value.rooms[0].canJoin = false;
  assert.equal(h.accept(value, current), true); assert.equal(h.accept(dto(), old), false);
  assert.equal(h.execute("roomJoinValue().rooms[0].reason"), "world-changed");
  h.clock = current.started + 4999; assert.equal(h.execute("roomJoinLive()"), true);
  h.execute("roomJoinPanel(); updateRoomJoinState()"); h.clock++;
  assert.equal(h.execute("roomJoinLive()"), false);
  assert.equal(h.accept(dto(), current), true); assert.equal(h.execute("roomJoinLive()"), false);
  h.clock = 10; assert.equal(h.execute("roomJoinLive()"), false);
  h.context.performance.now = () => NaN; assert.equal(h.execute("roomJoinLive()"), false);
});

test("reads before and during a mutation cannot undo its accepted permission state", async () => {
  const h = harness(), old = h.execute("beginRoomJoinStateRequest()");
  const pending = h.execute('roomJoinCardAction("grant", "' + OFFER + '", 1)');
  const during = h.execute("beginRoomJoinStateRequest()"), granted = dto();
  granted.hosts[0] = host({phase: "granted", canGrant: false, canRevoke: true});
  h.requests[0].resolve({roomJoin: granted, itemId: OFFER}); await pending;
  assert.equal(h.accept(dto(), old), false); assert.equal(h.accept(dto(), during), false);
  // A stale full-state assignment must not replace the independently accepted DTO.
  h.state.roomJoin = dto();
  assert.equal(h.execute("roomJoinValue().hosts[0].phase"), "granted");
});

test("hide and focus fence outstanding reads and require a new observation", async () => {
  const h = harness(), beforeHide = h.execute("beginRoomJoinStateRequest()");
  h.context.document.hidden = true; await h.emit("visibilitychange");
  h.context.document.hidden = false; await h.emit("visibilitychange");
  assert.equal(h.accept(dto(), beforeHide), false); assert.equal(h.execute("roomJoinLive()"), false);
  h.accept(dto()); const beforeFocus = h.execute("beginRoomJoinStateRequest()"); await h.emit("focus");
  assert.equal(h.accept(dto(), beforeFocus), false); assert.equal(h.execute("roomJoinLive()"), false);
  h.accept(dto()); assert.equal(h.execute("roomJoinLive()"), true); assert.equal(h.requests.length, 0);
});

test("an obsolete failed read cannot invalidate a newer mutation and current failures fence older reads", async () => {
  const h = harness(), old = h.execute("beginRoomJoinStateRequest()");
  const pending = h.execute('roomJoinCardAction("grant", "' + OFFER + '", 1)');
  const granted = dto(); granted.hosts[0] = host({phase: "granted", canGrant: false, canRevoke: true});
  h.requests[0].resolve({roomJoin: granted, itemId: OFFER}); await pending;
  h.context.oldRequest = old; h.execute("failRoomJoinState(oldRequest)");
  assert.equal(h.execute("roomJoinLive()"), true);
  const beforeFailure = h.execute("beginRoomJoinStateRequest()"), failed = h.execute("beginRoomJoinStateRequest()");
  h.context.failedRequest = failed; h.execute("failRoomJoinState(failedRequest)");
  assert.equal(h.execute("roomJoinLive()"), false); assert.equal(h.accept(dto(), beforeFailure), false);
  assert.equal(h.execute("roomJoinValue().hosts[0].phase"), "granted");
});

test("job success persists its ordinary notice but awaits a separate actual world receipt", async () => {
  const h = harness(); h.open(); const pending = h.submit(); await flush(); h.requests[0].resolve(ack()); await pending;
  h.context.showStagedReview = () => {}; h.context.window.DownloadProgressUI.observe = () => {};
  h.execute("notice = productionCompletion.notice; tick = productionCompletion.tick;");
  const completion = h.execute("tick()"), value = dto();
  value.joins = [join({phase: "connecting", transportConnected: true, runId: RUN, slot: 0})];
  h.requests[1].resolve({id: JOB, kind: "room-join", roomJoinId: JOIN, busy: false, ok: true, message: "Готово.",
    gameExit: null, gameRunning: true, runningProfiles: [PROFILE], roomJoin: value, roomExchange: exchange()});
  await completion;
  assert.equal(h.requests[2].data.action, "experienceNotify");
  assert.equal(h.requests[2].data.message, "Готово."); assert.equal(h.requests[2].data.level, "success");
  h.requests[2].resolve({ok: true, unread: 1, latest: {id: 1, message: "Готово.", level: "success", read: false}}); await flush();
  assert.equal(h.execute("savingNotice || pendingNotices.length"), 0);
  assert.match(h.execute("roomJoinPanel()"), /Соединение установлено. Ожидаем входа в мир/);
  assert.doesNotMatch(h.execute("roomJoinPanel()"), /Вход в мир подтверждён/);
  value.joins[0] = {...value.joins[0], phase: "joined", reason: "joined", gameJoined: true, canCancel: false}; h.accept(value);
  assert.match(h.execute("roomJoinPanel()"), /Вход в мир подтверждён/);
  assert.deepEqual(h.requests.filter(row => row.data?.action !== "experienceNotify").map(row => row.data).filter(Boolean),
    [{action: "roomJoinStart", targetId: TARGET, revision: 1, operationId: OPERATION, profileId: PROFILE}]);
});

test("unsupported, stale and malformed join state has a scoped explanation without disabling saved profiles", () => {
  const h = harness(); h.state.roomJoin = null; h.accept(null);
  assert.match(h.execute("roomJoinPanel()"), /Не удалось прочитать состояние входа в мир/);
  assert.doesNotMatch(h.execute("roomJoinPanel()"), /data-room-join=/);
  assert.equal(h.state.profiles.length, 2);
  const value = dto(); value.capability.supported = false; value.capability.reason = "adapter-unavailable";
  value.hosts = []; value.rooms[0] = room({phase: "unsupported", reason: "unsupported", canJoin: false}); h.accept(value);
  assert.match(h.execute("roomJoinPanel()"), /Обнови лаунчер/);
  h.state.buildProfile = "stable"; assert.equal(h.execute("roomJoinPanel()"), "");
});

test("public labels are escaped and every join status has all ten interface languages", () => {
  const value = dto(); value.rooms[0].label = '<img src=x onerror=alert(1)>'; const h = harness(value);
  const markup = h.execute("roomJoinPanel()"); assert.match(markup, /&lt;img/); assert.doesNotMatch(markup, /<img/);
  const block = source.slice(source.indexOf("const roomJoinFormat"), source.indexOf("function friendsView"));
  const phrases = new Set([...block.matchAll(/("(?:\\.|[^"\\])*")/g)].map(match => JSON.parse(match[1])).filter(text => /[А-Яа-яЁё]/.test(text)));
  for (const phrase of phrases) for (const language of ["en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar"])
    assert.ok(i18n.messages[phrase]?.[language], `${language}: ${phrase}`);
  h.execute('roomJoinReasons.forEach(reason => roomJoinReasonText(reason))');
  assert.equal(h.requests.length, 0);
});
