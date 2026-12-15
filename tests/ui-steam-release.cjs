// Exercise the restored author-provided e4steam UI against pair-specific replies.
// These controller tests do not establish live two-PC Steam acceptance.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const i18n = require("../ui/i18n.js");

const flush = () => new Promise(resolve => setImmediate(resolve));
const supported = {supported: true, installed: true, canEnable: false, canContinue: true,
  acknowledged: true, coreVersion: "0.3.8", addonVersion: "0.1.0", twoClientAcceptance: "NOT_RUN"};
function deferred() {
  let resolve;
  const promise = new Promise(yes => {resolve = yes;});
  return {promise, resolve};
}

function harness() {
  const requests = [], actions = [], modals = [], dialogs = [], builds = [], nodes = new Map(), events = new Map();
  const dummy = {isConnected: true, open: true, hidden: false, textContent: "", disabled: false,
    addEventListener() {}, classList: {toggle() {}}, setAttribute() {}, querySelector() {return this;}};
  let closes = 0;
  const context = {
    BlockHarborI18n: i18n,
    document: {hidden: false, querySelectorAll: () => [], querySelector: selector => nodes.get(selector) || dummy,
      addEventListener(type, listener) {events.set(type, listener);}, body: {append: dialog => dialogs.push(dialog)}, createElement(tag) {
        assert.equal(tag, "dialog");
        const listeners = {};
        const button = () => ({focus() {}, addEventListener(type, callback) {this[type] = callback;}});
        const cancel = button(), accept = button();
        return {open: false, isConnected: true, innerHTML: "", cancel, accept,
          setAttribute() {}, addEventListener(type, callback) {listeners[type] = callback;},
          querySelectorAll: () => [cancel],
          querySelector: selector => selector.includes("data-steam-continue") ? accept : cancel,
          showModal() {this.open = true;}, close() {this.open = false; listeners.close?.();},
          remove() {this.isConnected = false;}};
      }},
    window: {addEventListener() {}, scrollTo() {}},
    location: {hash: "#fixture-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "fixture-token"}, history: {replaceState() {}},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    fetch: () => new Promise(() => {}), // Leave the startup refresh pending.
    recordRequest: async (url, options) => {
      if (url === "/api/action") {actions.push(JSON.parse(options.body)); return {};}
      requests.push(url);
      return context.reply;
    },
    recordModal: (title, body) => modals.push({title, body}),
    recordAction: (action, data) => {actions.push({action, data}); return {};},
    recordClose: () => {closes++;},
    recordBuild: loader => builds.push(loader),
  };
  vm.createContext(context);
  for (const file of ["room-capabilities.js", "compatibility.js", "app.js"])
    vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", file), "utf8"), context);
  const run = source => vm.runInContext(source, context);
  run(`state = {active:'one', profiles:[{id:'one', name:'Fixture', version:'1.20.1', loader:'fabric'}],
    steam:${JSON.stringify(supported)}, job:{busy:false}, preparingProfiles:[]};
    api = recordRequest; modal = recordModal; runJob = recordAction;
    closeDialog = recordClose; moveNotice = () => {}; createBox = recordBuild;`);
  return {run, context, nodes, events, requests, actions, modals, dialogs, builds, get closes() {return closes;},
    steam(value) {run(`state.steam = ${JSON.stringify(value)}`);}};
}

function manualTcpMatrix() {
  const features = ["transport", "worldDetection", "automaticJoin", "skinDisplay", "liveSkinChange", "voice"];
  const unavailable = reason => Object.fromEntries(features.map(name => [name, {status: "unavailable", reason}]));
  const tcp = unavailable("no-private-appearance");
  Object.assign(tcp, {transport: {status: "component", reason: "owned-tcp-component"},
    worldDetection: {status: "manual", reason: "confirm-lan-world"},
    automaticJoin: {status: "manual", reason: "manual-loopback-join"},
    voice: {status: "unavailable", reason: "tcp-no-udp"}});
  return {format: "BlockHarborRoomCapabilities/1", platform: "windows-x64", liveAcceptance: "NOT_RUN",
    selection: {version: "1.21.1", loader: "vanilla", loaderVersion: ""}, routes: [
      {id: "e4steam", family: "none", recipe: null, componentVersion: "", capabilities: unavailable("no-catalog-component")},
      {id: "room", family: "neoforge", recipe: "minecraft-1.21.1-neoforge-21.1.267", componentVersion: "", capabilities: unavailable("room-recipe-mismatch")},
      {id: "tcp", family: "vanilla", recipe: "minecraft-1.21.1-vanilla-tcp-v1", componentVersion: "", capabilities: tcp}
    ]};
}
function selectManualTcp(h) {
  h.run(`state.buildProfile = "development"; state.profiles[0].version = "1.21.1"; state.profiles[0].loader = "vanilla";
    state.roomCapabilities = ${JSON.stringify(manualTcpMatrix())};`);
  h.steam({supported: false, canEnable: false, reason: "vanilla"});
  h.context.reply = {id: "one", version: "1.21.1", loader: "vanilla", supported: false, acknowledged: false};
}

test("Friends describes the current pair, preparation and an unsupported build without claiming a live result", () => {
  const h = harness();
  for (const [steam, expected] of [
    [supported, "Компоненты Steam готовы в этой сборке."],
    [{...supported, installed: false}, "подготовит сетевые компоненты при следующем запуске"],
    [{supported: false, canEnable: true}, "доступна поддержка Steam со сборкой Fabric"],
    [{supported: false, canEnable: false}, "нет встроенной поддержки Steam"],
  ]) {
    h.steam(steam);
    const html = h.run("friendsView()");
    assert.ok(html.includes(expected), expected);
    assert.match(html, /Esc → Открыть для сети/);
    assert.match(html, /Для друзей Steam/);
    assert.match(html, /Пригласить друзей/);
    assert.match(html, /Shift \+ Tab/);
    assert.match(html, /После повторного открытия мира понадобится новый адрес/);
    assert.match(html, /data-act="openSteam"/);
    assert.match(html, /href="https:\/\/store\.steampowered\.com\/about\/"/);
    assert.doesNotMatch(html, /готовится к выпуску|Public Servers готовы|twoClientAcceptance|PASS|SDK|консол/);
  }
  h.run("state.profiles = []; state.active = ''");
  assert.match(h.run("friendsView()"), /создай сборку с поддержкой Steam/);
});

test("restored guidance is translated in all ten locales and user-provided names stay escaped", () => {
  const h = harness();
  h.run(`state.profiles[0].name = 'Fixture<&"';`);
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const html = h.run("friendsView()");
      assert.ok(html.includes(i18n.text("Компоненты Steam готовы в этой сборке.")), code);
      assert.ok(html.includes(i18n.text("Пригласить друга")), code);
      assert.ok(html.includes(i18n.text("Принять приглашение")), code);
      assert.match(html, /Fixture&lt;&amp;&quot;/);
      if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    }
  } finally {i18n.setLanguage("ru");}
});

