// Production UI under a controlled local API; no Steam or GameMain claim.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const i18n = require("../ui/i18n.js");
const source = fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8");
const ID = "a".repeat(32), PEER = "b".repeat(32), OFFER = "c".repeat(32), TARGET = "d".repeat(32);
const RUN = "e".repeat(32), PROFILE = "f".repeat(32), HASH = "1".repeat(64), CONTENT = "2".repeat(64), JOB = "1234567890";
const clone = value => JSON.parse(JSON.stringify(value));
const flush = () => new Promise(resolve => setImmediate(resolve));
const composition = () => ({status: "complete", components: {execution: "observed", sharedConfigs: "observed",
  scripts: "not-required", serverConfig: "observed", worldResources: "observed"}});
const capability = (available = true) => available
  ? {available: true, provider: "authenticated-fixture", reason: null, liveSteam: "NOT_RUN"}
  : {available: false, provider: "unavailable", reason: "standalone-steam-context-unconfirmed", liveSteam: "NOT_RUN"};
const room = () => ({id: ID, peerId: PEER, revision: 1, label: "Room", status: "available", owned: false,
  fileCount: 1, byteCount: 3, composition: composition()});
const offer = (changes = {}) => ({id: OFFER, peerId: PEER, roomId: ID, revision: 1, label: "Room", status: "offered",
  owned: false, fileCount: 1, byteCount: 3, peerFileCount: 1, executableCount: 1, composition: composition(), ...changes});
const target = (changes = {}) => ({id: TARGET, peerId: PEER, roomId: ID, offerId: OFFER, revision: 1, label: "Room",
  phase: "accepted", fileCount: 1, byteCount: 3, receivedFiles: 0, receivedBytes: 0, allowExecutable: true,
  allowCatalog: false, roomAvailable: true, canPrepare: false, ...changes});
const exchange = (available = true) => ({format: "BlockHarborRoomExchange/1", capability: capability(available),
  peers: available ? [{id: PEER, name: "Peer", available: true}] : [], rooms: available ? [room()] : [],
  offers: available ? [offer()] : [], receives: []});
const nativeExchange = (reason = "not-started") => ({...exchange(false), capability: {
  available: reason === null, provider: "steam-native-480", reason, liveSteam: "NOT_RUN"}});
const preview = () => ({previewId: ID, revision: 1, label: "Selected source", fileCount: 1, byteCount: 3,
  peerFileCount: 1, executableCount: 1, composition: composition(), files: [{contentId: CONTENT, path: "mods/selected.jar", kind: "mod", size: 3}]});
const run = () => ({runId: RUN, profile: PROFILE, slot: 0, capture: "captured-before-start", reason: null, snapshotId: HASH,
  runtime: {minecraft: "1.21.1", loader: "neoforge", loaderVersion: "21.1.267", installedId: "neoforge-21.1.267"},
  fileCount: 1, byteCount: 3, compatibility: "unconfirmed", shareable: false, copy: {available: true, reason: null}});
