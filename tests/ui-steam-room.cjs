// Production controller behavior with a deterministic authenticated service.
// These tests do not stand in for Steam connectivity or two-PC acceptance.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const ui = require("../ui/steam-room.js");
const i18n = require("../ui/i18n.js");
const settle = () => new Promise(setImmediate);

const PROFILE = {id: "vanilla-own", name: "My world", version: "1.21.1", loader: "vanilla"};
const GENERATION = "a".repeat(32), TOKEN = "private_invitation_token_123456789", FRIEND = "76561198012345678";
const room = (extra = {}) => ({state: "idle", revision: 1, sessionGeneration: GENERATION, role: "none",
  contextReady: true, relayStatus: "unknown", canHost: true, canAccept: true, canRefreshFriends: true,
  canReconnect: false, canClose: false, friends: [], invites: [], peers: [], ...extra});
const invitation = (extra = {}) => ({token: TOKEN, fromName: "Friend", expiresInSeconds: 60, canAccept: true, ...extra});
const key = (html, action) => Number(html.match(new RegExp('data-steam-action="' + action + '" data-steam-key="(\\d+)"'))?.[1]);
const disabled = (html, action) => new RegExp('data-steam-action="' + action + '"[^>]* disabled').test(html);

function harness(options = {}) {
  let time = 0, timerId = 0, allowed = true, language = "ru";
  const calls = [], timers = new Map();
  const controller = ui.createController({available: () => allowed, now: () => time, language: () => language,
    setTimeout(fn, delay) {const id = ++timerId; timers.set(id, {fn, at: time + delay}); return id;},
    clearTimeout(id) {timers.delete(id);}, afterAction() {},
    action(name, data) {return new Promise((resolve, reject) => calls.push({name, data, resolve, reject}));}, ...options});
  let current = room();
  controller.observe(current, {profile: PROFILE});
  return {controller, calls, timers,
    render: () => controller.render(current, {profile: PROFILE}),
    snapshot(value, profile = PROFILE) {current = value; controller.observe(value, {profile}); return controller.render(value, {profile});},
    allow(value) {allowed = value;}, language(value) {language = value;},
    async reply(snapshot, index = calls.length - 1) {calls[index].resolve({ok: true, room: snapshot}); await settle();},
    async fail(index = calls.length - 1) {calls[index].reject(Error(TOKEN + " native details")); await settle();},
    async advance(ms) {time += ms; for (const [id, timer] of [...timers]) if (timer.at <= time) {timers.delete(id); timer.fn();} await settle();},
  };
}

// A small event surface tests delegation and detached-node rejection. Real DOM
// layout, focus and select interactions are exercised by smoke_steam_room_ui.py.
function surface() {
  const events = {}, doc = {activeElement: null}, members = new Set();
  const host = {isConnected: true, ownerDocument: doc, html: "", attributes: {},
    get innerHTML() {return this.html;}, set innerHTML(value) {this.html = value; members.clear();},
    setAttribute(name, value) {this.attributes[name] = value;}, contains(node) {return members.has(node);},
    addEventListener(name, fn) {events[name] = fn;}, removeEventListener(name) {delete events[name];},
    querySelector() {return null;},
    emit(name, data) {events[name]?.({target: data});},
    node(dataset, extra = {}) {const node = {dataset, closest() {return this;}, ...extra}; members.add(node); return node;},
  };
  return host;
}

test("construction, rendering, mounting and poll observations never initialize Steam or accept overlay intents", () => {
  const h = harness(), host = surface();
  const snapshot = room({contextReady: false, invites: [invitation({joinRequested: true})]});
  h.snapshot(snapshot); h.controller.mount(host); h.controller.observe(snapshot); h.controller.unmount();
  assert.equal(h.calls.length, 0);
  assert.equal(h.timers.size, 0);
  assert.equal(h.controller.isActive(), false);
  assert.ok(disabled(h.render(), "host"));
  assert.ok(disabled(h.render(), "accept"));
});