test("Friends replaces legacy invitations only for the exact active Development Vanilla TCP selection", () => {
  const hint = "После запуска открой «Друзья → Vanilla через Steam» в лаунчере. Подготовь подключение и вручную введи выданный адрес в Minecraft: «Сетевая игра → Прямое подключение».";
  const h = harness(); selectManualTcp(h);
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const html = h.run("friendsView()");
      assert.ok(html.includes(h.run(`esc(bhAppText(${JSON.stringify(hint)}))`)), code);
      assert.doesNotMatch(html, /class="steam-steps"|class="panel friends-join"|s-…-…\.steam|Shift \+ Tab/, code);
      assert.match(html, /data-act="openSteam"/, code);
      if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    }
  } finally {i18n.setLanguage("ru");}
  const cases = [
    ["Stable build", "state.buildProfile = 'stable'"],
    ["no active profile", "state.active = 'missing'"],
    ["stale matrix after selection", "state.profiles.push({id:'two',name:'Other',version:'1.20.1',loader:'fabric'}); state.active = 'two'"],
    ["another version", "state.profiles[0].version = '1.21.2'"],
    ["another loader", "state.profiles[0].loader = 'fabric'"],
    ["unexpected loader pin", "state.profiles[0].loaderVersion = 'unexpected'"],
    ["missing matrix", "delete state.roomCapabilities"],
    ["missing decoder", "delete globalThis.RoomCapabilitiesUI"],
    ["invalid matrix", "state.roomCapabilities.ready = true"],
    ["matrix version mismatch", "state.roomCapabilities.selection.version = '1.21.2'"],
    ["unsupported platform", `state.roomCapabilities.platform = 'unsupported';
      for (const row of state.roomCapabilities.routes) for (const name of Object.keys(row.capabilities))
        row.capabilities[name] = {status:'unavailable', reason:'platform-unavailable'};`],
    ["component pending", `for (const name of ['transport','worldDetection','automaticJoin'])
      state.roomCapabilities.routes[2].capabilities[name] = {status:'unavailable', reason:'tcp-component-pending'};`],
  ];
  for (const [name, change] of cases) {
    const other = harness(); selectManualTcp(other); other.run(change);
    const html = other.run("friendsView()");
    assert.doesNotMatch(html, /После запуска открой «Друзья → Vanilla через Steam»/, name);
    assert.match(html, /Для друзей Steam/, name);
    assert.match(html, /Пригласить друзей/, name);
    assert.match(html, /s-…-…\.steam/, name);
  }
});