function node() {
  let html = "", text = "";
  return {hidden: false, disabled: false, dataset: {}, setAttribute() {}, removeAttribute() {}, addEventListener() {},
    replaceChildren() {html = text = "";}, get innerHTML() {return html;}, set innerHTML(value) {html = String(value); text = "";},
    get textContent() {return text;}, set textContent(value) {text = String(value); html = "";}};
}
function harness(value = exchange()) {
  const requests = [], notices = [], modals = [], nodes = new Map(), listeners = new Map(), timers = new Map();
  let form = null, clock = 100, nextTimer = 0;
  const dummy = {...node(), focus() {}, classList: {toggle() {}}, querySelector() {return this;}};
  const dialog = {open: false, close() {this.open = false;}, addEventListener() {}, removeEventListener() {}};
  const context = {
    BlockHarborI18n: i18n, performance: {now: () => clock}, CSS: {escape: value => value},
    document: {hidden: false, body: {}, querySelector: selector => nodes.get(selector) || dummy, querySelectorAll: () => [],
      addEventListener(type, fn) {listeners.set(type, [...(listeners.get(type) || []), fn]);}},
    window: {addEventListener() {}, scrollTo() {}, DownloadProgressUI: {remember() {}, relocate() {}, isActive() {return false;}}},
    location: {hash: "#fixture", pathname: "/"}, sessionStorage: {getItem: () => "fixture", setItem() {}}, history: {replaceState() {}},
    setTimeout(fn, delay) {timers.set(++nextTimer, {fn, delay}); return nextTimer;}, clearTimeout(id) {timers.delete(id);},
    URLSearchParams, AbortController, fetch: () => new Promise(() => {}),
    request(url, options = {}) {return new Promise((resolve, reject) => requests.push({url,
      data: options.body ? JSON.parse(options.body) : null, resolve, reject}));},
    showModal(title, html) {
      if (form) form.isConnected = false;
      const fields = {}, elements = {namedItem: name => fields[name] || null};
      for (const match of html.matchAll(/<select[^>]*name="([^"]+)"[^>]*>([\s\S]*?)<\/select>/g))
        fields[match[1]] = {name: match[1], value: match[2].match(/value="([^"]*)"/)[1]};
      for (const match of html.matchAll(/<input[^>]*name="([^"]+)"[^>]*>/g))
        fields[match[1]] = {name: match[1], value: match[0].match(/value="([^"]*)"/)?.[1] || "", checked: false};
      const status = node(), output = node(), submit = node(), grant = node(), box = node();
      let choices = [];
      Object.defineProperty(box, "innerHTML", {get: () => box.markup || "", set(markup) {
        box.markup = markup;
        choices = [...markup.matchAll(/data-room-content value="([^"]*)"/g)].map(match => ({value: match[1], checked: false}));
      }});
      box.replaceChildren = () => {box.markup = ""; choices = [];};
      form = {isConnected: true, elements, fields, listeners: {}, status, output, submit, grant, box,
        addEventListener(type, fn) {this.listeners[type] = fn;},
        querySelector(selector) {return ({'[type="submit"]': submit, "[data-room-status]": status,
          "[data-room-preview]": box, "[data-room-grant]": box.markup ? grant : null, "[data-room-search-results]": output})[selector];},
        querySelectorAll() {return choices.filter(item => item.checked);}, get choices() {return choices;}};
      nodes.set("#roomExchangeForm", form); dialog.open = true;
      modals.push({title, html, form});
    }, notify: (...args) => notices.push(args),
  };
  nodes.set("#dialog", dialog);
  vm.createContext(context);
  vm.runInContext(source, context);
  const execute = text => vm.runInContext(text, context);
  context.fixture = {buildProfile: "development", active: PROFILE, profiles: [], steam: {}, job: {busy: false},
    gameRunning: false, runningProfiles: [], preparingProfiles: [], roomExchange: value,
    runSnapshots: {phase: "M1a", compatibility: "unconfirmed", shareable: false, runs: [run()]}};
  context.productionCompletion = {notice: execute("notice"), tick: execute("tick")};
  execute('state = fixture; view = "friends"; api = request; modal = showModal; notice = notify; tick = async () => {}; refresh = async () => {}; acceptRoomExchangeState({roomExchange: state.roomExchange}, performance.now());');
  return {execute, context, state: context.fixture, requests, notices, modals, dialog, timers,
    get form() {return form;}, set clock(value) {clock = value;}, get clock() {return clock;},
    decode(value, name = "decodeRoomExchangeState") {context.input = value; return execute(name + "(input)");},
    accept(value, started = clock) {context.value = value; context.started = started; execute("acceptRoomExchangeState({roomExchange: value}, started)");},
    submit() {return form.listeners.submit({preventDefault() {}});},
    click(selector, dataset = {}) {return form.listeners.click({target: {closest: expected => expected.includes(selector) ? {dataset} : null}});},
    replace() {form.isConnected = false; nodes.delete("#roomExchangeForm"); dialog.open = true;},
    emit(type, event = {}) {return Promise.all((listeners.get(type) || []).map(fn => fn(event)));},
  };
}