test("public capability and malformed or oversized snapshots fail closed", async () => {
  const h = harness();
  h.allow(false);
  for (const action of ["friends", "host", "accept", "invite", "close", "refresh", "openSteam"])
    assert.equal(await h.controller.dispatch(action, 1), false);
  assert.match(h.render(), /пока недоступна/);
  h.allow(true);
  for (const value of [null, room({state: "native-secret"}), room({revision: -1}), room({role: "admin"}),
    room({sessionGeneration: "<script>"}), room({friends: Array(257).fill({id: FRIEND})}),
    room({invites: [invitation(), invitation()]}), room({invites: [invitation({expiresInSeconds: Infinity})]}),
    room({invites: [invitation({token: "short"})]})]) {
    assert.match(h.snapshot(value), /Состояние комнаты недоступно/);
    assert.equal(await h.controller.dispatch("friends"), false);
  }
  assert.deepEqual(h.calls, []);
  // Only an explicit safe read can recover an unavailable snapshot.
  const pending = h.controller.dispatch("refresh"); await settle();
  assert.deepEqual(h.calls[0].data, {});
  assert.equal(h.calls[0].name, "steamState");
  await h.reply(room({revision: 2})); assert.equal(await pending, true);
});

test("Connect is explicit, uses the exact revision/generation and suppresses double clicks", async () => {
  const h = harness(); h.snapshot(room({contextReady: false}));
  const request = h.controller.dispatch("friends");
  assert.equal(await h.controller.dispatch("friends"), false);
  assert.equal(await h.controller.dispatch("host"), false);
  await settle();
  assert.deepEqual(h.calls.map(({name, data}) => ({name, data})), [{name: "steamFriends", data: {expectedRevision: 1, sessionGeneration: GENERATION}}]);
  await h.reply(room({revision: 2, state: "network-starting", contextReady: false, canHost: false}));
  assert.equal(await request, true);
  assert.equal(h.controller.isActive(), true);
  assert.equal(h.calls.length, 1);
});

test("Host requires a connected context, one selected Vanilla 1.21.1 profile and no existing role", async () => {
  const h = harness();
  for (const profile of [null, {...PROFILE, version: "1.21.4"}, {...PROFILE, loader: "fabric"}]) {
    h.snapshot(room(), profile);
    assert.equal(await h.controller.dispatch("host"), false);
  }
  for (const snapshot of [room({contextReady: false}), room({canHost: false}), room({state: "error", role: "host"})]) {
    h.snapshot(snapshot); assert.equal(await h.controller.dispatch("host"), false);
  }
  h.snapshot(room());
  const pending = h.controller.dispatch("host"); await settle();
  assert.deepEqual(h.calls[0].data, {expectedRevision: 1, sessionGeneration: GENERATION, id: PROFILE.id});
  await h.reply(room({revision: 2, role: "host", state: "waiting-lan", canClose: true}));
  assert.equal(await pending, true);
  assert.equal(h.calls[0].name, "steamHost");
});

test("friend selection is explicit and only the selected allowed friend can receive an invitation", async () => {
  const h = harness(), host = surface();
  const snapshot = room({state: "hosting", role: "host", friends: [{id: FRIEND, name: "Friend", canInvite: true}, {id: "76561198012345679", name: "Unavailable", canInvite: false}]});
  h.snapshot(snapshot); h.controller.mount(host);
  assert.equal(await h.controller.dispatch("invite"), false);
  const values = [...host.html.matchAll(/<option value="(\d+)"/g)].map(match => match[1]);
  host.emit("change", host.node({steamControl: "friend"}, {value: values[1]}));
  assert.equal(await h.controller.dispatch("invite"), false);
  host.emit("change", host.node({steamControl: "friend"}, {value: values[0]}));
  const detached = host.node({steamAction: "invite"});
  const pending = h.controller.dispatch("invite"); await settle();
  assert.deepEqual(h.calls[0].data, {expectedRevision: 1, sessionGeneration: GENERATION, friendId: FRIEND});
  host.emit("click", detached); // The pending re-render detached this node.
  assert.equal(h.calls.length, 1);
  await h.reply(room({...snapshot, revision: 2})); assert.equal(await pending, true);
  h.controller.unmount();
  assert.equal(h.calls.length, 1); // Navigation is not a room close.
});

