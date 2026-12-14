// Production M5 UI against controlled DTOs. No Steam, GameMain or two-PC claim.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const i18n = require("../ui/i18n.js");
const source = fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8");
const [PROFILE, RUN, RUN2, SESSION, SESSION2, SKIN, SKIN2, RUN3, SESSION3] =
  Array.from({length: 9}, (_, index) => (index + 1).toString(16).padStart(32, "0"));
const MAIN = "a".repeat(64), DIGEST = "b".repeat(64), OTHER = "c".repeat(64), REVISION = "d".repeat(64);
const clone = value => JSON.parse(JSON.stringify(value));
const flush = () => new Promise(resolve => setImmediate(resolve));
const session = (changes = {}) => ({runId: RUN, profileId: PROFILE, slot: 0, appearanceSessionId: SESSION,
  revision: 1, appliedRevision: 1, source: "main-at-start", skinId: "main", digest: MAIN, model: "classic",
  sharing: "local", phase: "ready-local", reason: "ready", roomJoined: false, canSelect: true, canMakeMain: true, ...changes});
const dto = () => ({format: "BlockHarborRoomAppearance/1", capability: {supported: true, reason: "ready",
  recipe: "minecraft-1.21.1-neoforge-21.1.267", adapter: "e4steam-0.3.8", liveGameAcceptance: "NOT_RUN"},
  main: {revision: REVISION, digest: MAIN, model: "classic", publicSharingEnabled: false},
  sessions: [session(), session({runId: RUN2, appearanceSessionId: SESSION2, slot: 1})],
  wardrobe: [{id: SKIN, name: "First skin", digest: DIGEST, model: "slim"}, {id: SKIN2, name: "Second skin", digest: OTHER, model: "classic"}]});
function node() {
  let html = "", text = "";
  return {hidden: false, disabled: false, dataset: {}, setAttribute() {}, removeAttribute() {}, addEventListener() {},
    replaceChildren() {html = text = "";}, get innerHTML() {return html;}, set innerHTML(value) {html = String(value); text = "";},
    get textContent() {return text;}, set textContent(value) {text = String(value); html = "";}};
}
function harness(value = dto()) {
  i18n.setLanguage("ru");
  const requests = [], notices = [], modals = [], nodes = new Map(), listeners = new Map(), timers = new Map();
  let form = null, clock = 100, nextTimer = 0;
  const dummy = {...node(), focus() {}, classList: {toggle() {}}, querySelector() {return this;}};
  const dialog = {open: false, close() {this.open = false;}, addEventListener() {}, removeEventListener() {}};
  const listen = (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]);
  const context = {
    BlockHarborI18n: i18n, performance: {now: () => clock}, CSS: {escape: value => value},
    document: {hidden: false, body: {}, querySelector: selector => nodes.get(selector) || dummy,
      querySelectorAll: () => [], addEventListener: listen},
    window: {addEventListener: listen, scrollTo() {}, DownloadProgressUI: {remember() {}, relocate() {}, isActive() {return false;}},
      ProfileUI: {withSavedProfile: action => action()}},
    location: {hash: "#fixture", pathname: "/"}, sessionStorage: {getItem: () => "fixture", setItem() {}}, history: {replaceState() {}},
    setTimeout(fn, delay) {timers.set(++nextTimer, {fn, delay}); return nextTimer;}, clearTimeout(id) {timers.delete(id);},
    URLSearchParams, AbortController, fetch: () => new Promise(() => {}),
    request(url, options = {}) {return new Promise((resolve, reject) => requests.push({url,
      data: options.body ? JSON.parse(options.body) : null, resolve, reject}));},
    showModal(title, html) {
      if (form) form.isConnected = false;
      const fields = {}, submit = node(), status = node();
      for (const match of html.matchAll(/<select[^>]*name="([^"]+)"[^>]*>([\s\S]*?)<\/select>/g)) {
        const options = [...match[2].matchAll(/<option value="([^"]*)"([^>]*)>/g)];
        fields[match[1]] = {value: (options.find(option => option[2].includes("selected")) || options[0])[1]};
      }
      form = {isConnected: true, fields, elements: {namedItem: name => fields[name] || null}, submit, status, listeners: {},
        addEventListener(type, fn) {this.listeners[type] = fn;},
        querySelector(selector) {return ({'[type="submit"]': submit, '[data-appearance-status]': status})[selector];}};
      nodes.set("#roomAppearanceForm", form); dialog.open = true; modals.push({title, html, form});
    }, notify: (...args) => notices.push(args), previewCalls: 0,
  };
  nodes.set("#dialog", dialog);
  vm.createContext(context); vm.runInContext(source, context);
  const execute = text => vm.runInContext(text, context);
  context.fixture = {buildProfile: "development", active: PROFILE, language: "ru", nickname: "Player", model: "classic", skin: true,
    skinSharingEnabled: false, profiles: [{id: PROFILE, name: "Same build"}], job: {busy: false}, roomAppearance: value};
  execute('state = fixture; view = "profile"; api = request; modal = showModal; notice = notify; tick = async () => {}; preview = async () => {previewCalls++;}; acceptRoomAppearanceState(state, beginRoomAppearanceStateRequest());');
  return {execute, context, state: context.fixture, requests, notices, modals, dialog, timers, nodes,
    get form() {return form;}, set clock(value) {clock = value;}, get clock() {return clock;},
    decode(value) {context.input = value; return execute("decodeRoomAppearanceState(input)");},
    accept(value, request) {context.input = {roomAppearance: value}; context.requestInfo = request;
      return execute("acceptRoomAppearanceState(input, requestInfo || beginRoomAppearanceStateRequest())");},
    open(action = "select", row = value.sessions[0]) {context.openArgs = [action, row.runId, row.appearanceSessionId, row.revision];
      execute("showRoomAppearanceDialog(...openArgs)");},
    submit() {return form.listeners.submit({preventDefault() {}});},
    replace() {form.isConnected = false; nodes.delete("#roomAppearanceForm"); dialog.open = true;},
    emit(type) {return Promise.all((listeners.get(type) || []).map(fn => fn({})));},
  };
}
const ack = value => ({ok: true, roomAppearance: value});