test("actual completed room job persists its ordinary notification without another room action", async () => {
  const h = harness(nativeExchange());
  // The staged-download dialog lives in another production UI script. Its
  // DOM is unrelated to this room job; keep the actual tick/notice queue.
  h.context.showStagedReview = () => {};
  h.context.window.DownloadProgressUI.observe = () => {};
  const accepted = h.execute('roomExchangeJob("roomExchangeRefresh", {})');
  assert.deepEqual(h.requests[0].data, {action: "roomExchangeRefresh"});
  h.requests[0].resolve({job: JOB});
  await accepted;
  h.execute("notice = productionCompletion.notice; tick = productionCompletion.tick;");
  const completion = h.execute("tick()");
  assert.equal(h.requests[1].url, "/api/job");
  h.requests[1].resolve({id: JOB, kind: "room-exchange-refresh", busy: false, ok: true, message: "Готово.",
    gameExit: null, gameRunning: false, roomExchange: nativeExchange(null)});
  await completion;
  assert.equal(h.requests.length, 3);
  const notification = h.requests[2];
  assert.equal(notification.url, "/api/action");
  assert.deepEqual(Object.keys(notification.data).sort(), ["action", "eventKey", "level", "message"]);
  assert.equal(notification.data.action, "experienceNotify");
  assert.equal(notification.data.message, "Готово.");
  assert.equal(notification.data.level, "success");
  assert.match(notification.data.eventKey, /^ui:[a-z0-9]+:[a-z0-9]+:1$/);
  notification.resolve({ok: true, unread: 1, latest: {id: 1, message: "Готово.", level: "success", read: false}});
  await flush();
  assert.equal(h.execute("savingNotice || pendingNotices.length"), 0);
  assert.deepEqual(h.requests.filter(row => row.data?.action.startsWith("roomExchange")).map(row => row.data),
    [{action: "roomExchangeRefresh"}]);
  assert.equal(h.state.roomExchange.capability.available, true);
  assert.equal(h.state.roomExchange.peers.length, 0);
});

test("strict room state is detached and never promotes transport into world readiness", () => {
  const h = harness(), decoded = h.decode(exchange());
  assert.equal(decoded.capability.liveSteam, "NOT_RUN");
  assert.equal(decoded.rooms[0].composition.status, "complete");
  decoded.rooms[0].label = "Changed";
  assert.equal(h.state.roomExchange.rooms[0].label, "Room");
  assert.equal(h.execute("decodeRoomExchangeCapability({...state.roomExchange.capability, liveSteam:'PASS'})"), null);
  assert.equal(h.execute("decodeRoomExchangeCapability({...state.roomExchange.capability, provider:'steam'})"), null);
});

test("malformed identities, private fields, counts and false complete are rejected", () => {
  const h = harness();
  const mutations = [
    x => x.privatePath = "/private/source", x => x.rooms[0].token = "secret", x => x.rooms[0].revision = true,
    x => x.rooms[0].revision = 2 ** 53, x => x.peers[0].id = "76561198000000001",
    x => x.rooms[0].peerId = "provider-peer", x => x.rooms.push(clone(x.rooms[0])), x => x.peers[0].available = 1,
    x => x.rooms[0].byteCount = -1, x => x.rooms[0].fileCount = 4001, x => x.rooms[0].label = " bad ",
    x => x.rooms[0].composition.components.execution = "not-required",
    x => x.rooms[0].composition.components.scripts = "unavailable",
    x => x.capability = capability(false), x => x.rooms[0].status = "ready",
  ];
  for (const change of mutations) {const value = exchange(); change(value); assert.equal(h.decode(value), null, String(change));}
  for (const status of ["offered", "accepted"]) {
    const value = exchange(false); value.offers = [offer({status})];
    assert.equal(h.decode(value), null, "unavailable capability cannot publish " + status);
  }
});

test("ready requires exact totals and phase; no cancelled or blocked target can prepare", () => {
  const h = harness(), value = exchange();
  value.receives = [target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true})];
  assert.ok(h.decode(value));
  for (const mutation of [{receivedBytes: 2}, {receivedFiles: 0}, {canPrepare: false}, {phase: "cancelled"}, {phase: "blocked"}]) {
    const invalid = clone(value); Object.assign(invalid.receives[0], mutation); assert.equal(h.decode(invalid), null);
  }
});