test("names are escaped; identities, tokens, addresses and raw helper errors never enter markup", () => {
  const h = harness();
  const html = h.snapshot(room({state: "hosting", role: "host", error: "unknown-error-" + TOKEN,
    message: TOKEN, lastError: TOKEN, address: "127.0.0.1:54321", lobby: TOKEN,
    friends: [{id: FRIEND, name: '<img onerror="steal()">\u202eName', canInvite: true}],
    peers: [{id: FRIEND, name: "<Player>", state: "connected", canRevoke: true}],
    invites: [invitation({fromName: '<script>secret()</script>\u2066'})]}));
  for (const value of [TOKEN, FRIEND, "127.0.0.1", "54321", "\u202e", "\u2066", "<script>", '<img onerror="'])
    assert.ok(!html.includes(value), value);
  assert.match(html, /&lt;Player&gt;/);
  assert.match(html, /&lt;script&gt;secret\(\)&lt;\/script&gt;/);
  assert.doesNotMatch(html, /AppID|SDK|SteamID|PowerShell|\.zip|python/i);
});

test("Accept targets the selected local profile only after a click and never follows joinRequested", async () => {
  const h = harness(), snapshot = room({invites: [invitation({joinRequested: true})]});
  const html = h.snapshot(snapshot), inviteKey = key(html, "accept");
  assert.equal(h.calls.length, 0);
  const pending = h.controller.dispatch("accept", inviteKey); await settle();
  assert.deepEqual(h.calls[0].data, {expectedRevision: 1, sessionGeneration: GENERATION, token: TOKEN, id: PROFILE.id});
  assert.equal(h.calls[0].name, "steamAccept");
  await h.reply(room({revision: 2, state: "joining", role: "guest", canClose: true}));
  assert.equal(await pending, true);
  assert.equal(await h.controller.dispatch("accept", inviteKey), false);
  assert.equal(h.calls.length, 1);
});

test("invitation keys survive reordering but cannot be reused for a new sender or session", async () => {
  const h = harness();
  const tokenB = "different_invitation_token_12345";
  const a = invitation(), b = invitation({token: tokenB, fromName: "Other"});
  const original = h.snapshot(room({invites: [a, b]})), aKey = key(original, "accept");
  h.snapshot(room({revision: 2, invites: [b, a]}));
  const pending = h.controller.dispatch("dismiss", aKey); await settle();
  assert.equal(h.calls[0].data.token, TOKEN);
  await h.reply(room({revision: 3, invites: [b]})); await pending;
  assert.equal(await h.controller.dispatch("accept", aKey), false);
  h.snapshot(room({revision: 4, invites: [a], sessionGeneration: "b".repeat(32)}));
  assert.equal(await h.controller.dispatch("accept", aKey), false);
  assert.equal(h.calls.length, 1);
});

test("invitation expiry is checked at click time and repeated snapshots cannot extend its lifetime", async () => {
  const h = harness(), snapshot = room({invites: [invitation({expiresInSeconds: 2})]});
  const inviteKey = key(h.snapshot(snapshot), "accept");
  await h.advance(1500);
  h.snapshot(snapshot); // Repeated countdown value must not buy another 2 seconds.
  await h.advance(501);
  assert.equal(await h.controller.dispatch("accept", inviteKey), false);
  assert.match(h.render(), /Приглашение истекло/);
  assert.equal(h.calls.length, 0);
  const dismiss = h.controller.dispatch("dismiss", inviteKey); await settle();
  assert.equal(h.calls[0].name, "steamDismiss");
  await h.reply(room({revision: 2})); await dismiss;
});

test("a newer poll wins over a delayed action acknowledgement without creating a false timeout state", async () => {
  const h = harness();
  const pending = h.controller.dispatch("friends"); await settle();
  h.snapshot(room({revision: 3, state: "hosting", role: "host", canClose: true}));
  await h.reply(room({revision: 2, state: "network-starting", contextReady: false}));
  assert.equal(await pending, true);
  assert.match(h.render(), /Комната открыта/);
  assert.doesNotMatch(h.render(), /Ответ не получен/);
  const close = h.controller.dispatch("close"); await settle();
  assert.equal(h.calls[1].data.expectedRevision, 3);
  await h.reply(room({revision: 4})); await close;
});