test("appearance DTO is bounded, detached and pinned to the supported recipe", () => {
  const h = harness(), value = dto(), result = h.decode(value);
  result.main.model = "slim"; result.wardrobe[0].name = "Changed"; result.sessions[0].sharing = "room";
  assert.equal(value.main.model, "classic"); assert.equal(value.wardrobe[0].name, "First skin"); assert.equal(value.sessions[0].sharing, "local");
  const mutations = [x => x.path = "/private", x => x.capability.token = "secret", x => x.capability.recipe = "all",
    x => x.capability.adapter = "automatic", x => x.capability.liveGameAcceptance = "PASS", x => x.capability.supported = false,
    x => x.main.revision = 7, x => x.main.publicSharingEnabled = "false", x => x.main.digest = "path/skin.png",
    x => x.sessions[0].appearanceSessionId = "76561198000000000", x => x.sessions[0].uuid = "identity",
    x => x.sessions[0].revision = true, x => x.sessions[0].revision = 0, x => x.sessions[0].revision = 2 ** 53,
    x => x.sessions[0].appliedRevision = 2, x => x.sessions[0].source = "remote", x => x.sessions[0].sharing = "public",
    x => x.sessions[0].phase = "rendered-pixels", x => x.sessions[0].reason = "private error path", x => x.sessions[0].slot = 128,
    x => x.sessions[0].digest = null, x => x.sessions[0].canSelect = 1, x => x.sessions[0].roomJoined = 1,
    x => x.sessions.push(clone(x.sessions[0])), x => x.sessions[1].appearanceSessionId = SESSION,
    x => x.sessions = Array(129).fill(x.sessions[0]), x => x.wardrobe = Array(81).fill(x.wardrobe[0]),
    x => x.wardrobe[0].name = "skin\nsecret", x => x.wardrobe[0].name = "x".repeat(61), x => x.wardrobe[0].digest = null,
    x => x.wardrobe.push(clone(x.wardrobe[0]))];
  for (const change of mutations) {const invalid = dto(); change(invalid); assert.equal(h.decode(invalid), null, String(change));}
});

test("Stable and an unavailable recipe expose no enabled session actions", () => {
  const h = harness(); h.execute('state.buildProfile = "stable"');
  assert.equal(h.execute("roomAppearancePanel()"), ""); h.open(); assert.equal(h.form, null);
  const value = dto(); value.capability.supported = false; value.capability.reason = "unsupported";
  value.sessions.forEach(row => Object.assign(row, {canSelect: false, canMakeMain: false, phase: "unavailable", reason: "unsupported"}));
  const disabled = harness(value);
  assert.match(disabled.execute("roomAppearancePanel()"), /data-room-appearance="select"[^>]* disabled/);
  assert.match(disabled.execute("roomAppearancePanel()"), /Смена внешности пока недоступна/);
  disabled.open(); assert.equal(disabled.requests.length, 0);
});

