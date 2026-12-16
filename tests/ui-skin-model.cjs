// The backend classifies pixels once, when the file is selected. Check that
// profile and wardrobe saves retain the correct shape across async boundaries.
const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const read = name => fs.readFileSync(path.join(__dirname, "../ui", name), "utf8");
const app = read("app.js");
const api = app.slice(app.indexOf("async function api("), app.indexOf("const act ="));
const profile = app.slice(app.indexOf("let profileDraft ="), app.indexOf("function validatePlayerName("));
const next = () => new Promise(resolve => setImmediate(resolve));
const file = () => ({name: "skin.png", size: 512});

function launcher(model = "classic") {
  const calls = [], events = {};
  const selector = {id: "skinModel", value: model};
  const context = vm.createContext({
    window: {AppearanceColors: require("../ui/appearance.js")},
    document: {getElementById: id => id === "skinModel" ? selector : null,
      addEventListener(type, fn) {events[type] = fn;}},
    fetch(path, options) {
      return new Promise((resolve, reject) => {
        calls.push({url: path, options, params: Object.fromEntries(new URLSearchParams(path.split("?")[1])), resolve, reject});
      });
    },
    view: "profile", key: "test", state: {model}, appliedAppSequence: 0, appRequestSequence: 0,
    render() {}, bhAppText: value => value, $: id => id === "#skinModel" ? selector : null,
    AbortController, URLSearchParams, setTimeout, clearTimeout,
  });
  vm.runInContext([api, profile, read("profile-autosave.js")].join("\n"), context);
  const ui = context.window.ProfileUI;
  ui.mount();
  return {
    calls, selector, ui, context,
    select(value) {selector.value = value; events.change({target: selector});},
    validate(index, inferred) {
      const call = calls[index];
      assert.match(call.url, /^\/api\/skin-preview\?/);
      call.resolve({ok: true, headers: {get(name) {
        assert.equal(name, "X-BlockHarbor-Skin-Model");
        return inferred;
      }}, blob: async () => ({})});
    },
    async written(index, model, png = null) {
      const call = calls[index];
      assert.match(call.url, /^\/api\/profile\?/);
      assert.equal(call.options.body, png);
      assert.equal(call.params.model, model);
      if (png) assert.equal(call.options.keepalive, false);
      call.resolve({ok: true, json: async () => ({ok: true, profile: {model, skin: true},
        profileRevision: Number(call.params.profileRevision)})});
      await next();
    },
  };
}

for (const [initial, detected, expected] of [
  ["classic", "slim", "slim"], ["slim", "classic", "classic"],
  ["slim", null, "slim"], ["classic", "invalid", "classic"],
]) {
  test(`initial ${initial}, detected ${detected}, save file and ${expected} together`, async () => {
    const h = launcher(initial), png = file(), pending = h.ui.pickFile(png);
    h.validate(0, detected);
    await pending;
    assert.equal(h.selector.value, expected);
    await h.written(1, expected, png);
    await h.ui.flushProfile();
    assert.equal(h.context.state.model, expected);
    assert.equal(h.calls.length, 2);
  });
}

test("manual change after import is retained and a new import can infer again", async () => {
  const h = launcher(), first = file(), second = file();
  const pending = h.ui.pickFile(first);
  h.validate(0, "slim");
  await pending;
  await h.written(1, "slim", first);
  h.select("classic");
  await h.written(2, "classic");
  await h.ui.flushProfile();
  assert.equal(h.context.state.model, "classic");
  const replace = h.ui.pickFile(second);
  h.validate(3, "slim");
  await replace;
  await h.written(4, "slim", second);
  assert.equal(h.context.state.model, "slim");
});

for (const retry of [false, true]) {
  test("manual change wins during " + (retry ? "validation outage" : "validation"), async () => {
    const h = launcher(), png = file();
    let pending = h.ui.pickFile(png);
    if (retry) {
      h.calls[0].reject(Error("disconnected"));
      await pending;
    }
    h.select("slim");
    if (retry) pending = h.ui.retry();
    h.validate(retry ? 2 : 0, "classic");
    await pending;
    await h.written(1, "slim");
    await h.written(retry ? 3 : 2, "slim", png);
    await h.ui.flushProfile();
    assert.equal(h.selector.value, "slim");
  });
}

test("stale validation cannot change newer PNG or width, even with identical filenames", async () => {
  const h = launcher(), png = file();
  const first = h.ui.pickFile(file()), second = h.ui.pickFile(png);
  h.validate(1, "slim");
  await second;
  h.validate(0, "classic");
  await first;
  await h.written(2, "slim", png);
  assert.equal(h.calls.length, 3);
  assert.equal(h.selector.value, "slim");
});

test("wardrobe flush awaits validation, then commits the model alongside the file", async () => {
  const h = launcher(), png = file();
  const pending = h.ui.pickFile(png);
  let atSave;
  const wardrobe = h.ui.withSavedProfile(async () => {atSave = h.context.state.model;});
  await next();
  assert.equal(atSave, undefined);
  h.validate(0, "slim");
  await pending;
  assert.equal(atSave, undefined);
  await h.written(1, "slim", png);
  await wardrobe;
  assert.equal(atSave, "slim");
});