test("preview binds explicit files, unique content count, paths and byte totals", () => {
  const h = harness();
  assert.ok(h.decode(preview(), "decodeRoomExchangePreview"));
  for (const mutation of [{peerFileCount: 0}, {byteCount: 4}, {token: "secret"}, {revision: "1"}]) {
    assert.equal(h.decode({...preview(), ...mutation}, "decodeRoomExchangePreview"), null);
  }
  for (const path of ["../outside", "config/../private", "C:\\private", "mods/x\n.jar", "accounts/token.json"]) {
    const value = preview(); value.files[0].path = path; assert.equal(h.decode(value, "decodeRoomExchangePreview"), null);
  }
  const duplicate = preview(); duplicate.files.push({...duplicate.files[0]});
  duplicate.fileCount = 2; duplicate.byteCount = 6;
  assert.equal(h.decode(duplicate, "decodeRoomExchangePreview"), null);
});

test("production unavailable panel works without a game, profile or fake participant", () => {
  const h = harness(exchange(false));
  h.state.runSnapshots.runs = [];
  const html = h.execute("roomExchangePanel()");
  assert.match(html, /Самостоятельный канал обмена Steam ещё не подтверждён/);
  assert.match(html, /data-act="refreshRoomExchange" disabled/);
  assert.match(html, /Нет подтверждённых комнат/);
  assert.doesNotMatch(html, /data-room-exchange=|7656119|GameReady/);
  assert.match(h.execute("friendsView()"), /friends-panels/);
  assert.equal(h.state.gameRunning, false);
  h.state.buildProfile = "stable";
  assert.equal(h.execute("roomExchangePanel()"), "");
});

test("native capabilities require exact readiness and finite reasons without granting peer authority", () => {
  const h = harness();
  for (const reason of [null, "not-started", "steam-client-not-running", "login-required", "initialization-failed", "disconnected",
    "helper-missing", "unsupported-platform", "integrity-error"]) assert.ok(h.decode(nativeExchange(reason)), String(reason));
  for (const mutation of [x => x.reason = "ready", x => x.reason = "C:/private/steam",
    x => x.available = true, x => x.liveSteam = "PASS", x => x.authenticated = true,
    x => x.provider = "steam", x => x.available = 0]) {
    const value = nativeExchange(); mutation(value.capability);
    assert.equal(h.decode(value), null);
  }
  const unstarted = nativeExchange(); unstarted.peers = [{id: PEER, name: "Peer", available: true}];
  assert.equal(h.decode(unstarted), null);
  const ready = nativeExchange(null); ready.rooms = [room()]; ready.rooms[0].composition.status = "complete";
  ready.rooms[0].composition.components.execution = "unavailable";
  assert.equal(h.decode(ready), null);
});

test("installed native helper starts only on explicit Refresh without Minecraft or profiles", async () => {
  const h = harness(nativeExchange()); h.state.runSnapshots.runs = [];
  const html = h.execute("roomExchangePanel()");
  assert.match(html, /Подключить Steam/);
  assert.match(html, /Minecraft запускать не требуется/);
  assert.doesNotMatch(html.match(/<button[^>]*data-act="refreshRoomExchange"[^>]*>/)[0], /disabled/);
  assert.match(html, /data-act="previewHostRoom" disabled/);
  assert.equal(h.requests.length, 0);
  const work = h.execute("dispatch('refreshRoomExchange')");
  assert.deepEqual(h.requests[0].data, {action: "roomExchangeRefresh"});
  h.requests[0].resolve({job: JOB});
  await work;
  assert.equal(h.requests.length, 1);
  assert.equal(h.state.gameRunning, false);
  assert.equal(h.state.profiles.length, 0);
  assert.equal(h.state.roomExchange.peers.length, 0);
});