test("selection binds one same-build window and never mutates main, privacy or the other window", async () => {
  const h = harness(), value = dto(); h.open("select", value.sessions[1]); h.form.fields.skin.value = SKIN;
  const pending = h.submit();
  assert.deepEqual(h.requests[0].data, {action: "roomAppearanceSelect", runId: RUN2, appearanceSessionId: SESSION2,
    expectedRevision: 1, skinId: SKIN, expectedMainRevision: REVISION});
  value.sessions[1] = session({...value.sessions[1], revision: 2, source: "launcher", skinId: SKIN, digest: DIGEST, model: "slim"});
  h.requests[0].resolve(ack(value)); await pending;
  assert.equal(h.dialog.open, false); assert.equal(h.execute("roomAppearanceValue().sessions[0].digest"), MAIN);
  assert.equal(h.execute("roomAppearanceValue().main.digest"), MAIN); assert.equal(h.execute("state.model"), "classic");
  assert.equal(h.execute("state.skinSharingEnabled"), false); assert.equal(h.requests.length, 1);
  assert.match(h.execute("roomAppearancePhaseText(roomAppearanceValue().sessions[1])"), /Ожидаем подтверждения/);
  value.sessions[1].appliedRevision = 2; h.accept(value);
  assert.equal(h.execute("roomAppearancePhaseText(roomAppearanceValue().sessions[1])"), "Игра подтвердила скин");
});

test("in-game selection advances only its session and stale acknowledgements cannot roll it back", () => {
  const h = harness(), value = dto();
  value.sessions[0] = session({revision: 3, appliedRevision: 3, source: "game", digest: OTHER, model: "slim"});
  assert.equal(h.accept(value), true); assert.equal(h.execute("roomAppearanceValue().main.digest"), MAIN);
  assert.equal(h.requests.length, 0); assert.equal(h.execute("state.model"), "classic");
  const stale = clone(value); stale.sessions[0].revision = 2; stale.sessions[0].appliedRevision = 2;
  assert.equal(h.accept(stale), false); assert.equal(h.execute("roomAppearanceValue().sessions[0].revision"), 3);
  assert.equal(h.execute("roomAppearanceLive()"), false);
});

test("room sharing is explicit, scoped and does not enable public nickname sharing", async () => {
  const h = harness(), value = dto();
  h.context.control = {checked: true, dataset: {appearanceRun: RUN, appearanceSession: SESSION, appearanceRevision: "1"}};
  const pending = h.execute("roomAppearanceSharingChange(control)");
  assert.deepEqual(h.requests[0].data, {action: "roomAppearanceSharing", runId: RUN, appearanceSessionId: SESSION, expectedRevision: 1, sharing: "room"});
  value.sessions[0].sharing = "room"; value.sessions[0].phase = "waiting-membership"; value.sessions[0].reason = "permission-required";
  h.requests[0].resolve(ack(value)); await pending;
  assert.match(h.execute("roomAppearancePanel()"), /Передача ожидает подтверждения комнаты/);
  assert.equal(h.execute("roomAppearanceValue().main.publicSharingEnabled"), false);
  assert.equal(h.execute("roomAppearanceValue().sessions[1].sharing"), "local"); assert.equal(h.execute("state.skinSharingEnabled"), false);
});

test("make-main explains current public sharing inline and waits for ordered profile saves", async () => {
  const value = dto(); value.main.publicSharingEnabled = true; value.sessions[0] = session({source: "game", digest: DIGEST, model: "slim"});
  const h = harness(value); let saved;
  h.context.window.ProfileUI.withSavedProfile = async action => {await new Promise(resolve => saved = resolve); return action();};
  h.open("make-main"); assert.match(h.modals[0].html, /Публикация по нику включена/);
  assert.doesNotMatch(h.modals[0].html, /type="checkbox"/);
  const pending = h.submit(); await flush(); assert.equal(h.requests.length, 0);
  saved(); await flush();
  assert.deepEqual(h.requests[0].data, {action: "roomAppearanceMakeMain", runId: RUN, appearanceSessionId: SESSION,
    expectedRevision: 1, expectedMainRevision: REVISION});
  const result = clone(value); result.main = {...result.main, revision: OTHER, digest: DIGEST, model: "slim"};
  h.requests[0].resolve(ack(result)); await pending;
  assert.equal(h.execute("state.model"), "slim"); assert.equal(h.execute("roomAppearanceValue().sessions[1].digest"), MAIN);
  assert.equal(h.execute("roomAppearanceValue().main.publicSharingEnabled"), true); assert.equal(h.requests.length, 1);
});