test("invalid generation at the same revision is rejected and an old generation cannot roll back a newer session", async () => {
  const h = harness();
  h.snapshot(room({revision: 4, sessionGeneration: "b".repeat(32)}));
  assert.equal(h.controller.observe(room({revision: 4})), false);
  assert.equal(await h.controller.dispatch("friends"), false);
  assert.equal(h.controller.observe(room({revision: 3})), true); // Valid, obsolete observation; no rollback.
  h.snapshot(room({revision: 5, sessionGeneration: "b".repeat(32)}));
  const pending = h.controller.dispatch("friends"); await settle();
  assert.equal(h.calls[0].data.sessionGeneration, "b".repeat(32));
  assert.equal(h.calls[0].data.expectedRevision, 5);
  await h.reply(room({revision: 6, sessionGeneration: "b".repeat(32)})); await pending;
});

test("lost acknowledgement does not retry mutations and requires a successful explicit state read", async () => {
  const h = harness({timeout: 50}), snapshot = room({invites: [invitation()]});
  const pending = h.controller.dispatch("accept", key(h.snapshot(snapshot), "accept")); await settle();
  await h.advance(50); assert.equal(await pending, false);
  assert.match(h.render(), /Ответ не получен/);
  assert.equal(await h.controller.dispatch("friends"), false);
  assert.equal(await h.controller.dispatch("host"), false);
  await h.reply(room({revision: 8, state: "joined", role: "guest"}), 0); // Late response to the timed-out request is ignored.
  assert.doesNotMatch(h.render(), /Minecraft подтвердил/);
  assert.equal(h.calls.length, 1);
  const read = h.controller.dispatch("refresh"); await settle();
  assert.deepEqual(h.calls[1].data, {});
  assert.equal(h.calls[1].name, "steamState");
  await h.reply(room({revision: 2, state: "joining", role: "guest"}));
  assert.equal(await read, true);
  assert.doesNotMatch(h.render(), /Ответ не получен/);
  assert.equal(h.calls.length, 2);
  assert.equal(h.timers.size, 0);
});

test("failed or malformed responses are redacted; automatic polls cannot silently authorize replay", async () => {
  const h = harness();
  const pending = h.controller.dispatch("friends"); await settle(); await h.fail();
  assert.equal(await pending, false);
  h.snapshot(room({revision: 2}));
  assert.equal(await h.controller.dispatch("friends"), false);
  assert.ok(!h.render().includes(TOKEN));
  const refresh = h.controller.dispatch("refresh"); await settle();
  h.calls[1].resolve({ok: true, room: {error: TOKEN}}); await settle();
  assert.equal(await refresh, false);
  assert.equal(await h.controller.dispatch("host"), false);
  assert.equal(h.calls.length, 2);
});

test("rejoin needs a new current invitation; host revoke and close remain explicit", async () => {
  const h = harness();
  h.snapshot(room({state: "peer-closed", canReconnect: true}));
  assert.equal(await h.controller.dispatch("rejoin", 1), false);
  const newInvite = invitation({token: "fresh_reconnect_invitation_12345"});
  const inviteKey = key(h.snapshot(room({revision: 2, state: "peer-closed", canReconnect: true, invites: [newInvite]})), "rejoin");
  const pending = h.controller.dispatch("rejoin", inviteKey); await settle();
  assert.equal(h.calls[0].name, "steamRejoin"); assert.equal(h.calls[0].data.token, newInvite.token);
  await h.reply(room({revision: 3, state: "joining", role: "guest", canClose: true})); await pending;
  assert.equal(await h.controller.dispatch("revoke", inviteKey), false);
  const html = h.snapshot(room({revision: 4, state: "hosting", role: "host", canClose: true,
    peers: [{id: FRIEND, name: "Friend", state: "invited", canRevoke: true}]}));
  const revoke = h.controller.dispatch("revoke", key(html, "revoke")); await settle();
  assert.equal(h.calls[1].name, "steamRevoke"); assert.equal(h.calls[1].data.peerId, FRIEND);
  await h.reply(room({revision: 5, state: "hosting", role: "host", canClose: true})); await revoke;
  assert.equal(h.calls.length, 2);
  const close = h.controller.dispatch("close"); await settle();
  assert.equal(h.calls[2].name, "steamClose");
  await h.reply(room({revision: 6, state: "closing", role: "none"})); await close;
});