test("native failure reasons permit only deliberate retry and keep offline verified targets", async () => {
  for (const [reason, text, retry] of [
    ["steam-client-not-running", "Запусти Steam", true], ["login-required", "Войди в аккаунт Steam", true],
    ["initialization-failed", "одинаковыми правами", true], ["disconnected", "новое разрешение", true],
    ["helper-missing", "отсутствует", false], ["unsupported-platform", "не поддерживается", false],
    ["integrity-error", "Переустанови", false]]) {
    const value = nativeExchange(reason);
    value.receives = [target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true, roomAvailable: false})];
    const h = harness(value), html = h.execute("roomExchangePanel()");
    assert.match(html, new RegExp(text));
    assert.equal(/disabled/.test(html.match(/<button[^>]*data-act="refreshRoomExchange"[^>]*>/)[0]), !retry);
    assert.doesNotMatch(html.match(/<button[^>]*data-room-exchange="search"[^>]*>/)[0], /disabled/);
    const work = h.execute("dispatch('refreshRoomExchange')");
    if (retry) {assert.deepEqual(h.requests[0].data, {action: "roomExchangeRefresh"}); h.requests[0].resolve({job: JOB});}
    await work;
    assert.equal(h.requests.length, retry ? 1 : 0);
  }
});

test("native READY alone creates no room or game claim and its empty-state status expires", () => {
  const h = harness(nativeExchange(null)); h.state.runSnapshots.runs = [];
  const html = h.execute("roomExchangePanel()");
  assert.match(html, /Steam подключён/);
  assert.match(html, /только после подтверждения канала обмена/);
  assert.match(html, /Нет подтверждённых комнат/);
  assert.doesNotMatch(html, /data-room-exchange=|GameReady|Контролируемый канал/);
  h.clock = 5101;
  for (const {fn} of [...h.timers.values()]) fn();
  const displayed = h.execute("document.querySelector('[data-room-exchange-root]').innerHTML");
  assert.match(displayed, /Состояние Steam нужно обновить/);
  assert.doesNotMatch(displayed, /Steam подключён/);
  assert.equal(h.state.gameRunning, false);
});

test("terminal cancelled and blocked cards never offer resume; ready survives offline", () => {
  const value = exchange(false);
  value.receives = [
    target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true, roomAvailable: false}),
    target({id: "4".repeat(32), phase: "cancelled", roomAvailable: false}),
    target({id: "5".repeat(32), phase: "blocked", roomAvailable: false}),
    target({id: "6".repeat(32), phase: "interrupted", roomAvailable: false}),
  ];
  const h = harness(value), html = h.execute("roomExchangePanel()");
  assert.equal((html.match(/data-room-exchange="search"/g) || []).length, 1);
  assert.equal((html.match(/data-room-exchange="resume"/g) || []).length, 1);
  assert.match(html, /Недостающие файлы участника требуют действующего разрешения/);
  assert.doesNotMatch(html, new RegExp('data-room-exchange="resume" data-room-id="' + "4".repeat(32)));
});

test("request-start freshness expires current authority without discarding retained targets", () => {
  const value = exchange();
  value.receives = [target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true})];
  const h = harness(value);
  assert.equal(h.execute("roomExchangeValue().rooms[0].status"), "available");
  h.clock = 5100;
  assert.equal(h.execute("roomExchangeValue().rooms[0].status"), "unavailable");
  assert.equal(h.execute("roomExchangeValue().receives[0].canPrepare"), true);
  h.execute("updateRoomExchangeState()");
  assert.equal(h.execute("roomExchangeLive()"), false);
  h.accept(value, 100); // A delayed response cannot earn five new seconds.
  assert.equal(h.execute("roomExchangeLive()"), false);
});

test("hide and focus invalidation require a new authenticated observation", async () => {
  const h = harness();
  h.context.document.hidden = true;
  await h.emit("visibilitychange");
  h.context.document.hidden = false;
  assert.equal(h.execute("roomExchangeLive()"), false);
  h.accept(exchange());
  assert.equal(h.execute("roomExchangeLive()"), true);
});