test("a newer PNG/model draft survives a late make-main acknowledgement", async () => {
  const value = dto(); value.sessions[0] = session({digest: DIGEST, model: "slim", source: "game"});
  const h = harness(value); h.open("make-main"); assert.match(h.modals[0].html, /Публикация по нику выключена/);
  const pending = h.submit(); await flush();
  h.execute('editCharacter("model", "slim"); editCharacter("model", "classic"); characterDraft().file = {name: "new.png"};');
  const result = clone(value); result.main = {...result.main, revision: OTHER, digest: DIGEST, model: "slim"};
  h.requests[0].resolve(ack(result)); await pending;
  assert.equal(h.execute("characterDraft().file.name"), "new.png"); assert.equal(h.execute("characterDraft().model"), "classic");
  assert.equal(h.execute("characterDraft().dirty.model"), true); assert.equal(h.context.previewCalls, 0);
  assert.equal(h.execute("state.skinSharingEnabled"), false);
});

test("session or main revision changing during profile flush blocks promotion", async () => {
  for (const field of ["main", "session", "navigation"]) {
    const value = dto(), h = harness(value); let saved;
    h.context.window.ProfileUI.withSavedProfile = async action => {await new Promise(resolve => saved = resolve); return action();};
    h.open("make-main"); const pending = h.submit(); await flush();
    if (field === "main") value.main.revision = OTHER;
    if (field === "session") value.sessions[0].revision++;
    if (field === "navigation") h.execute('navigationRequest++; view = "friends"'); else h.accept(value);
    saved(); await pending; assert.equal(h.requests.length, 0, field);
  }
});

test("main CAS changes invalidate only main selection; replacing wardrobe bytes invalidates its selection", () => {
  const h = harness(), value = dto(); h.open(); value.main.revision = OTHER; h.accept(value);
  assert.equal(h.form.submit.disabled, true);
  h.form.fields.skin.value = SKIN; h.form.listeners.change(); assert.equal(h.form.submit.disabled, false);
  value.wardrobe[0].digest = OTHER; h.accept(value); assert.equal(h.form.submit.disabled, true);
});

test("closed windows cannot be resurrected by delayed snapshots or targeted through a reused slot", () => {
  const h = harness(), value = dto(); h.open(); value.sessions = [value.sessions[1], session({runId: RUN3, appearanceSessionId: SESSION3})];
  assert.equal(h.accept(value), true); assert.equal(h.form.submit.disabled, true);
  assert.equal(h.accept(dto()), false); assert.equal(h.execute("roomAppearanceValue().sessions.some(row => row.runId === '" + RUN + "')"), false);
  assert.equal(h.requests.length, 0);
});

test("an ended row remains terminal even if a delayed acknowledgement has the same revision", () => {
  const h = harness(), value = dto();
  value.sessions[0] = session({phase: "ended", reason: "process-ended", canSelect: false, canMakeMain: false});
  h.accept(value); assert.equal(h.accept(dto()), false);
  assert.equal(h.execute("roomAppearanceValue().sessions[0].phase"), "ended");
});

test("world close accepts a fresh zero acknowledgement and the next world confirms the same selection afresh", () => {
  const h = harness(), value = dto();
  value.sessions[0] = session({appliedRevision: 0, phase: "waiting-game", reason: "waiting", canSelect: false, canMakeMain: false});
  assert.equal(h.accept(value), true); assert.equal(h.execute("roomAppearanceLive()"), true);
  assert.equal(h.execute("roomAppearanceValue().sessions[0].appliedRevision"), 0);
  assert.equal(h.execute("roomAppearancePhaseText(roomAppearanceValue().sessions[0])"), "Ожидаем готовности игры…");
  value.sessions[0] = session({appliedRevision: 0}); h.accept(value);
  assert.match(h.execute("roomAppearancePhaseText(roomAppearanceValue().sessions[0])"), /Ожидаем подтверждения скина/);
  value.sessions[0].appliedRevision = 1; assert.equal(h.accept(value), true);
  assert.equal(h.execute("roomAppearancePhaseText(roomAppearanceValue().sessions[0])"), "Игра подтвердила скин");
});

