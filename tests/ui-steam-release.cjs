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
  const requests = [], actions = [], modals = [], dialogs = [], builds = [], nodes = new Map();
  const dummy = {isConnected: true, open: true, hidden: false, textContent: "", disabled: false,
    addEventListener() {}, classList: {toggle() {}}, setAttribute() {}, querySelector() {return this;}};
  let closes = 0;
  const context = {
    BlockHarborI18n: i18n,
    document: {hidden: false, querySelectorAll: () => [], querySelector: selector => nodes.get(selector) || dummy,
      addEventListener() {}, body: {append: dialog => dialogs.push(dialog)}, createElement(tag) {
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
  for (const file of ["compatibility.js", "app.js"])
    vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", file), "utf8"), context);
  const run = source => vm.runInContext(source, context);
  run(`state = {active:'one', profiles:[{id:'one', name:'Fixture', version:'1.20.1', loader:'fabric'}],
    steam:${JSON.stringify(supported)}, job:{busy:false}, preparingProfiles:[]};
    api = recordRequest; modal = recordModal; runJob = recordAction;
    closeDialog = recordClose; moveNotice = () => {}; createBox = recordBuild;`);
  return {run, context, nodes, requests, actions, modals, dialogs, builds, get closes() {return closes;},
    steam(value) {run(`state.steam = ${JSON.stringify(value)}`);}};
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