test("host preview and grant send only captured IDs and an explicit initially empty subset", async () => {
  const h = harness();
  h.execute("showRoomHostPreview()");
  const work = h.submit();
  assert.deepEqual(h.requests[0].data, {action: "roomExchangePreviewHost", runId: RUN, snapshotId: HASH});
  h.requests[0].resolve(preview());
  await work;
  assert.equal(h.form.choices[0].checked, false);
  assert.doesNotMatch(h.form.box.markup.replace(/value="[^"]*"/g, ""), new RegExp(CONTENT));
  h.form.choices[0].checked = true;
  const grant = h.click("[data-room-grant]");
  assert.deepEqual(h.requests[1].data, {action: "roomExchangeGrant", previewId: ID, revision: 1, peerId: PEER, contentIds: [CONTENT]});
  const updated = exchange(); updated.offers = [offer({owned: true})];
  h.requests[1].resolve({roomExchange: updated, itemId: OFFER});
  await grant;
  assert.equal(h.dialog.open, false);
  assert.equal(h.requests.length, 2);
});

test("changing source while preview is pending cannot reveal or grant its returned files", async () => {
  const h = harness();
  h.execute("showRoomHostPreview()");
  const work = h.submit();
  h.form.fields.run.value = ID;
  h.form.listeners.change({target: h.form.fields.run});
  h.requests[0].resolve(preview());
  await work;
  assert.equal(h.form.box.innerHTML, "");
  assert.equal(h.requests.length, 1);
});

test("guest executable and catalogue consent are explicit and bound to one offer", async () => {
  const h = harness();
  h.execute("showRoomOfferAcceptance('" + OFFER + "', 1)");
  assert.equal(h.form.fields.executable.checked, false);
  assert.equal(h.form.fields.catalog.checked, false);
  await h.submit();
  assert.equal(h.requests.length, 0);
  h.form.fields.executable.checked = true;
  const accepting = h.submit();
  assert.deepEqual(h.requests[0].data, {action: "roomExchangeAccept", offerId: OFFER, revision: 1, allowExecutable: true, allowCatalog: false});
  const accepted = exchange(); accepted.offers[0].status = "accepted"; accepted.receives = [target()];
  h.requests[0].resolve({roomExchange: accepted, itemId: TARGET});
  await flush();
  assert.deepEqual(h.requests[1].data, {action: "roomExchangeReceive", targetId: TARGET});
  h.requests[1].resolve({job: JOB});
  await accepting;
  assert.equal(h.dialog.open, false);
  assert.equal(h.requests.length, 2); // Never Play / join.
});

test("late acceptance preserves newer modal and never starts background receiving", async () => {
  const h = harness();
  h.execute("showRoomOfferAcceptance('" + OFFER + "', 1)");
  h.form.fields.executable.checked = true;
  const work = h.submit();
  h.replace();
  const accepted = exchange(); accepted.receives = [target()];
  h.requests[0].resolve({roomExchange: accepted, itemId: TARGET});
  await work;
  assert.equal(h.requests.length, 1);
  assert.equal(h.dialog.open, true);
});

test("a newer accepted job prevents old direct acknowledgement from claiming current state", async () => {
  const h = harness(), request = h.execute("roomExchangeRequest('roomExchangeGetOffer', {peerId:'" + PEER + "',roomId:'" + ID + "',revision:1})");
  h.execute("acceptedJobGeneration++");
  const old = exchange(); old.rooms[0].label = "Old";
  h.requests[0].resolve({roomExchange: old, itemId: null});
  assert.equal(await request, null);
  assert.equal(h.state.roomExchange.rooms[0].label, "Room");
});

test("bad accepted target identity or consent cannot start receiving", async () => {
  for (const mutation of [{revision: 2}, {offerId: ID}, {peerId: ID}, {allowCatalog: true}]) {
    const h = harness();
    h.execute("showRoomOfferAcceptance('" + OFFER + "', 1)");
    h.form.fields.executable.checked = true;
    const work = h.submit(), accepted = exchange(); accepted.receives = [target(mutation)];
    h.requests[0].resolve({roomExchange: accepted, itemId: TARGET});
    await work;
    assert.equal(h.requests.length, 1);
    assert.match(h.form.status.textContent, /Не удалось прочитать/);
  }
});

test("cancel remains available during a receiving job and only addresses its opaque target", async () => {
  const value = exchange(); value.receives = [target({phase: "receiving"})];
  const h = harness(value); h.state.job.busy = true;
  const cancel = h.execute("roomExchangePanel()").match(/<button[^>]*data-room-exchange="cancel"[^>]*>/)?.[0];
  assert.ok(cancel);
  assert.doesNotMatch(cancel, /disabled/);
  const work = h.execute("roomExchangeCardAction('cancel','" + TARGET + "',1)");
  assert.deepEqual(h.requests[0].data, {action: "roomExchangeCancel", targetId: TARGET});
  const cancelled = exchange(); cancelled.receives = [target({phase: "cancelled"})];
  h.requests[0].resolve({roomExchange: cancelled, itemId: null});
  await work;
  assert.equal(h.requests.length, 1);
});

test("remote search job binds its target and cannot fall through to local snapshot actions", async () => {
  const value = exchange(false); value.receives = [target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true, roomAvailable: false})];
  const h = harness(value);
  const start = h.execute("showRoomExchangeSearch(roomExchangeValue().receives[0])");
  h.requests[0].resolve({job: JOB});
  await start;
  assert.deepEqual(h.requests[0].data, {action: "roomExchangeSearch", targetId: TARGET, revision: 1});
  h.context.finished = {id: JOB, busy: false, ok: true, roomTargetId: ID, roomRevision: 1};
  h.execute("finishRoomExchangeSearch(finished)");
  assert.match(h.form.status.textContent, /комната или её описание изменились/);
  assert.equal(h.form.output.innerHTML, "");
});

