// Exercise real toggle events and asynchronous responses without replacing the UI.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const source = fs.readFileSync(path.join(__dirname, "../ui/build-care.js"), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
};
class Element {
  constructor(dataset = {}, classes = []) {
    this.dataset = {...dataset}; this.children = []; this.attributes = {}; this.disabled = false;
    this.checked = false; this.textContent = ""; this.isConnected = true;
    this.classes = new Set(classes);
    this.classList = {toggle: (key, value) => value ? this.classes.add(key) : this.classes.delete(key)};
  }
  append(...children) { for (const child of children) { child.parent = this; this.children.push(child); } }
  matches(selector) {
    return selector.split(",").some(part => {
      part = part.trim();
      if (part.startsWith(".")) return this.classes.has(part.slice(1));
      const match = /^\[data-([\w-]+)\]$/.exec(part);
      return !!match && Object.hasOwn(this.dataset, match[1].replace(/-([a-z])/g, (_, letter) => letter.toUpperCase()));
    });
  }
  closest(selector) { return this.matches(selector) ? this : this.parent?.closest(selector); }
  querySelectorAll(selector) { return this.children.flatMap(child => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
}
const profile = {id: "profile"};
const item = name => ({name: name + ".jar", filename: name + ".jar", kind: "mods", title: name,
  description: "", enabled: true, size: 2048, icon: "", managed: false});
function makeRow(data) {
  const row = new Element({careRow: data.name}, ["care-row"]);
  const toggle = new Element({careToggle: data.name}); toggle.checked = true;
  const control = new Element({}, ["care-switch"]);
  control.append(toggle, new Element({}, ["sr-only"]));
  row.append(new Element({careSelect: data.name}), new Element({careDetail: data.name}), control,
             new Element({careRemove: data.name}));
  return {row, toggle};
}
function harness({prime = true} = {}) {
  const rows = [item("alpha"), item("beta")], handlers = {}, requests = [], actions = [], notices = [];
  const container = new Element({careContent: "", carePid: profile.id, careKind: "mods"});
  const elements = rows.map(makeRow);
  container.append(...elements.map(row => row.row), new Element({careCount: ""}), new Element({careAll: ""}));
  let visible = container, confirm;
  const stats = {renders: 0, refreshes: 0};
  const state = {active: profile.id, profiles: [profile], contents: {mods: rows.map(row => ({...row}))}, job: {id: "", busy: false}};
  const context = {
    window: {}, state, URLSearchParams, setTimeout,
    document: {
      addEventListener: (name, handler) => { handlers[name] = handler; },
      querySelector: selector => selector === '[data-care="confirm-change"]' ? confirm : visible?.matches(selector) ? visible : visible?.querySelector(selector),
      querySelectorAll: selector => visible?.querySelectorAll(selector) || [],
    },
    esc: value => String(value), ic: () => "", fmt: String, kinds: {mods: ["Моды", "cube"]},
    active: () => state.profiles.find(row => row.id === state.active), kind: "mods",
    api(url) { const request = deferred(); requests.push({...request, url}); return request.promise; },
    act(action, payload) { const request = deferred(); actions.push({...request, action, payload}); return request.promise; },
    render: () => stats.renders++, refresh: async () => stats.refreshes++,
    notice: (message, error) => notices.push({message, error}),
    modal: () => { confirm = new Element(); }, closeDialog() {},
    applyContentChanges(pid, category, changes) {
      if (state.active !== pid) return false;
      for (const change of changes) {
        state.contents[category] = state.contents[category].filter(row => row.name !== change.previousName && row.name !== change.name);
        if (change.enabled) state.contents[category].push({...change});
      }
      return true;
    },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  const initial = () => ({contents: {mods: rows.map(row => ({...row}))}, snapshots: [], history: []});
  context.window.BuildCareUI.mount();
  if (prime) requests[0].resolve(initial());
  const change = (index, enabled) => {
    const toggle = elements[index].toggle;
    toggle.checked = enabled;
    return handlers.change({target: toggle});
  };
  const result = (index, enabled) => {
    const original = rows[index], previousName = enabled ? original.name + ".disabled" : original.name;
    return {ok: true, changes: [{...original, previousName, enabled, name: enabled ? original.name : original.name + ".disabled"}]};
  };
  return {context, stats, actions, requests, notices, elements, container, change, result, initial,
    confirm: () => confirm, hide: () => { visible = null; }};
}

test("toggle changes the same row immediately after acknowledgement without page or inventory reload", async () => {
  const h = harness(); await flush(); h.stats.renders = 0;
  const row = h.elements[0].row, toggle = h.elements[0].toggle;
  const first = h.change(0, false);
  assert.equal(toggle.disabled, true);
  assert.equal(h.elements[1].toggle.disabled, false, "Unrelated mod should stay available");
  h.actions[0].resolve(h.result(0, false)); await first;
  assert.equal(h.requests.length, 1);
  assert.equal(h.stats.refreshes, 0); assert.equal(h.stats.renders, 0);
  assert.equal(h.elements[0].row, row); assert.equal(h.elements[0].toggle, toggle);
  assert.equal(row.dataset.careRow, "alpha.jar.disabled");
  assert.equal(toggle.dataset.careToggle, "alpha.jar.disabled");
  assert.equal(toggle.checked, false); assert.equal(toggle.disabled, false);
  assert.equal(row.classes.has("is-disabled"), true);
  assert.deepEqual(h.context.state.contents.mods.map(row => row.name), ["beta.jar"]);
  const second = h.change(0, true);
  assert.equal(h.actions[1].payload.names[0], "alpha.jar.disabled");
  h.actions[1].resolve(h.result(0, true)); await second;
  assert.equal(toggle.checked, true); assert.equal(row.classes.has("is-disabled"), false);
  assert.equal(h.requests.length, 1); assert.equal(h.stats.renders, 0);
  assert.match(h.context.window.BuildCareUI.content(profile, "mods"), /data-care-toggle="alpha\.jar" checked/);
});

test("two independent pending switches merge out-of-order results", async () => {
  const h = harness(); await flush(); h.stats.renders = 0;
  const first = h.change(0, false), second = h.change(1, false);
  assert.equal(h.actions.length, 2);
  h.actions[1].resolve(h.result(1, false)); await second;
  h.actions[0].resolve(h.result(0, false)); await first;
  assert.equal(h.context.state.contents.mods.length, 0);
  assert.equal(h.elements.every(row => !row.toggle.checked && !row.toggle.disabled), true);
  const markup = h.context.window.BuildCareUI.content(profile, "mods");
  assert.match(markup, /alpha\.jar\.disabled/); assert.match(markup, /beta\.jar\.disabled/);
  assert.equal(h.requests.length, 1); assert.equal(h.stats.renders, 0);
});

test("failed switch restores the checkbox and keeps the original cached row", async () => {
  const h = harness(); await flush();
  const pending = h.change(0, false);
  h.actions[0].reject(new Error("Файл занят")); await flush();
  assert.equal(h.requests.length, 2);
  h.requests[1].resolve(h.initial()); await pending;
  assert.equal(h.elements[0].toggle.checked, true);
  assert.equal(h.elements[0].toggle.disabled, false);
  assert.equal(h.elements[0].row.dataset.careRow, "alpha.jar");
  assert.equal(h.context.state.contents.mods.length, 2);
  assert.equal(h.notices.at(-1).message, "Файл занят");
  assert.equal(h.requests.length, 2);
});

test("lost response after a committed rename reconciles filesystem state without reverting the switch", async () => {
  const h = harness(); await flush(); h.stats.renders = 0;
  const pending = h.change(0, false);
  h.actions[0].reject(new Error("Connection closed")); await flush();
  const actual = h.initial(); actual.contents.mods[0] = h.result(0, false).changes[0];
  h.requests[1].resolve(actual); await pending;
  assert.equal(h.elements[0].toggle.checked, false);
  assert.equal(h.elements[0].toggle.dataset.careToggle, "alpha.jar.disabled");
  assert.equal(h.elements[0].toggle.disabled, false);
  assert.deepEqual(h.context.state.contents.mods.map(row => row.name), ["beta.jar"]);
  assert.match(h.notices.at(-1).message, /Состояние дополнений проверено/);
  assert.equal(h.stats.renders, 0); assert.equal(h.stats.refreshes, 0);
});

test("failure reconciliation does not overwrite a newer successful switch on another row", async () => {
  const h = harness(); await flush();
  const first = h.change(0, false);
  h.actions[0].reject(new Error("Connection closed")); await flush();
  const actual = h.initial(); actual.contents.mods[0] = h.result(0, false).changes[0];
  const second = h.change(1, false);
  h.actions[1].resolve(h.result(1, false)); await second;
  // This older inventory still reports Beta enabled. It must only reconcile Alpha.
  h.requests[1].resolve(actual); await first;
  assert.equal(h.context.state.contents.mods.length, 0);
  assert.equal(h.elements.every(row => !row.toggle.checked && !row.toggle.disabled), true);
  assert.match(h.context.window.BuildCareUI.content(profile, "mods"), /beta\.jar\.disabled/);
});

test("a disconnected reconciliation marks unknown state instead of asserting an old checkbox value", async () => {
  const h = harness(); await flush();
  const pending = h.change(0, false);
  h.actions[0].reject(new Error("Connection closed")); await flush();
  h.requests[1].reject(new Error("Still disconnected")); await pending;
  assert.equal(h.elements[0].toggle.indeterminate, true);
  assert.equal(h.elements[0].toggle.disabled, true);
  assert.equal(h.elements[0].toggle.dataset.careUnknown, "1");
  assert.match(h.notices.at(-1).message, /Состояние дополнений не подтверждено/);
  assert.match(h.elements[0].toggle.attributes["aria-label"], /Открой вкладку дополнений заново/);
});

test("dependency review leaves switch unchanged until explicit confirmation", async () => {
  const h = harness(); await flush();
  const pending = h.change(0, false);
  h.actions[0].resolve({review: true, message: "Требуется другим модам", dependents: ["Beta"]}); await pending;
  assert.equal(h.elements[0].toggle.checked, true);
  assert.equal(h.actions.length, 1);
  const accepted = h.confirm().onclick({currentTarget: h.confirm()});
  assert.equal(h.actions[1].payload.force, true);
  h.actions[1].resolve(h.result(0, false)); await accepted;
  assert.equal(h.elements[0].toggle.checked, false);
  assert.equal(h.elements[0].toggle.dataset.careToggle, "alpha.jar.disabled");
});

test("switch response does not rerender a different profile after navigation", async () => {
  const h = harness(); await flush(); h.stats.renders = 0;
  const pending = h.change(0, false);
  h.context.state.active = "other"; h.context.state.profiles.push({id: "other"}); h.context.state.contents.mods = [{name: "other.jar"}];
  h.hide();
  h.actions[0].resolve(h.result(0, false)); await pending;
  assert.deepEqual(h.context.state.contents.mods.map(row => row.name), ["other.jar"]);
  assert.equal(h.stats.renders, 0); assert.equal(h.stats.refreshes, 0);
  assert.match(h.context.window.BuildCareUI.content(profile, "mods"), /alpha\.jar\.disabled/);
});

test("initial inventory response from before a fast click cannot undo accepted toggle", async () => {
  const h = harness({prime: false});
  const pending = h.change(0, false);
  h.actions[0].resolve(h.result(0, false)); await pending;
  h.requests[0].resolve(h.initial()); await flush();
  assert.equal(h.requests.length, 2);
  assert.equal(h.stats.renders, 0, "Obsolete inventory rendered the old enabled state");
  const current = h.initial(); current.contents.mods[0] = h.result(0, false).changes[0];
  h.requests[1].resolve(current); await flush();
  assert.equal(h.stats.renders, 1);
  assert.match(h.context.window.BuildCareUI.content(profile, "mods"), /alpha\.jar\.disabled/);
  assert.equal(h.stats.refreshes, 0);
});
