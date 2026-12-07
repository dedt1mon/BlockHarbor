// Exercise the real shared click dispatcher as well as the uninstall action.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const settle = () => new Promise(setImmediate);

function element(dataset = {}) {
  const attributes = new Map();
  return {dataset, disabled: false, hidden: true, isConnected: true, textContent: "",
    addEventListener() {}, closest() {return this;}, classList: {toggle() {}},
    setAttribute(name, value) {attributes.set(name, value);},
    getAttribute(name) {return attributes.get(name) ?? null;},
    removeAttribute(name) {attributes.delete(name);}};
}
function harness(available = true) {
  const listeners = new Map(), actions = [], button = element({act: "uninstallLauncher"}), status = element(), dummy = element();
  const context = {
    document: {hidden: false, querySelectorAll: () => [],
      querySelector(selector) {return selector === '[data-act="uninstallLauncher"]' ? button : selector === "#uninstallStatus" ? status : dummy;},
      addEventListener(type, callback) {if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(callback);}},
    window: {addEventListener() {}, scrollTo() {}},
    location: {hash: "#test-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "test-token"}, history: {replaceState() {}},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    fetch(url, options) {
      assert.equal(options.headers.Authorization, "Bearer test-token");
      if (url === "/api/state") return new Promise(() => {});
      assert.equal(url, "/api/action");
      return new Promise(resolve => actions.push({data: JSON.parse(options.body),
        reply(data, ok = true) {resolve({ok, json: async () => data});}}));
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8"), context);
  const run = code => vm.runInContext(code, context);
  run(`state = {uninstall: {available: ${available}}};`);
  return {button, status, actions, run, context,
    click() {return Promise.all(listeners.get("click").map(callback => callback({target: button})));}};
}

test("shared click dispatch launches the uninstaller once and keeps its button disabled during handoff", async () => {
  const h = harness();
  const click = h.click();
  await settle();
  assert.equal(h.actions.length, 1, "The shared disabled state suppressed the uninstall request");
  assert.deepEqual(h.actions[0].data, {action: "uninstallLauncher"});
  assert.equal(h.button.disabled, true);
  assert.equal(h.button.getAttribute("aria-busy"), "true");
  await h.click();
  await h.run("dispatch('uninstallLauncher')");
  assert.equal(h.actions.length, 1, "A pending handoff was submitted twice");
  h.actions[0].reply({ok: true, closing: true, message: "Открываем мастер удаления…"});
  await click;
  assert.equal(h.context.window.BlockHarborClosing, true);
  assert.equal(h.button.disabled, true, "The shared finally reopened the handoff button");
  assert.equal(h.status.hidden, false);
  assert.equal(h.status.textContent, "Открываем мастер удаления…");
  await h.click();
  assert.equal(h.actions.length, 1);
});

test("a failed uninstall handoff stays in the app and permits a deliberate retry", async () => {
  const h = harness();
  const failed = h.click();
  await settle();
  assert.equal(h.actions.length, 1);
  h.actions[0].reply({error: "Закрой Minecraft перед удалением."}, false);
  await failed;
  assert.notEqual(h.context.window.BlockHarborClosing, true);
  assert.equal(h.button.disabled, false);
  assert.equal(h.button.getAttribute("aria-busy"), null);
  assert.equal(h.status.hidden, false);
  assert.equal(h.status.textContent, "Закрой Minecraft перед удалением.");
  const retried = h.click();
  await settle();
  assert.equal(h.actions.length, 2);
  h.actions[1].reply({ok: true, closing: true});
  await retried;
  assert.equal(h.context.window.BlockHarborClosing, true);
  assert.equal(h.button.disabled, true);
});

test("an unavailable uninstaller never submits a handoff even through a stale enabled button", async () => {
  const h = harness(false);
  await h.click();
  assert.equal(h.actions.length, 0);
  assert.notEqual(h.context.window.BlockHarborClosing, true);
  assert.equal(h.status.hidden, true);
});

test("uninstall waits for language, settings, appearance and character saves before handoff", async () => {
  const h = harness();
  let completeLanguage, completeSettings, completeAppearance, completeProfile;
  h.context.window.LanguageUI = {flushPending: () => new Promise(resolve => { completeLanguage=resolve; })};
  h.context.window.SettingsUI = {flushSettings: () => new Promise(resolve => { completeSettings=resolve; })};
  h.context.window.ExperienceUI = {flushPreferences: () => new Promise(resolve => { completeAppearance=resolve; })};
  h.context.window.ProfileUI = {flushProfile: () => new Promise(resolve => { completeProfile=resolve; })};
  const click=h.click();
  await settle();assert.equal(h.actions.length,0);
  completeLanguage();await settle();assert.equal(h.actions.length,0);
  completeSettings();await settle();assert.equal(h.actions.length,0);
  completeAppearance();await settle();assert.equal(h.actions.length,0);
  completeProfile();await settle();assert.equal(h.actions.length,1);
  h.actions[0].reply({ok:true,closing:true});await click;

  const failure=harness();
  failure.context.window.SettingsUI = {async flushSettings() { throw Error("Settings could not be saved"); }};
  await failure.click();
  assert.equal(failure.actions.length,0);
  assert.equal(failure.button.disabled,false);
  assert.equal(failure.status.textContent,"Settings could not be saved");
});