test("a retained remote search prepares an exact existing profile using only its own authority", async () => {
  const value = exchange(false); value.receives = [target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true, roomAvailable: false})];
  const h = harness(value);
  h.state.runSnapshots.guestPreparation = "durable-local-v1";
  const start = h.execute("showRoomExchangeSearch(roomExchangeValue().receives[0])");
  h.requests[0].resolve({job: JOB}); await start;
  h.context.finished = {id: JOB, busy: false, ok: true, roomTargetId: TARGET, roomRevision: 1, sourceSnapshotId: HASH,
    guestPreparation: {available: true, message: ""}, roomCandidateSearch: {format: "BlockHarborLocalCandidates/1",
      sourceSnapshotId: HASH, inspection: "current-profile", scope: "selected-inputs", compatibility: "unconfirmed",
      shareable: false, complete: false, profileCount: 1, rows: [{profileId: PROFILE, name: "Local instance", runtime: run().runtime,
        compositionMatch: "exact", counts: {missing: 0, extra: 0, changed: 0}, differences: {missing: [], extra: [], changed: []},
        detailsTruncated: false, runtimeDifferences: [], reasons: []}]}};
  h.execute("finishRoomExchangeSearch(finished)");
  assert.match(h.form.output.innerHTML, /data-room-prepare-existing/);
  assert.doesNotMatch(h.form.output.innerHTML, /data-run-guest-existing|data-run-candidate-select/);
  const preparation = h.click("[data-room-prepare-existing]", {roomPrepareExisting: PROFILE, searchJob: JOB, snapshotId: HASH});
  assert.deepEqual(h.requests[1].data, {action: "roomExchangePrepare", searchJob: JOB, targetId: TARGET, revision: 1, mode: "existing", profileId: PROFILE});
  h.requests[1].resolve({job: "abcdef0123", operationId: "7".repeat(32), replayed: false});
  await preparation;
  assert.equal(h.dialog.open, false);
  assert.equal(h.requests.length, 2);
});

test("remote no-match copy has separate consent authority and never forwards catalogue flags", async () => {
  const value = exchange(false); value.receives = [target({phase: "ready", receivedFiles: 1, receivedBytes: 3, canPrepare: true, roomAvailable: false})];
  const h = harness(value);
  h.state.runSnapshots.guestPreparation = "durable-local-v1";
  const start = h.execute("showRoomExchangeSearch(roomExchangeValue().receives[0])");
  h.requests[0].resolve({job: JOB}); await start;
  h.context.finished = {id: JOB, busy: false, ok: true, roomTargetId: TARGET, roomRevision: 1, sourceSnapshotId: HASH,
    guestPreparation: {available: true, message: ""}, roomCandidateSearch: {format: "BlockHarborLocalCandidates/1",
      sourceSnapshotId: HASH, inspection: "current-profile", scope: "selected-inputs", compatibility: "unconfirmed",
      shareable: false, complete: false, profileCount: 0, rows: []}};
  h.execute("finishRoomExchangeSearch(finished)");
  await h.click("[data-room-prepare-copy]", {roomPrepareCopy: "1", searchJob: JOB, snapshotId: HASH});
  assert.equal(h.form.fields.catalog, undefined);
  h.form.fields.name.value = "Received copy";
  const preparation = h.submit();
  assert.deepEqual(h.requests[1].data, {action: "roomExchangePrepare", searchJob: JOB, targetId: TARGET, revision: 1, mode: "copy", name: "Received copy"});
  h.requests[1].resolve({job: null, operationId: "7".repeat(32), replayed: false});
  await preparation;
  assert.equal(h.requests.length, 2);
  assert.equal(h.dialog.open, false);
});