test("Open Steam is a separate explicit action and must return an acknowledgement", async () => {
  const h = harness(); h.snapshot(room({state: "steam-missing", contextReady: false}));
  assert.equal(h.calls.length, 0);
  const pending = h.controller.dispatch("openSteam"); await settle();
  assert.deepEqual(h.calls[0].data, {}); assert.equal(h.calls[0].name, "openSteam");
  h.calls[0].resolve({ok: false}); await settle(); assert.equal(await pending, false);
  assert.match(h.render(), /Ответ не получен/);
});

test("relay availability, native transport and game launch never claim a Minecraft login", () => {
  const h = harness();
  for (const state of ["idle", "network-starting", "hosting", "joining", "launching"]) {
    const html = h.snapshot(room({state, relayStatus: "available"}));
    assert.match(html, /Служба ретрансляции Steam доступна/);
    assert.doesNotMatch(html, /Minecraft подтвердил вход|двух ПК|PASS/);
  }
  assert.match(h.snapshot(room({state: "joined"})), /Minecraft подтвердил вход на сервер/);
  assert.match(h.snapshot(room({state: "error", error: "steam-invite-expired"})), /Попроси друга отправить новое/);
  assert.match(h.snapshot(room({state: "error", error: "steam-game-ambiguous"})), /Оставь одно окно/);
  for (const {code} of i18n.languages) {
    h.language(code);
    const html = h.snapshot(room({state: "error", error: "steam-game-login-timeout"}));
    const expected = code === "ru" ? ui.messages.loginTimeout : ui.translations[code].loginTimeout;
    assert.ok(html.includes(expected), code + ": login timeout must explain the new-invitation recovery");
  }
});

test("every player label and error is available in all ten locales without Russian fallback", () => {
  const h = harness();
  for (const {code} of i18n.languages) {
    h.language(code);
    if (code !== "ru") {
      assert.deepEqual(Object.keys(ui.translations[code]).sort(), Object.keys(ui.messages).sort(), code);
      for (const [key, value] of Object.entries(ui.translations[code])) {
        assert.equal(typeof value, "string", code + ":" + key);
        assert.ok(value.length > 0 && value.length <= 300, code + ":" + key);
        assert.doesNotMatch(value, /[А-Яа-яЁё]/, code + ":" + key);
      }
    }
    const html = h.snapshot(room({state: "hosting", role: "host", canClose: true,
      invites: [invitation()], peers: [{id: FRIEND, name: "Friend", state: "invited", canRevoke: true}]}));
    if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    assert.ok(html.includes(code === "ru" ? ui.messages.title : ui.translations[code].title), code);
  }
});

test("production Friends integration requires the exact runtime capability and leaves the public gate intact", () => {
  const requests = [], context = {AbortController, URLSearchParams, console,
    window: {addEventListener() {}, scrollTo() {}},
    document: {querySelector: () => ({addEventListener() {}}), querySelectorAll: () => [], addEventListener() {}},
    location: {hash: "#test", pathname: "/"}, history: {replaceState() {}},
    sessionStorage: {setItem() {}, getItem: () => "test"}, setTimeout: () => 1, clearTimeout() {},
    fetch: url => {requests.push(url); return new Promise(() => {});}};
  vm.createContext(context);
  for (const file of ["app.js", "steam-room.js"]) vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", file), "utf8"), context);
  context.window.SteamRoomUI = context.SteamRoomUI;
  const run = source => vm.runInContext(source, context);
  run(`state = {profiles: [${JSON.stringify(PROFILE)}], active: '${PROFILE.id}', steam: {room: ${JSON.stringify(room())}}}`);
  for (const value of [false, undefined, 1, "true"]) {
    context.capability = value; run("state.steam.runtimeAvailable = capability");
    assert.match(run("friendsView()"), /steam-release-blocked/);
    assert.doesNotMatch(run("friendsView()"), /data-steam-room/);
  }
  run("state.steam.runtimeAvailable = true");
  assert.match(run("friendsView()"), /data-steam-room/);
  assert.doesNotMatch(run("friendsView()"), /steam-release-blocked/);
  assert.deepEqual(requests, ["/api/state"]); // The module adds no startup request.
});
