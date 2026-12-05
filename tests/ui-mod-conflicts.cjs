const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const helpers = require("../ui/mod-conflicts.js");
const source = fs.readFileSync(path.join(__dirname, "..", "ui", "mod-conflicts.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const revision = letter => letter.repeat(64);

function report(changes = {}) {
  return {profile: {id: "a", name: "Build A", version: "1.20.1", loader: "fabric"}, revision: revision("a"),
    conflicts: [], warnings: [], required: [], notice: "Metadata advice", status: "clear",
    summary: {active: 1, disabled: 0, checked: 1, described: 1, unknown: 0, missing: 0, conflicts: 0, warnings: 0, partial: false}, ...changes};
}
function warning(letter = "a", message = "A may conflict with B") {
  const base = report();
  return {...base, revision: revision(letter), warnings: [message], summary: {...base.summary, warnings: 1}};
}
function slot(pid = "a", compact = true) {
  const children = new Map();
  let markup = "";
  const node = {dataset: {modConflicts: pid, modConflictsCompact: compact ? "1" : "0"}, hidden: false, focused: 0, scrolled: 0,
    get innerHTML() {return markup;},
    set innerHTML(value) {markup = value; children.clear();},
    querySelector(selector) {
      if (selector === "details") {
        if (!markup.includes("<details")) return null;
        if (!children.has(selector)) children.set(selector, {open: markup.includes("<details open")});
      } else if (/data-mod-conflicts-action/.test(selector)) {
        const action = selector.match(/="([^"]+)"/)[1];
        if (!markup.includes('data-mod-conflicts-action="' + action + '"')) return null;
        if (!children.has(selector)) children.set(selector, {disabled: false, dataset: {modConflictsAction: action},
          closest(target) {return target === "[data-mod-conflicts]" ? node : this;},
          focus() {node.focused++;},
        });
      }
      return children.get(selector) || null;
    },
    scrollIntoView() {node.scrolled++;},
  };
  return node;
}
function harness() {
  let view = "home", visible = [slot()], timerId = 0, plays = 0;
  const requests = [], timers = new Map(), notices = [], dispatches = [], listeners = {};
  const state = {active: "a", profiles: [{id: "a", name: "Build A", version: "1.20.1", loader: "fabric"}, {id: "b", name: "Build B", version: "1.21.1", loader: "neoforge"}], contents: {mods: [{name: "base.jar", size: 100}]}};
  const context = {window: {}, state, get view() {return view;}, kind: "mods", URLSearchParams, AbortController,
    document: {querySelectorAll() {return visible;}, addEventListener(type, callback) {listeners[type] = callback;}},
    esc: value => String(value).replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]),
    api(url, options) {
      let resolve, reject;
      const promise = new Promise((yes, no) => {resolve = yes; reject = no;});
      requests.push({url, options, resolve, reject});
      return promise;
    },
    setTimeout(callback, delay) {timers.set(++timerId, {callback, delay}); return timerId;},
    clearTimeout(id) {timers.delete(id);},
    navigateFresh: async destination => {view = destination; visible = [slot(state.active, false)]; context.window.ModConflictsUI.mount();},
    notice: (...args) => notices.push(args),
    dispatch: async action => {
      dispatches.push(action);
      const pid = state.active;
      if (await context.window.ModConflictsUI.beforePlay(pid, () => view === "home" && state.active === pid)) plays++;
    },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  const ui = context.window.ModConflictsUI;
  return {ui, requests, timers, state, notices, dispatches,
    get node() {return visible[0];}, get plays() {return plays;},
    show(pid, compact = true) {state.active = pid; view = compact ? "home" : "addons"; visible = [slot(pid, compact)]; return visible[0];},
    before() {const pid = state.active; return ui.beforePlay(pid, () => view === "home" && state.active === pid);},
    click(action) {const button = visible[0].querySelector('[data-mod-conflicts-action="' + action + '"]'); assert.ok(button, "Missing action: " + action); listeners.click({target: button});},
    async tick() {const [id, timer] = timers.entries().next().value || []; assert.ok(timer); timers.delete(id); timer.callback(); await flush();},
  };
}