test("optional malformed room state displays a scoped error and no enabled transfer authority", () => {
  const h = harness(null);
  assert.match(h.execute("roomExchangePanel()"), /Не удалось прочитать состояние обмена/);
  assert.doesNotMatch(h.execute("roomExchangePanel()"), /data-room-exchange=|data-act="previewHostRoom"/);
  assert.match(h.execute("friendsView()"), /friends-panels/);
});

test("job decoder rejects private fields and malformed acknowledgement without accepting a job", async () => {
  const h = harness();
  const work = h.execute("roomExchangeJob('roomExchangeRefresh', {})");
  h.requests[0].resolve({job: JOB, providerToken: "secret"});
  await assert.rejects(work, /Не удалось выполнить/);
  assert.equal(h.execute("lastJob"), "");
  assert.equal(h.execute("acceptedJobGeneration"), 0);
});

test("peer labels and selected relative paths remain escaped product data", async () => {
  const value = exchange(); value.peers[0].name = "<img onerror=attack>";
  value.rooms[0].label = "<script>attack()</script>";
  const h = harness(value), html = h.execute("roomExchangePanel()");
  assert.doesNotMatch(html, /<script>|<img /);
  assert.match(html, /&lt;script&gt;/);
  h.execute("showRoomHostPreview()");
  const work = h.submit(), result = preview(); result.files[0].path = "mods/<img>.jar";
  h.requests[0].resolve(result); await work;
  assert.match(h.form.box.innerHTML, /&lt;img&gt;/);
  assert.doesNotMatch(h.form.box.innerHTML, /<img>/);
});

test("visible pre-game rooms poll at three seconds, unavailable and hidden panels do not", () => {
  const h = harness();
  h.execute("schedulePoll()");
  assert.equal([...h.timers.values()].at(-1).delay, 3000);
  h.accept(exchange(false)); h.execute("schedulePoll()");
  assert.equal([...h.timers.values()].at(-1).delay, 15000);
  h.context.document.hidden = true; h.execute("schedulePoll()");
  assert.equal([...h.timers.values()].at(-1).delay, 60000);
});

test("new room labels are translated in all ten supported interface languages", () => {
  const section = source.slice(source.indexOf("const roomExchangeFormat"), source.indexOf("function friendsView"));
  const direct = [...section.matchAll(/\bbhAppText\(\s*("(?:\\.|[^"\\])*")\s*\)/g)].map(match => JSON.parse(match[1]));
  const statuses = ["Комната доступна", "Актуальность комнаты не подтверждена", "Комната закрыта", "Передача разрешена", "Описание принято",
    "Разрешение отозвано", "Получение файлов…", "Файлы приняты и проверены", "Получение прервано", "Получение отменено", "Получение недоступно"];
  const transport = section.slice(section.indexOf("function roomExchangeTransportText"), section.indexOf("function roomExchangePanel"));
  const transportPhrases = [...transport.matchAll(/("(?:\\.|[^"\\])*")/g)].map(match => JSON.parse(match[1])).filter(text => /[А-Яа-яЁё]/.test(text));
  for (const phrase of new Set([...direct, ...statuses, ...transportPhrases])) {
    assert.ok(i18n.messages[phrase], phrase);
    for (const {code} of i18n.languages.filter(row => row.code !== "ru")) assert.ok(i18n.messages[phrase][code]?.trim(), code + ": " + phrase);
  }
});