test("network check preserves the mod code and offers only repairs reported for a supported pair", async () => {
  const h = harness();
  h.context.reply = {profile: "Fixture", version: "1.20.1", loader: "fabric", loaderVersion: "",
    modCode: 'fixture<&"code', modCount: 2, ...supported, ready: false, issues: ["host", "appid"],
    log: 'Log<&"', configNote: 'Config<&"', downloadProxy: true};
  await h.run("showSteamCheck()");
  assert.deepEqual(h.requests, ["/api/steam/check?id=one"]);
  const modal = h.modals.at(-1);
  assert.equal(modal.title, "Проверка игры по сети");
  assert.match(modal.body, /e4steam 0\.3\.8 · Public Servers 0\.1\.0/);
  assert.match(modal.body, /fixture&lt;&amp;&quot;code/);
  assert.match(modal.body, /Log&lt;&amp;&quot;/);
  assert.match(modal.body, /Config&lt;&amp;&quot;/);
  for (const action of ["copySteamCode", "prepareSteam", "repairSteamSettings", "openSteam"])
    assert.ok(modal.body.includes(`data-act="${action}"`), action);
  assert.match(modal.body, /нужен 480/);
});

test("Retro reports only its installed core and unsupported pairs offer no prepare or repair mutation", async () => {
  const h = harness();
  h.context.reply = {profile: "Retro", version: "1.12.2", loader: "forge", ...supported,
    coreVersion: "0.3.2", addonVersion: "", ready: true, issues: [], log: "", modNote: ""};
  await h.run("showSteamCheck()");
  assert.match(h.modals.at(-1).body, /Установлены · e4steam 0\.3\.2/);
  assert.doesNotMatch(h.modals.at(-1).body, /Public Servers|data-act="(?:prepareSteam|repairSteamSettings)"/);
  h.context.reply = {...h.context.reply, supported: false, ready: false, issues: []};
  await h.run("showSteamCheck()");
  assert.match(h.modals.at(-1).body, /нет встроенного комплекта/);
  assert.doesNotMatch(h.modals.at(-1).body, /e4steam 0\.3\.2|data-act="(?:prepareSteam|repairSteamSettings)"/);
});

test("a late check cannot replace another build's dialog", async () => {
  const h = harness(), pending = deferred();
  h.context.reply = pending.promise;
  const check = h.run("showSteamCheck()");
  h.run("state.active = 'another'");
  pending.resolve({});
  await check;
  assert.equal(h.modals.length, 1);
  assert.match(h.modals[0].body, /steamCheckWaiting/);
});

test("restored explicit actions submit the selected build and preparation closes its dialog", async () => {
  const h = harness();
  for (const action of ["enableSteam", "prepareSteam", "repairSteamSettings"])
    await h.run(`dispatch(${JSON.stringify(action)})`);
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [
    {action: "enableSteam", data: {id: "one"}},
    {action: "prepareSteam", data: {id: "one"}},
    {action: "repairSteamSettings", data: {id: "one"}},
  ]);
  assert.equal(h.closes, 2);
  await h.run("dispatch('openSteam')");
  assert.equal(h.actions.at(-1).action, "openSteam");
  const name = {value: ""}; h.nodes.set("#buildName", name);
  await h.run("dispatch('steamBuild')");
  assert.deepEqual(h.builds, ["forge"]);
  assert.equal(name.value, "Мир Steam");
});

