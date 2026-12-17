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

test("manual pairing is available on Mods and Build errors only for supported Development builds", () => {
  const h = harness();
  h.run('state.contents={mods:[],shaderpacks:[],resourcepacks:[]}; state.buildProfile="development"');
  assert.doesNotMatch(h.run("addons()"), /friendPreflight/);
  h.steam({...supported, preflight:true});
  assert.match(h.run("addons()"), /data-act="friendPreflight".*Сверить моды/);
  assert.match(h.run('kind="errors"; addons()'), /data-act="friendPreflight".*Доустановить моды/);
  for (const tab of ["resourcepacks", "shaderpacks", "worlds"])
    assert.doesNotMatch(h.run(`kind="${tab}"; addons()`), /friendPreflight/);
  assert.doesNotMatch(h.run('kind="mods"; state.buildProfile="stable"; addons()'), /friendPreflight/);
});

function exchangeHarness() {
  const h = harness(), dialog = {open: false};
  function node(selector) {
    if (!h.nodes.has(selector)) h.nodes.set(selector, {
      value:"", isConnected:true, querySelector:node, focus(){},
      addEventListener(name, handler) {this[name] = handler;},
    });
    return h.nodes.get(selector);
  }
  const d=node("#dialog");
  node("#modExchange");
  Object.assign(d,dialog,{removeEventListener() {}});
  h.run(`state.buildProfile="development"; state.steam.preflight=true; view="addons";
    modal=()=>{$("#dialog").open=true;};
    closeDialog=()=>{$("#dialog").open=false; $("#dialog").close();};
    let acceptPair;
    runJob=(action,data,options)=>{recordAction(action,data);acceptPair=options.accepted;};
    showModExchange();`);
  return {h,node,accept:()=>h.run('acceptPair({job:"abcdef1234"})')};
}

test("one-time codes remain bound to the active job and disappear on pairing", async () => {
  const {h,node,accept}=exchangeHarness();
  await node('[type="button"]').click();
  await node('[type="button"]').click();
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [{action:"friendPreflight",data:{id:"one",code:""}}]);
  accept();
  h.run(`const pair = {id:"abcdef1234",kind:"friend-preflight",profileId:"one",busy:true,cancellable:true,
    friendCode:"ABCD-EFGH-2345-6789"}; observeModExchange(pair)`);
  assert.equal(node("#myFriendCode").value,"ABCD-EFGH-2345-6789");
  assert.equal(node("[data-pairing]").hidden,false);
  h.run("observeModExchange({...pair,friendCode:null})");
  assert.equal(node("#myFriendCode").value,"");
  assert.equal(node("[data-pairing]").hidden,true);
  h.run('observeModExchange({...pair,id:"newer"})');
  assert.equal(node("#myFriendCode").value,"");
  assert.equal(node("form").hidden,false);
  h.run("closeDialog()");
  assert.equal(h.actions.length,1,"closing an old panel cannot cancel a replacement operation");
});

test("guest cannot submit an empty or malformed code and closing cancels even a late acceptance", async () => {
  const {h,node,accept}=exchangeHarness();
  const submit = value => {
    node("input").value=value;
    node("input").input();
    node("form").submit({preventDefault(){}});
  };
  for (const code of ["", "<b>abc</b>", "1234-5678-9ABC-def", "12345678-1234-5678", "а234567812345678"]) {
    submit(code);
    assert.equal(h.actions.length,0);
    assert.equal(node('[type="submit"]').disabled,true);
  }
  submit("  abcd1234efgh5678 ");
  assert.equal(h.actions[0].data.code,"ABCD-1234-EFGH-5678");
  h.run("closeDialog()");
  await accept();
  assert.deepEqual(h.actions[1],{action:"cancelFriendPreflight",job:"abcdef1234"});
});
function selectManualTcp(h) {
  h.run(`state.buildProfile = "development"; state.profiles[0].version = "1.21.1"; state.profiles[0].loader = "vanilla";
    state.roomCapabilities = ${JSON.stringify(manualTcpMatrix())};`);
  h.steam({supported: false, canEnable: false, reason: "vanilla"});
  h.context.reply = {id: "one", version: "1.21.1", loader: "vanilla", supported: false, acknowledged: false};
}

test("Friends keeps Steam access without per-profile, exchange or diagnostic panels", () => {
  const h = harness();
  for (const steam of [supported, {...supported, installed:false}, {supported:false,canEnable:true}, {supported:false}]) {
    h.steam(steam);
    const html = h.run("friendsView()");
    assert.match(html, /data-act="openSteam"/);
    assert.doesNotMatch(html, /steam-steps|friends-join|SDK|data-room-appearance-root|data-room-exchange-root|run-snapshots|room-capabilities|<select/);
  }
  h.run("state.profiles = []; state.active = ''");
  assert.match(h.run("friendsView()"), /data-act="openSteam"/);
});

test("Friends keeps its heading in all locales and omits the profile name", () => {
  const h = harness();
  h.run(`state.profiles[0].name = 'Fixture<&"';`);
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const html = h.run("friendsView()");
      assert.ok(html.includes(h.run('esc(bhAppText("Миры друзей"))')),code);
      assert.ok(html.includes(h.run('esc(bhAppText("Открыть Steam"))')),code);
      assert.doesNotMatch(html, /Fixture|<select/);
    }
  } finally {i18n.setLanguage("ru");}
});

