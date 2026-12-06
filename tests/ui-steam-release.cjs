// Exercise the public release gate through the production UI controllers.
// Live browser layout and ordinary creation/import remain in the release smoke.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const i18n = require("../ui/i18n.js");

const blocked = {available: false, supported: false, installed: false, canEnable: false,
  canContinue: true, acknowledged: true, reason: "steamworks-release-blocked",
  productionReady: false, twoClientAcceptance: "NOT_RUN"};
const title = "Совместная игра через Steam готовится к выпуску";

function harness() {
  const requests = [], actions = [], modals = [], navigations = [], nodes = new Map();
  const dummy = {isConnected: true, open: true, hidden: false, textContent: "", disabled: false,
    addEventListener() {}, classList: {toggle() {}}, setAttribute() {}, querySelector() {return this;}};
  const context = {
    BlockHarborI18n: i18n,
    document: {hidden: false, querySelectorAll: () => [], querySelector: selector => nodes.get(selector) || dummy,
      addEventListener() {}, createElement() {throw new Error("Unexpected Steam confirmation dialog");}},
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
    recordNavigation: (destination, kind) => navigations.push({destination, kind}),
  };
  vm.createContext(context);
  for (const file of ["compatibility.js", "app.js"])
    vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", file), "utf8"), context);
  const run = source => vm.runInContext(source, context);
  run(`state = {active:'one', profiles:[{id:'one', name:'Fixture', version:'1.20.1', loader:'fabric'}],
    steam:${JSON.stringify(blocked)}, job:{busy:false}, preparingProfiles:[]};
    api = recordRequest;
    modal = recordModal;
    runJob = recordAction;
    navigateFresh = async destination => recordNavigation(destination, kind);`);
  return {run, context, nodes, requests, actions, modals, navigations,
    steam(value) {run(`state.steam = ${JSON.stringify(value)}`);}};
}

test("public Steam page stays unavailable even when stale legacy readiness flags say ready", () => {
  const h = harness();
  for (const steam of [{}, blocked, {...blocked, supported: true, installed: true, canEnable: true}]) {
    h.steam(steam);
    const html = h.run("friendsView()");
    assert.match(html, /Совместная игра через Steam готовится к выпуску/);
    assert.match(html, /пока недоступно/);
    assert.match(html, /data-act="checkSteam"/);
    assert.doesNotMatch(html, /e4steam|Public Servers|480|AppID|SDK|Пригласить друга|Shift \+ Tab|s-…-…\.steam/);
    assert.doesNotMatch(html, /data-act="(?:enableSteam|prepareSteam|repairSteamSettings|steamBuild)"/);
  }
  h.run("state.profiles = []; state.active = ''");
  assert.doesNotMatch(h.run("friendsView()"), /data-act="(?:checkSteam|openMods)"/);
});

test("blocked Steam and legacy guidance are translated in every bundled locale", () => {
  const h = harness();
  h.steam({...blocked, legacyStatus: {blocked: true, files: ["old-transport.jar"]}});
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const html = h.run("friendsView()");
      assert.ok(html.includes(i18n.text(title)), code);
      assert.ok(html.includes(i18n.text("Открыть моды")), code);
      assert.match(html, /old-transport\.jar/);
      if (code !== "ru") assert.doesNotMatch(html, /[А-Яа-яЁё]/, code);
    }
  } finally {i18n.setLanguage("ru");}
});

test("mod comparison preserves its code without reviving legacy readiness or repair instructions", async () => {
  const h = harness();
  h.context.reply = {profile: "Fixture", version: "1.20.1", loader: "fabric", loaderVersion: "",
    modCode: 'fixture<&"code', modCount: 2, ...blocked,
    ready: true, issues: ["host", "appid"], coreVersion: "e4steam 480",
    log: "Steamworks SDK AppID 480 ready", downloadProxy: true};
  await h.run("showSteamCheck()");
  assert.deepEqual(h.requests, ["/api/steam/check?id=one"]);
  const modal = h.modals.at(-1);
  assert.equal(modal.title, "Сравнение модов");
  assert.match(modal.body, /fixture&lt;&amp;&quot;code/);
  assert.match(modal.body, /data-act="copySteamCode"/);
  assert.match(modal.body, /пока недоступно/);
  assert.doesNotMatch(modal.body, /e4steam|480|SDK|AppID|repairSteamSettings|prepareSteam/);
});