test("a mutation started before world close cannot restore the previous world's ready acknowledgement", async () => {
  const h = harness(), old = dto();
  const pending = h.execute('roomAppearanceRequest("roomAppearanceRefresh")');
  const current = dto(); current.sessions[0] = session({appliedRevision: 0, phase: "waiting-game", reason: "waiting", canSelect: false, canMakeMain: false});
  h.accept(current); h.requests[0].resolve(ack(old)); await pending;
  assert.equal(h.execute("roomAppearanceValue().sessions[0].phase"), "waiting-game");
  assert.equal(h.execute("roomAppearanceValue().sessions[0].appliedRevision"), 0);
  assert.equal(h.execute("roomAppearanceLive()"), false);
  assert.equal(h.accept(dto()), true); assert.equal(h.execute("roomAppearanceValue().sessions[0].appliedRevision"), 1);
});

test("old reads, hidden pages and expired leases cannot restore actionable controls", async () => {
  const h = harness(), before = h.execute("beginRoomAppearanceStateRequest()");
  const mutation = h.execute('roomAppearanceRequest("roomAppearanceRefresh")');
  h.requests[0].resolve(ack(dto())); await mutation;
  assert.equal(h.accept(dto(), before), false);
  h.clock += 5000; h.open(); assert.equal(h.form, null);
  h.context.document.hidden = true; await h.emit("visibilitychange");
  const hidden = h.execute("beginRoomAppearanceStateRequest()"); h.accept(dto(), hidden); assert.equal(h.execute("roomAppearanceLive()"), false);
  h.context.document.hidden = false; await h.emit("visibilitychange"); assert.equal(h.accept(dto(), hidden), false);
  h.accept(dto()); h.open(); assert.ok(h.form);
});

test("a slow refresh has no renewed lease at reply time", async () => {
  const h = harness(), pending = h.execute('roomAppearanceRequest("roomAppearanceRefresh")');
  h.clock += 5000; h.requests[0].resolve(ack(dto())); await pending;
  assert.equal(h.execute("roomAppearanceLive()"), false); h.open(); assert.equal(h.form, null);
});

test("late acknowledgement after navigation never closes a replacement dialog", async () => {
  const h = harness(), value = dto(); h.open(); h.form.fields.skin.value = SKIN;
  const pending = h.submit(); h.replace(); h.execute('navigationRequest++; view = "friends"');
  value.sessions[0] = session({revision: 2, source: "launcher", digest: DIGEST, model: "slim", skinId: SKIN});
  h.requests[0].resolve(ack(value)); await pending;
  assert.equal(h.dialog.open, true); assert.equal(h.notices.length, 0); assert.equal(h.execute("state.model"), "classic");
});

test("late mutation cannot overwrite a newer game choice observed while the request was pending", async () => {
  const h = harness(), value = dto(); h.open(); h.form.fields.skin.value = SKIN;
  const pending = h.submit();
  value.sessions[0] = session({revision: 3, appliedRevision: 3, source: "game", digest: OTHER}); h.accept(value);
  const stale = dto(); stale.sessions[0] = session({revision: 2, appliedRevision: 1, source: "launcher", digest: DIGEST, skinId: SKIN});
  h.requests[0].resolve(ack(stale)); await pending;
  assert.equal(h.execute("roomAppearanceValue().sessions[0].revision"), 3); assert.equal(h.form.submit.disabled, true);
  assert.equal(h.dialog.open, true);
});

test("invalid responses disable controls and retain a useful local error", async () => {
  const h = harness(); h.open(); const pending = h.submit();
  h.requests[0].resolve({...ack(dto()), privatePath: "/private"}); await pending;
  assert.equal(h.dialog.open, true); assert.equal(h.form.submit.disabled, true);
  assert.match(h.form.status.textContent, /Не удалось изменить/);
  assert.equal(h.execute("roomAppearanceLive()"), false);
});

test("all ten languages render the new panel and explicit scopes without translating user labels", () => {
  const value = dto(); value.wardrobe[0].name = '<img src=x onerror=alert(1)>';
  const h = harness(value); h.state.profiles[0].name = '<script>alert(1)</script>';
  for (const locale of ["ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar"]) {
    i18n.setLanguage(locale); const html = h.execute("roomAppearancePanel(false)");
    assert.match(html, /&lt;script&gt;/); assert.doesNotMatch(html, /<script>/);
    if (locale !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/u, locale);
    h.open(); assert.match(h.modals.at(-1).html, /&lt;img src=x onerror=alert\(1\)&gt;/);
    if (locale !== "ru") assert.doesNotMatch(h.modals.at(-1).html, /[А-Яа-яЁё]/u, locale);
    h.dialog.close();
    h.open("make-main"); if (locale !== "ru") assert.doesNotMatch(h.modals.at(-1).html, /[А-Яа-яЁё]/u, locale);
    h.dialog.close();
  }
  i18n.setLanguage("ru");
});