test("Development Vanilla uses contextual invitations instead of a separate TCP panel", () => {
  const h = harness(); selectManualTcp(h);
  for (const change of ["","state.profiles[0].loader='fabric'", "state.active='missing'", "delete state.roomCapabilities"]) {
    if(change) h.run(change);
    const html=h.run("friendsView()");
    assert.match(html,/data-act="openSteam"/);
    assert.doesNotMatch(html,/Vanilla через Steam|steam-steps|Shift \+ Tab|<select|Компоненты Steam/);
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
  assert.match(dialog.innerHTML, /После запуска открой «Друзья»/);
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
  assert.match(h.run("friendsView()"), /data-room-tcp-root/);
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
      assert.doesNotMatch(html, /class="steam-steps"/);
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
      assert.ok(html.includes(i18n.text("Миры друзей")), code);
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
  assert.equal(fields["#buildSteamStatus"].hidden, true);
  fields["#loader"].value = "quilt";
  h.context.reply = {supported: false};
  await h.run("loadBuildSteamNote(form)");
  pending.resolve({supported: true});
  await first;
  assert.match(fields["#buildSteamStatus"].textContent, /пока не реализовано/);
  assert.equal(fields["#buildSteamStatus"].hidden, false);
  fields["#loader"].value = "fabric";
  h.context.reply = {supported: true};
  await h.run("loadBuildSteamNote(form)");
  assert.equal(fields["#buildSteamStatus"].hidden, true);
  assert.equal(fields["#buildSteamStatus"].textContent, "");
  assert.deepEqual(h.requests, ["/api/steam/compatibility?version=1.20.1&loader=fabric",
    "/api/steam/compatibility?version=1.20.1&loader=quilt", "/api/steam/compatibility?version=1.20.1&loader=fabric"]);
  assert.deepEqual(h.dialogs, []);
});

test("snapshot, alpha and beta skip the Steam lookup and invalidate stale release warnings", async () => {
  const h = harness(), pending = deferred();
  const status = {hidden: true, textContent: ""}, version = {value: "1.20.1"};
  const fields = {"#buildSteamStatus": status, "#version": version, "#loader": {value: "vanilla"}};
  const form = {isConnected: true, querySelector: selector => fields[selector]};
  h.context.form = form; h.nodes.set("#newForm", form);
  h.run(`newBuildForms.set(form, {allVersions: [
    {id:"1.20.1",type:"release"}, {id:"25w16a",type:"snapshot"},
    {id:"b1.7.3",type:"old_beta"}, {id:"a1.2.6",type:"old_alpha"}
  ]})`);
  h.context.reply = pending.promise;
  const first = h.run("loadBuildSteamNote(form)");
  for (const id of ["25w16a", "b1.7.3", "a1.2.6"]) {
    version.value = id;
    await h.run("loadBuildSteamNote(form)");
    assert.equal(status.hidden, true);
  }
  pending.resolve({supported: false});
  await first;
  assert.equal(status.textContent, "");
  assert.deepEqual(h.requests, ["/api/steam/compatibility?version=1.20.1&loader=vanilla"]);
  version.value = "1.20.1";
  h.context.reply = {supported: false};
  await h.run("loadBuildSteamNote(form)");
  assert.equal(status.hidden, false);
  assert.equal(h.requests.length, 2);
});

test("new builds list releases first, then snapshots and legacy versions, retaining order and selection", () => {
  const h = harness();
  const html = h.run(`buildVersionOptions(["1.21", "1.20.1"], [
    {id: "25w16a", type: "snapshot"}, {id: "1.21", type: "release"},
    {id: "b1.7.3", type: "old_beta"}, {id: "25w15a", type: "snapshot"},
    {id: "1.20.6", type: "release"}, {id: "a1.2.6", type: "old_alpha"}
  ], "25w16a")`);
  assert.deepEqual([...html.matchAll(/<option value="([^"]+)"/g)].map(m => m[1]),
    ["1.21", "1.20.6", "1.20.1", "25w16a", "25w15a", "b1.7.3", "a1.2.6"]);
  assert.match(html, /value="25w16a"[^>]* selected>25w16a · Снапшот</);
  assert.match(html, /value="1.20.1"[^>]*>1\.20\.1 · Релиз</);
  assert.equal(html.match(/ selected>/g).length, 1);
  assert.doesNotMatch(html, /optgroup/);
});

test("only the explicit local 1.8 guest button requests a separate patch client", async () => {
  const h = harness();
  h.run(`Object.assign(state, {buildProfile:"development", mode:"local", roomFeaturesEnabled:false});
    Object.assign(state.profiles[0], {version:"1.8",loader:"vanilla"});`);
  h.steam({supported:true, vanilla18Guest:true});
  h.context.reply = {supported:true};
  assert.match(h.run("playControls()"), /data-act="vanilla18Guest"/);
  await h.run("dispatch('vanilla18Guest')");
  await h.run("dispatch('play')");
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [
    {action:"play",data:{id:"one",allowWithoutSteam:false,vanilla18Guest:true}},
    {action:"play",data:{id:"one",allowWithoutSteam:false}},
  ]);
  for (const change of ["state.mode='direct'", "state.mode='prism'", "state.buildProfile='stable'",
      "state.steam.vanilla18Guest=false", "state.profiles[0].loader='forge'", "state.profiles[0].version='1.16.2'"]) {
    h.run("Object.assign(state, {mode:'local',buildProfile:'development'}); state.steam.vanilla18Guest=true;" +
      "Object.assign(state.profiles[0], {version:'1.8',loader:'vanilla'});" + change);
    assert.doesNotMatch(h.run("playControls()"),/data-act="vanilla18Guest"/);
    await h.run("dispatch('vanilla18Guest')");
    assert.equal(h.actions.length,2);
  }
});