test("Play checks the selected build and uses its supported result without a warning", async () => {
  const h = harness();
  h.steam({reason: "steamworks-release-blocked"}); // Old state cannot bypass a current pair lookup.
  h.context.reply = {supported: true, acknowledged: false};
  await h.run("dispatch('play')");
  assert.deepEqual(h.requests, ["/api/steam/compatibility?id=one"]);
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [{action: "play", data: {id: "one", allowWithoutSteam: false}}]);
  assert.equal(h.dialogs.length, 0);
});

test("exact Development Vanilla Play explains the separate manual TCP route and preserves e4steam consent", async () => {
  const h = harness(); selectManualTcp(h);
  const pending = h.run("dispatch('play')");
  await flush();
  assert.deepEqual(h.requests, ["/api/steam/compatibility?id=one"]);
  const dialog = h.dialogs[0];
  assert.match(dialog.innerHTML, /Друзья → Vanilla через Steam/);
  assert.match(dialog.innerHTML, /Сетевая игра → Прямое подключение/);
  assert.match(dialog.innerHTML, /вручную/);
  assert.match(dialog.innerHTML, /data-steam-continue>Продолжить<\/button>/);
  assert.doesNotMatch(dialog.innerHTML, /Продолжить без Steam|нет совместимого встроенного подключения|Игра без подключения через Steam/);
  assert.equal(h.actions.length, 0, "The presentation must not accept the e4steam fallback on its own");
  dialog.accept.click(); await pending;
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [{action: "play", data: {id: "one", allowWithoutSteam: true}}]);
  assert.equal(h.run("state.steam.supported"), false);
  assert.equal(h.run("state.roomCapabilities.liveAcceptance"), "NOT_RUN");
});

test("manual TCP guidance needs an exact current profile, Development build and strict Windows matrix", async () => {
  const cases = [
    ["stable", h => h.run("state.buildProfile = 'stable'")],
    ["missing matrix", h => h.run("delete state.roomCapabilities")],
    ["missing decoder", h => h.run("delete globalThis.RoomCapabilitiesUI")],
    ["extra matrix field", h => h.run("state.roomCapabilities.ready = true")],
    ["stronger matrix claim", h => h.run("state.roomCapabilities.liveAcceptance = 'PASS'")],
    ["different matrix version", h => h.run("state.roomCapabilities.selection.version = '1.21.2'")],
    ["different matrix loader", h => h.run("state.roomCapabilities.selection.loader = 'fabric'")],
    ["unsupported platform", h => h.run(`state.roomCapabilities.platform = 'unsupported';
      for (const row of state.roomCapabilities.routes) for (const name of Object.keys(row.capabilities))
        row.capabilities[name] = {status:'unavailable', reason:'platform-unavailable'};`)],
    ["component pending", h => h.run(`for (const name of ['transport','worldDetection','automaticJoin'])
      state.roomCapabilities.routes[2].capabilities[name] = {status:'unavailable', reason:'tcp-component-pending'};`)],
    ["different profile version", h => {h.run("state.profiles[0].version = '1.21.2'"); h.context.reply.version = "1.21.2";}],
    ["different profile loader", h => {h.run("state.profiles[0].loader = 'fabric'"); h.context.reply.loader = "fabric";}],
    ["different requested profile", h => {h.run("state.profiles.push({id:'two', version:'1.21.1', loader:'vanilla'})"); h.context.reply.id = "two";},
      "startPlayRequest('two', {isCurrent: () => true})"],
    ["different response profile", h => h.context.reply.id = "another"],
    ["different response version", h => h.context.reply.version = "1.21.2"],
    ["unknown response", h => h.context.reply.unknown = true],
  ];
  for (const [name, change, request = "dispatch('play')"] of cases) {
    const h = harness(); selectManualTcp(h); change(h);
    const pending = h.run(request); await flush();
    assert.equal(h.dialogs.length, 1, name);
    assert.match(h.dialogs[0].innerHTML, /Продолжить без Steam/, name);
    assert.doesNotMatch(h.dialogs[0].innerHTML, /После запуска открой «Друзья/, name);
    h.dialogs[0].cancel.click(); await pending;
    assert.deepEqual(h.actions, [], name);
  }
});