test("retired Steam actions cannot submit jobs through stale UI controls", async () => {
  const h = harness();
  for (const action of ["enableSteam", "prepareSteam", "repairSteamSettings", "steamBuild"])
    await h.run(`dispatch(${JSON.stringify(action)})`);
  assert.deepEqual(h.actions, []);
  assert.deepEqual(h.requests, []);
  await h.run("dispatch('openSteam')");
  assert.equal(h.actions[0].action, "openSteam");
});

test("old component filenames are escaped and the recovery button opens the Mods tab", async () => {
  const h = harness();
  h.steam({...blocked, legacyStatus: {blocked: true, files: ['e4steam<&".jar']}});
  const html = h.run("friendsView()");
  assert.match(html, /e4steam&lt;&amp;&quot;\.jar/);
  assert.match(html, /data-act="openMods"/);
  h.run("kind = 'worlds'");
  await h.run("dispatch('openMods')");
  assert.deepEqual(h.navigations, [{destination: "addons", kind: "mods"}]);
  assert.deepEqual(h.actions, []);
});

test("an unreadable mods directory never claims that old Steam components were detected", () => {
  const h = harness();
  h.steam({...blocked, legacyStatus: {detected: false, blocked: true, files: [],
    reason: "legacy-check-unavailable", message: 'Access denied: mods<&"folder'}});
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      const html = h.run("friendsView()");
      assert.ok(html.includes(i18n.text("Не удалось проверить моды")), code);
      assert.ok(!html.includes(i18n.text("В сборке остались старые компоненты Steam")), code);
      assert.ok(!html.includes(i18n.text("Открой раздел «Моды» и отключи перечисленные файлы, чтобы запустить Minecraft. Они останутся в папке сборки.")), code);
      assert.match(html, /Access denied: mods&lt;&amp;&quot;folder/);
      assert.match(html, /data-act="openMods"/);
      assert.doesNotMatch(html, /<ul>/);
    }
  } finally {i18n.setLanguage("ru");}
});

test("global release block bypasses compatibility I/O and repeated no-Steam consent", async () => {
  const h = harness();
  for (const report of [null, {supported: false}, {unknown: true}, {supported: true}]) {
    h.context.report = report;
    const result = await h.run("confirmSteamCompatibility({id:'one'}, {report})");
    assert.equal(result.allowWithoutSteam, true);
  }
  assert.equal(await h.run("showSteamCompatibilityWarning({unknown:true}, [])"), true);
  assert.equal(await h.run("confirmSteamCompatibility({id:'one'}, {isCurrent: () => false})"), null);
  await h.run("dispatch('play')");
  assert.deepEqual(JSON.parse(JSON.stringify(h.actions)), [{action: "play", data: {id: "one", allowWithoutSteam: true}}]);
  assert.deepEqual(h.requests, []);
  assert.deepEqual(h.modals, []);
});

test("a compatibility response can introduce the release gate without opening a warning", async () => {
  const h = harness();
  h.steam({});
  h.context.reply = {...blocked, variants: [{version: "1.20.1", loader: "forge", supported: false}]};
  const result = await h.run("confirmSteamCompatibility({version:'1.20.1', loader:'forge'})");
  assert.equal(result.allowWithoutSteam, true);
  assert.deepEqual(h.requests, ["/api/steam/compatibility?version=1.20.1&loader=forge"]);
  assert.deepEqual(h.modals, []);
});

test("ordinary creation hides old Steam readiness notes without a compatibility request", async () => {
  const h = harness(), status = {hidden: false, textContent: "Old Steam readiness"};
  const form = {isConnected: true, querySelector: () => status};
  h.context.form = form;
  h.nodes.set("#newForm", form);
  h.run("newBuildForms.set(form, {})");
  await h.run("loadBuildSteamNote(form)");
  assert.equal(status.hidden, true);
  assert.equal(status.textContent, "");
  assert.deepEqual(h.requests, []);
});