test("report validation rejects malformed counters, identities and mismatched summaries", () => {
  const base = report();
  assert.equal(Boolean(helpers.validReport(base, "a")), true);
  for (const bad of [null, {...base, profile: {id: "b"}}, {...base, revision: "untrusted"}, {...base, summary: true}, {...base, summary: []},
    {...base, summary: {...base.summary, checked: "1"}}, {...base, summary: {...base.summary, active: -1}},
    {...base, summary: {...base.summary, partial: "false"}}, {...base, summary: {...base.summary, checked: 2}},
    {...base, summary: {...base.summary, described: 0}}, {...base, summary: {...base.summary, missing: 1}},
    {...base, conflicts: ["Mismatch"]}, {...base, warnings: [{}], summary: {...base.summary, warnings: 1}},
    {...base, required: [{id: "x", installed: "false"}]},
  ]) assert.equal(Boolean(helpers.validReport(bad, "a")), false, JSON.stringify(bad));
});

test("disabled mods alone are not issues, while missing, unknown and partial analysis are", () => {
  const base = report();
  assert.equal(helpers.hasIssues({...base, summary: {...base.summary, disabled: 5}}), false);
  assert.equal(helpers.hasIssues({...base, required: [{id: "library", installed: true}]}), false);
  for (const data of [warning(), {...base, conflicts: ["A breaks B"]}, {...base, required: [{id: "library", installed: false}]},
    {...base, summary: {...base.summary, unknown: 1}}, {...base, summary: {...base.summary, partial: true}}, {...base, unavailable: true}]) assert.equal(helpers.hasIssues(data), true);
});

test("module load has no reads; mount caches a clear report and play forces a new check", async () => {
  const h = harness();
  assert.equal(h.requests.length, 0);
  h.ui.mount();
  assert.match(h.requests[0].url, /id=a&refresh=0/);
  h.requests[0].resolve(report());
  await flush();
  assert.equal(h.node.hidden, true);
  h.ui.mount();
  assert.equal(h.requests.length, 1);
  const allowed = h.before();
  assert.match(h.requests[1].url, /id=a&refresh=1/);
  h.requests[1].resolve(report());
  assert.equal(await allowed, true);
});

test("warnings require an explicit inline acknowledgement tied to the refreshed revision", async () => {
  const h = harness();
  const first = h.before();
  h.requests[0].resolve(warning());
  assert.equal(await first, false);
  assert.equal(h.node.hidden, false);
  assert.ok(h.node.querySelector('[data-mod-conflicts-action="continue"]'));
  assert.match(h.node.innerHTML, /Проверь предупреждения перед запуском/);
  assert.equal(h.plays, 0);
  h.click("continue");
  assert.deepEqual(h.dispatches, ["play"]);
  h.requests[1].resolve(warning());
  await flush();
  assert.equal(h.plays, 1);
});

test("changed metadata revision requires a fresh warning acknowledgement", async () => {
  const h = harness();
  const first = h.before();
  h.requests[0].resolve(warning("a"));
  assert.equal(await first, false);
  h.click("continue");
  h.requests[1].resolve(warning("b", "A new conflict"));
  await flush();
  assert.equal(h.plays, 0);
  assert.match(h.node.innerHTML, /A new conflict/);
  h.click("continue");
  h.requests[2].resolve(warning("b", "A new conflict"));
  await flush();
  assert.equal(h.plays, 1);
});

test("invalidation clears acknowledgement and ignores a late pre-mutation result", async () => {
  const h = harness();
  const first = h.before();
  h.state.contents.mods = [{name: "new.jar", size: 200}];
  h.ui.invalidate("a");
  assert.equal(h.requests[0].options.signal.aborted, true);
  h.requests[0].resolve(report());
  assert.equal(await first, false);
  assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
  await h.tick();
  h.requests[1].resolve(warning("b"));
  await flush();
  assert.match(h.node.innerHTML, /Возможны конфликты/);
  const next = h.before();
  h.requests[2].resolve(warning("b"));
  assert.equal(await next, false);
});

test("a changed version or inventory without an explicit invalidate cannot reuse a pending clear result", async () => {
  for (const mutate of [h => {h.state.profiles[0].version = "1.21.1";}, h => {h.state.contents.mods.push({name: "new.jar", size: 400});}]) {
    const h = harness();
    const pending = h.before();
    mutate(h);
    h.requests[0].resolve(report());
    assert.equal(await pending, false);
    assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
    h.ui.mount();
    assert.equal(h.requests.length, 2);
    h.requests[1].resolve(warning("b"));
    await flush();
    assert.match(h.node.innerHTML, /Возможны конфликты/);
  }
});