test("stable candidate uses the explicit backend capability while preserving the manual consent flow", async () => {
  const h = harness(); selectManualTcp(h);
  h.run(`state.buildProfile = 'stable'; state.roomFeaturesEnabled = true;
    state.runSnapshots = {phase:'M1a'}; state.roomExchange = null; state.roomJoin = null; state.roomAppearance = null;`);
  assert.deepEqual(Array.from(h.run("[hasRoomFeatures(), hasRunSnapshots(), hasRoomExchange(), hasRoomJoin(), hasRoomAppearance()]")),
    [true, true, true, true, true]);
  assert.match(h.run("friendsView()"), /После запуска открой «Друзья → Vanilla через Steam»/);
  assert.doesNotMatch(h.run("friendsView()"), /class="steam-steps"|class="panel friends-join"/);
  const pending = h.run("dispatch('play')"); await flush();
  assert.match(h.dialogs[0].innerHTML, /Сетевая игра → Прямое подключение/);
  assert.equal(h.actions.length, 0);
  h.dialogs[0].accept.click(); await pending;
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [{action:"play", data:{id:"one", allowWithoutSteam:true}}]);
  assert.equal(h.run("state.buildProfile"), "stable");
  assert.equal(h.run("state.roomCapabilities.liveAcceptance"), "NOT_RUN");
});

test("only exact true enables room panels and explicit denial overrides old Development fixtures", async () => {
  for (const profile of ["stable", "development"]) {
    for (const value of ["false", "null", "'true'", "1", "{}", "[]", "undefined"]) {
      const h = harness(); selectManualTcp(h);
      h.run(`state.buildProfile = ${JSON.stringify(profile)}; state.roomFeaturesEnabled = ${value};
        state.runSnapshots = {phase:'M1a'}; state.roomExchange = null; state.roomJoin = null; state.roomAppearance = null;`);
      assert.deepEqual(Array.from(h.run("[hasRoomFeatures(), hasRunSnapshots(), hasRoomExchange(), hasRoomJoin(), hasRoomAppearance()]")),
        [false, false, false, false, false], profile + "/" + value);
      const html = h.run("friendsView()");
      assert.doesNotMatch(html, /data-room-tcp-root|После запуска открой «Друзья → Vanilla через Steam»/);
      assert.match(html, /class="steam-steps"/);
      const pending = h.run("dispatch('play')"); await flush();
      assert.match(h.dialogs[0].innerHTML, /Продолжить без Steam/);
      h.dialogs[0].cancel.click(); await pending;
      assert.deepEqual(h.actions, []);
    }
  }
  const legacy = harness(); selectManualTcp(legacy);
  assert.equal(legacy.run("hasRoomFeatures()"), true);
  legacy.run("state.buildProfile = 'stable'");
  assert.equal(legacy.run("hasRoomFeatures()"), false);
});

test("a revoked backend capability invalidates TCP cache and cannot dispatch a retained button", async () => {
  const h = harness(), calls = [];
  h.context.RoomTcpUI = {
    accept: () => calls.push("accept"), invalidate: () => calls.push("invalidate"), handle: () => calls.push("handle"),
    render: () => '<section data-tcp-fixture>TCP fixture</section>',
  };
  h.run("state.buildProfile = 'stable'; state.roomFeaturesEnabled = true; acceptRoomTcpState({}, {})");
  const control = {dataset:{tcpAction:"refresh"}, disabled:false};
  await h.events.get("click")({target:{closest:() => control}});
  assert.match(h.run("friendsView()"), /data-tcp-fixture/);
  h.run("state.roomFeaturesEnabled = false; acceptRoomTcpState({}, {})");
  await h.events.get("click")({target:{closest:() => control}});
  assert.doesNotMatch(h.run("friendsView()"), /data-tcp-fixture|data-room-tcp-root/);
  assert.deepEqual(calls, ["accept", "handle", "invalidate"]);
});

