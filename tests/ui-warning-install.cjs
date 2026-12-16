// Request ownership and catalog completion notifications. Chromium tests exercise layout and focus.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const selection = (project = "mod-a") => ({project, kind: "mods", version: "release-1", source: "github"});
const request = (acknowledgement = "") => ({id: "profile-a", items: [selection()], acknowledgement});
const item = (status = "installed", extra = {}) => ({...selection(), status, error: "", ...extra});
const job = (extra = {}) => ({id: "job-a", kind: "catalog-install", profileId: "profile-a", busy: false, ok: true, items: [item()], reviews: [], ...extra});
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}


function harness() {
  const actions = [], notices = [], modals = [];
  let closes = 0, polls = 0, implementation = async () => ({job: "accepted-" + actions.length}), poll = async () => {};
  const dialog = {open: false, addEventListener() {}, contains(origin) { return this.origin === origin; }};
  const dummy = {addEventListener() {}, classList: {toggle() {}}, querySelector() { return dummy; }};
  const document = {hidden: false, addEventListener() {}, querySelectorAll: () => [], querySelector: selector => selector === "#dialog" ? dialog : dummy};
  const modal = (title) => {
    modals.push(title);
    if (dialog.origin) dialog.origin.isConnected = false;
    dialog.open = true;
    dialog.origin = {isConnected: true};
    return dialog.origin;
  };
  const context = {
    window: {addEventListener() {}}, document,
    location: {hash: "#test-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "test-token"}, history: {replaceState() {}},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    // Startup's full-state fetch is independent of these controlled requests.
    async fetch(url, options) {
      if (url === "/api/state") return new Promise(() => {});
      assert.equal(url, "/api/action");
      const {action, ...params} = JSON.parse(options.body);
      actions.push({action, ...params});
      try {
        const result = await implementation(action, params);
        return {ok: true, json: async () => result};
      } catch (error) {
        return {ok: false, json: async () => ({error: error.message})};
      }
    },
    initialState: {profiles: [{id: "profile-a", name: "Сборка", loader: "fabric", version: "1.21.1"}]},
    showModalFixture: modal,
    closeDialogFixture() { closes++; dialog.open = false; },
    recordNotice(message, bad) { notices.push({message, bad}); },
    async pollFixture() { polls++; return poll(); },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8"), context, {filename: "ui/app.js"});
  vm.runInContext(`
    state = initialState;
    modal = showModalFixture;
    closeDialog = closeDialogFixture;
    notice = recordNotice;
    tick = pollFixture;
  `, context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "batch-install.js"), "utf8"), context, {filename: "ui/batch-install.js"});
  const ui = context.window.BatchUI;
  return {

    ui, dialog, actions, notices,
    get closes() { return closes; }, get polls() { return polls; },
    get modals() { return modals; },
    submit(data, origin, action = "installModrinth") { return context.runJob(action, data, {origin}); },
    catalog() { return modal("Каталог"); },
    otherDialog() { return modal("Другая настройка"); },
    set run(callback) { implementation = callback; },
    set poll(callback) { poll = callback; },
  };
}

for (const acknowledgement of ["", "review-token"]) {
  test(`${acknowledgement ? "confirmed" : "ordinary"} installation closes its selector only on acceptance and stays in the background`, async () => {
    const h = harness(), pending = deferred(), origin = h.catalog();
    h.run = () => pending.promise;
    h.poll = async () => {
      assert.equal(h.dialog.open, false, "Accepted selection must close before the first poll");
    };
    const accepting = h.submit(request(acknowledgement), origin);
    assert.equal(h.dialog.open, true, "A pending request must keep its selector");
    assert.equal(h.closes, 0);
    assert.equal(h.polls, 0);
    pending.resolve({job: "accepted"});
    assert.equal(await accepting, "accepted");
    assert.deepEqual(h.actions, [{action: "installModrinth", ...request(acknowledgement)}]);
    assert.equal(h.closes, 1);
    assert.equal(h.polls, 1);
    assert.equal(h.dialog.open, false);
    assert.deepEqual(h.modals, ["Каталог"]);
  });
}

test("a rejected start keeps the originating selector and never starts polling", async () => {
  const h = harness(), origin = h.catalog();
  h.run = async () => { throw new Error("Сборка уже запущена"); };
  await assert.rejects(h.submit(request(), origin), /Сборка уже запущена/);
  assert.equal(h.dialog.open, true);
  assert.equal(h.dialog.origin, origin);
  assert.equal(h.closes, 0);
  assert.equal(h.polls, 0);
});

test("acceptance cannot replace or close a newer unrelated dialog", async () => {
  const h = harness(), pending = deferred(), origin = h.catalog();
  h.run = () => pending.promise;
  const accepting = h.submit(request(), origin);
  const unrelated = h.otherDialog();
  assert.equal(origin.isConnected, false);
  pending.resolve({job: "accepted"});
  await accepting;
  assert.equal(h.dialog.open, true);
  assert.equal(h.dialog.origin, unrelated);
  assert.equal(h.closes, 0);
});

test("acceptance does not close an already closed origin a second time", async () => {
  const h = harness(), pending = deferred(), origin = h.catalog();
  h.run = () => pending.promise;
  const accepting = h.submit(request(), origin);
  h.dialog.open = false;
  assert.equal(origin.isConnected, true, "Native close keeps the dialog body connected");
  pending.resolve({job: "accepted"});
  await accepting;
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 0);
});

for (const scenario of ["no origin", "unrelated action"]) {
  test(`${scenario} does not acquire permission to close an open dialog`, async () => {
    const h = harness(), origin = h.catalog();
    await h.submit(request(), scenario === "no origin" ? undefined : origin, scenario === "no origin" ? "installModrinth" : "packInstall");
    assert.equal(h.dialog.open, true);
    assert.equal(h.dialog.origin, origin);
    assert.equal(h.closes, 0);
  });
}

test("catalog jobs use the existing notification without a separate results action", () => {
  const h = harness();
  const index = fs.readFileSync(path.join(__dirname, "..", "ui", "index.html"), "utf8");
  assert.doesNotMatch(index, /data-batch-open|batch-toggle/);
  assert.equal(h.ui.open, undefined);
  assert.equal(h.ui.message(job({message: "Installed"})), "Installed");
  for (const properties of [{busy: true}, {cancelled: true}, {kind: "update"}, {items: null}])
    assert.equal(h.ui.message(job(properties)), undefined);
  assert.deepEqual(h.modals, []);
  assert.deepEqual(h.actions, []);
});

test("actual per-project failures go into one notification and never start another request", () => {
  const h = harness();
  const partial = job({message: "Partial", ok: false, items: [
    item(), item("error", {title: "First", error: "Checksum mismatch"}),
    item("incompatible", {project: "second", error: "Wrong loader"}),
    item("error", {error: "Partial"}), item("needs_review", {error: "Advisory only"}),
  ], reviews: [{token: "private-token"}]});
  assert.equal(h.ui.message(partial), "Partial\nFirst — Checksum mismatch\nsecond — Wrong loader");
  assert.deepEqual(h.modals, []);
  assert.deepEqual(h.actions, []);
});