test("mount aborts a request for the prior inventory and starts one for the new inventory", async () => {
  const h = harness();
  h.ui.mount();
  h.state.contents.mods = [{name: "different.jar", size: 300}];
  h.ui.mount();
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[0].options.signal.aborted, true);
  h.requests[1].resolve(warning("b"));
  await flush();
  h.requests[0].resolve(report());
  await flush();
  assert.match(h.node.innerHTML, /Возможны конфликты/);
  assert.doesNotMatch(h.node.innerHTML, /Заявленных конфликтов не найдено/);
});

test("navigation to another profile prevents launch and never paints the previous profile's report", async () => {
  const h = harness();
  const pending = h.before();
  const other = h.show("b");
  h.requests[0].resolve(warning("a", "Only build A"));
  assert.equal(await pending, false);
  assert.doesNotMatch(other.innerHTML, /Only build A/);
  h.ui.mount();
  assert.match(h.requests[1].url, /id=b/);
  h.requests[1].resolve(report({profile: h.state.profiles[1]}));
  await flush();
  assert.equal(other.hidden, true);
});

test("wrong-profile and failed API responses remain unknown instead of appearing clear", async () => {
  for (const reply of [request => request.resolve(report({profile: {id: "b"}, warnings: ["Other profile secret"], summary: {...report().summary, warnings: 1}})), request => request.reject(Error("Network unavailable"))]) {
    const h = harness();
    const pending = h.before();
    reply(h.requests[0]);
    assert.equal(await pending, false);
    assert.equal(h.node.dataset.status, "unknown");
    assert.match(h.node.innerHTML, /Проверка модов недоступна/);
    assert.doesNotMatch(h.node.innerHTML, /Other profile secret|Заявленных конфликтов не найдено/);
    assert.equal(h.plays, 0);
  }
});

test("a mutation invalidates a previously accepted warning even if its later metadata revision matches", async () => {
  const h = harness();
  const first = h.before();
  h.requests[0].resolve(warning());
  assert.equal(await first, false);
  h.click("continue");
  h.requests[1].resolve(warning());
  await flush();
  assert.equal(h.plays, 1);
  h.ui.invalidate("a");
  const second = h.before();
  h.requests[2].resolve(warning());
  assert.equal(await second, false);
  assert.ok(h.node.querySelector('[data-mod-conflicts-action="continue"]'));
});

test("API failure offers a deliberate launch with unknown compatibility and still retries before that launch", async () => {
  const h = harness();
  const pending = h.before();
  h.requests[0].reject(Error("Offline"));
  assert.equal(await pending, false);
  h.click("continue");
  assert.match(h.requests[1].url, /refresh=1/);
  h.requests[1].reject(Error("Still offline"));
  await flush();
  assert.equal(h.plays, 1);
  assert.equal(h.node.dataset.status, "unknown");
});

test("untrusted mod names, warnings, dependency names and notice text are escaped", async () => {
  const h = harness();
  h.show("a", false);
  h.ui.mount();
  const payload = '<img src=x onerror="globalThis.attacked=true">';
  h.requests[0].resolve(report({warnings: [payload], conflicts: [payload], required: [{id: "x", name: payload, installed: false}], notice: payload,
    summary: {...report().summary, warnings: 1, conflicts: 1, missing: 1}}));
  await flush();
  assert.doesNotMatch(h.node.innerHTML, /<img|<script/);
  assert.match(h.node.innerHTML, /&lt;img/);
  assert.equal(h.node.querySelector('[data-mod-conflicts-action="continue"]'), null);
});

test("vanilla and BTA have no mod-advice reads, and stale continue actions cannot launch another profile", async () => {
  const h = harness();
  for (const loader of ["vanilla", "bta"]) {
    h.state.profiles[0].loader = loader;
    assert.equal(h.ui.render(h.state.profiles[0]), "");
    assert.equal(await h.before(), true);
  }
  assert.equal(h.requests.length, 0);
  h.state.profiles[0].loader = "fabric";
  const pending = h.before();
  h.requests[0].resolve(warning());
  assert.equal(await pending, false);
  h.state.active = "b";
  h.click("continue");
  assert.equal(h.dispatches.length, 0);
});