test("install, import and default compatibility callers keep the ordinary unsupported warning", async () => {
  const requests = [
    "confirmSteamCompatibility({id:'one'})",
    "confirmSteamCompatibility({version:'1.21.1', loader:'vanilla'}, {manualTcp:true})",
    "confirmSteamCompatibility({id:'one'}, {report:{id:'one', supported:false, variants:[{version:'1.21.1', loader:'vanilla', supported:false}]}, manualTcp:true})",
  ];
  for (const request of requests) {
    const h = harness(); selectManualTcp(h);
    const pending = h.run(request); await flush();
    assert.match(h.dialogs[0].innerHTML, /Продолжить без Steam/);
    h.dialogs[0].accept.click();
    assert.equal((await pending).allowWithoutSteam, true);
    assert.deepEqual(h.actions, []);
  }
});

test("manual Vanilla launch guidance is translated in every locale without a ready-address or game-entry claim", async () => {
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const h = harness(); selectManualTcp(h);
      const pending = h.run("dispatch('play')"); await flush();
      const html = h.dialogs[0].innerHTML;
      assert.ok(html.includes(i18n.text("Vanilla через Steam")), code);
      assert.ok(html.includes(i18n.text("Продолжить")), code);
      assert.doesNotMatch(html, /Адрес готов|PASS|gameJoined|twoClientAcceptance/, code);
      if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
      h.dialogs[0].cancel.click(); await pending;
      assert.deepEqual(h.actions, []);
    }
  } finally {i18n.setLanguage("ru");}
});

test("an unsupported pair requires explicit consent once and carries the exact accepted pair", async () => {
  const h = harness();
  h.context.reply = {supported: false, acknowledged: false, version: "1.20.1", loader: "quilt"};
  const pending = h.run("confirmSteamCompatibility({version:'1.20.1', loader:'quilt'})");
  await flush();
  assert.equal(h.dialogs.length, 1);
  assert.match(h.dialogs[0].innerHTML, /Продолжить без Steam/);
  h.dialogs[0].accept.click();
  const result = await pending;
  assert.equal(result.allowWithoutSteam, true);
  assert.deepEqual([...result.acceptedPairs], ['["1.20.1","quilt"]']);
  h.context.accepted = result.acceptedPairs;
  await h.run("confirmSteamCompatibility({version:'1.20.1', loader:'quilt'}, {acceptedPairs:accepted})");
  assert.equal(h.dialogs.length, 1, "Accepted pair prompted a second time");
  assert.equal(h.dialogs[0].isConnected, false);
});

test("canceling unsupported Play never starts a job, and stale views make no lookup", async () => {
  const h = harness();
  h.context.reply = {supported: false, acknowledged: false, version: "1.20.1", loader: "quilt"};
  const pending = h.run("dispatch('play')");
  await flush();
  h.dialogs[0].cancel.click();
  await pending;
  assert.deepEqual(h.actions, []);
  const requests = h.requests.length;
  assert.equal(await h.run("confirmSteamCompatibility({id:'one'}, {isCurrent: () => false})"), null);
  assert.equal(h.requests.length, requests);
});

test("creation shows the selected pair's inline status and ignores a late reply for a previous loader", async () => {
  const h = harness(), pending = deferred();
  const fields = {"#buildSteamStatus": {hidden: true, textContent: ""}, "#version": {value: "1.20.1"}, "#loader": {value: "fabric"}};
  const form = {isConnected: true, querySelector: selector => fields[selector]};
  h.context.form = form; h.nodes.set("#newForm", form);
  h.run("newBuildForms.set(form, {})");
  h.context.reply = pending.promise;
  const first = h.run("loadBuildSteamNote(form)");
  assert.equal(fields["#buildSteamStatus"].hidden, false);
  fields["#loader"].value = "quilt";
  h.context.reply = {supported: false};
  await h.run("loadBuildSteamNote(form)");
  pending.resolve({supported: true});
  await first;
  assert.match(fields["#buildSteamStatus"].textContent, /для этой версии недоступно/);
  fields["#loader"].value = "fabric";
  h.context.reply = {supported: true};
  await h.run("loadBuildSteamNote(form)");
  assert.match(fields["#buildSteamStatus"].textContent, /подготовлено автоматически/);
  assert.deepEqual(h.requests, ["/api/steam/compatibility?version=1.20.1&loader=fabric",
    "/api/steam/compatibility?version=1.20.1&loader=quilt", "/api/steam/compatibility?version=1.20.1&loader=fabric"]);
  assert.deepEqual(h.dialogs, []);
});
