const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const colors = require("../ui/appearance.js");

const settle = () => new Promise(setImmediate);
function clock() {
  const timers = new Map(); let sequence = 0, now = 0;
  return {timers,
    schedule(fn, delay) { const id = ++sequence; timers.set(id, {fn, delay, at: now + delay}); return id; },
    cancel(id) { timers.delete(id); },
    next() { const [id, timer] = [...timers].sort((first, second) => first[1].at - second[1].at)[0]; timers.delete(id); now = timer.at; timer.fn(); return timer.delay; },
  };
}
function queueHarness() {
  const time = clock(), writes = [], statuses = [];
  const queue = colors.createAutoSave({schedule: time.schedule, cancel: time.cancel,
    save: value => new Promise((resolve, reject) => writes.push({value, resolve, reject})),
    onStatus: status => statuses.push(status),
  });
  return {queue, time, writes, statuses};
}

test("appearance autosave debounces dragging and writes only its latest immutable snapshot", async () => {
  const h = queueHarness();
  h.queue.queue({accentColor: "#123456"});
  const latest = {accentColor: "#654321"};
  h.queue.queue(latest);
  latest.accentColor = "#ffffff";
  assert.equal(h.writes.length, 0);
  assert.equal(h.time.timers.size, 1);
  assert.equal(h.time.next(), 180);
  assert.equal(h.writes.length, 1);
  assert.deepEqual(h.writes[0].value, {accentColor: "#654321"});
  h.writes[0].resolve(); await settle();
  assert.equal(h.statuses.at(-1).state, "saved");
  h.queue.queue({accentColor: "#654321"});
  assert.equal(h.time.timers.size, 0, "A duplicate change event does not repeat the write");
});

test("appearance writes serialize and an old acknowledgement cannot replace a newer edit", async () => {
  const h = queueHarness();
  h.queue.queue({accentColor: "#123456"});
  const finished = h.queue.flush();
  h.queue.queue({accentColor: "#234567"});
  h.queue.queue({accentColor: "#345678"});
  h.time.next();
  assert.equal(h.writes.length, 1);
  h.writes[0].resolve(); await settle();
  assert.equal(h.writes.length, 2);
  assert.deepEqual(h.writes[1].value, {accentColor: "#345678"});
  assert.equal(h.statuses.at(-1).state, "saving");
  h.writes[1].resolve(); await finished;
  assert.equal(h.statuses.at(-1).state, "saved");
  assert.deepEqual(h.statuses.at(-1).value, {accentColor: "#345678"});
});

test("a stale failed save continues with the latest edit and never retries the superseded value", async () => {
  const h = queueHarness();
  h.queue.queue({textColor: "#123456"});
  const finished = h.queue.flush();
  h.queue.queue({textColor: "#654321"});
  h.writes[0].reject(new Error("Disconnected")); await settle();
  assert.equal(h.writes.length, 2);
  assert.deepEqual(h.writes[1].value, {textColor: "#654321"});
  assert.equal(h.statuses.some(status => status.state === "error"), false);
  h.writes[1].resolve(); await finished;
  assert.equal(h.time.timers.size, 0);
});

test("a failed latest save retains its value for bounded automatic retries and manual retry", async () => {
  const h = queueHarness();
  const latest = {themeColor: "#172635"};
  h.queue.queue(latest); h.queue.flush();
  for (let attempt = 0; attempt < 3; attempt++) {
    h.writes[attempt].reject(new Error("Disconnected")); await settle();
    assert.equal(h.statuses.at(-1).state, "error");
    if (attempt < 2) assert.equal(h.time.next(), (attempt + 1) * 1000);
  }
  assert.equal(h.time.timers.size, 0);
  const finished = h.queue.retry();
  assert.equal(h.writes.length, 4);
  assert.deepEqual(h.writes[3].value, latest);
  h.writes[3].resolve(); await finished;
  assert.equal(h.statuses.at(-1).state, "saved");
});

function uiHarness() {
  const events = new Map(), windowEvents = new Map(), time = clock(), requests = [], applied = [];
  const defaults = {themeColor: "#101516", surfaceColor: "#192021", accentColor: "#c5f478", textColor: "#f1f3ec", scale: 100, reducedMotion: false};
  const inputs = Object.fromEntries(Object.entries(colors.palette(defaults).details).map(([key, value]) =>
    [`#${key}Hex`, {value, dataset: {colorHex: key}, setCustomValidity() {}, setAttribute() {}}]));
  inputs["#uiScale"] = {id: "uiScale", value: "100"};
  const status = {dataset: {}, textContent: ""}, retry = {hidden: true};
  const context = {setTimeout: time.schedule, clearTimeout: time.cancel, URLSearchParams, AbortController,
    state: {experience: {preferences: {...defaults}}, profiles: []},
    window: {AppearanceColors: {...colors, apply(value) { applied.push({...value}); return colors.palette(value); },
      createAutoSave(options) { return colors.createAutoSave({...options, schedule: time.schedule, cancel: time.cancel}); }},
      addEventListener(type, fn) { windowEvents.set(type, fn); }},
    document: {visibilityState: "visible", documentElement: {style: {}}, body: {classList: {toggle() {}}},
      addEventListener(type, fn) { if (!events.has(type)) events.set(type, []); events.get(type).push(fn); },
      querySelector(selector) { return inputs[selector] || (selector === "[data-appearance-save-status]" ? status
        : selector === '[data-experience="retryPreferences"]' ? retry : null); },
      querySelectorAll() { return []; }},
    $(selector) { return context.document.querySelector(selector); },
    api(url, options) { return new Promise((resolve, reject) => {
      options.signal?.addEventListener("abort", () => reject(options.signal.reason), {once: true});
      requests.push({url, options, body: JSON.parse(options.body), resolve, reject});
    }); },
    active: () => null, ic: () => "", esc: value => String(value), view: "settings", notice() {},
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/experience.js"), "utf8"), context);
  function emit(type, target = {}) {
    target.dataset ||= {}; target.closest ||= () => null;
    for (const handler of events.get(type) || []) handler({target, preventDefault() {}});
  }
  return {context, inputs, status, retry, requests, applied, time, emit, windowEvents, defaults,
    editColor(key, value) { const input = inputs[`#${key}Hex`]; input.value = value; emit("input", input); },
    click(action) { const button = {dataset: {experience: action}, disabled: false}; emit("click", {closest: selector => selector === "[data-experience]" ? button : null}); },
  };
}

test("one compact set of controls edits only targeted colors", () => {
  const html = uiHarness().context.window.ExperienceUI.settingsPanel();
  const fields = [...html.matchAll(/data-color-picker="(\w+)"/g)].map(match => match[1]);
  assert.deepEqual(fields, ["mainBackground", "panel", "sidebar", "divider", "mainText", "secondaryText",
    "activeTab", "activeLabel", "button", "primaryButton", "deleteButton", "input",
    "toggle", "scrollbar", "progress", "highlight"]);
  assert.equal((html.match(/class="appearance-selection-preview"/g) || []).length, 1);
  assert.doesNotMatch(html, /data-color-group|Основной фон|Панели и меню|Цвет акцента|Цвет текста/);
  for (const field of fields) assert.ok(html.includes('data-detail="' + field + '"'));
});

test("appearance event handlers autosave colors and retain the draft through a stale refresh", async () => {
  const h = uiHarness();
  assert.doesNotMatch(h.context.window.ExperienceUI.settingsPanel(), /savePreferences|Сохранить оформление/);
  h.editColor("highlight", "#89abcd");
  assert.equal(h.status.dataset.saveState, "pending");
  assert.equal(h.applied.at(-1).detailColors.highlight, "#89abcd");
  h.context.state.experience.preferences = {...h.defaults};
  h.context.window.ExperienceUI.preferences();
  assert.equal(h.applied.at(-1).detailColors.highlight, "#89abcd");
  assert.match(h.context.window.ExperienceUI.settingsPanel(), /#89ABCD/);
  h.time.next();
  assert.equal(h.requests[0].body.detailColors.highlight, "#89abcd");
  assert.equal(h.status.dataset.saveState, "saving");
  h.requests[0].resolve({ok: true}); await settle();
  assert.equal(h.status.dataset.saveState, "saved");
});

test("individual edits preserve inherited colors and survive a delayed save", async () => {
  const h = uiHarness();
  h.editColor("progress", "#e890ed");
  h.time.next();
  assert.deepEqual(h.requests[0].body.detailColors, {progress: "#e890ed"});
  assert.equal(Object.hasOwn(h.requests[0].body, "surfaceColor"), false);
  h.editColor("sidebar", "#212345");
  h.time.next();
  h.requests[0].resolve({ok: true}); await settle();
  assert.equal(Object.hasOwn(h.requests[1].body, "themeColor"), false);
  assert.deepEqual(h.requests[1].body.detailColors, {progress: "#e890ed", sidebar: "#212345"});
  h.requests[1].resolve({ok: true}); await settle();
  h.click("resetPreferences");
  assert.deepEqual(h.requests[2].body.detailColors, {});
  h.requests[2].resolve({ok: true}); await settle();
});

test("pagehide and hidden visibility flush the pending final color with keepalive", async () => {
  for (const event of ["pagehide", "visibilitychange"]) {
    const h = uiHarness();
    h.editColor("secondaryText", "#aaccee");
    if (event === "pagehide") h.windowEvents.get(event)();
    else { h.context.document.visibilityState = "hidden"; h.emit(event); }
    assert.deepEqual([...h.time.timers.values()].map(timer => timer.delay), [8000], "Only the request timeout remains; no debounce blocks the final write");
    assert.equal(h.requests.length, 1);
    assert.equal(h.requests[0].body.detailColors.secondaryText, "#aaccee");
    assert.equal(h.requests[0].options.keepalive, true);
    h.requests[0].resolve({ok: true}); await settle();
  }
});

test("pagehide sends the final revision immediately even when an older save is unresolved", async () => {
  const h = uiHarness();
  h.editColor("highlight", "#89abcd"); h.time.next();
  h.editColor("highlight", "#cc6688");
  h.windowEvents.get("pagehide")();
  assert.equal(h.requests.length, 2, "The final request must not depend on a destroyed page's promise continuation");
  const first = h.requests[0], latest = h.requests[1];
  assert.equal(first.body.appearanceSession, latest.body.appearanceSession);
  assert.match(latest.body.appearanceSession, /^(?:[a-f\d]{32}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$/);
  assert.ok(latest.body.appearanceRevision > first.body.appearanceRevision);
  assert.equal(latest.body.detailColors.highlight, "#cc6688");
  assert.equal(latest.options.keepalive, true);
  latest.resolve({ok: true}); await settle();
  assert.equal(h.status.dataset.saveState, "saved");
  first.reject(new Error("Old request closed")); await settle();
  assert.equal(h.status.dataset.saveState, "saved", "An obsolete failure does not revert the final checkpoint");
  assert.equal(h.time.timers.size, 0);
  assert.equal(h.applied.at(-1).detailColors.highlight, "#cc6688");
});

test("scale saves immediately, legacy reduced motion does not apply and invalid HEX stays local", async () => {
  const h = uiHarness();
  h.editColor("highlight", '#bad;url(x)');
  assert.equal(h.requests.length, 0);
  assert.equal(h.time.timers.size, 0);
  h.inputs["#highlightHex"].value = "#89abcd";
  h.context.state.experience.preferences.reducedMotion = true;
  h.context.document.body.classList.toggle = (name, value) => {
    if (name === "reduced-motion") assert.equal(value, false);
  };
  h.context.window.ExperienceUI.preferences();
  h.inputs["#uiScale"].value = "120";
  h.emit("change", h.inputs["#uiScale"]);
  assert.equal(h.requests[0].body.scale, 120);
  assert.equal(h.requests[0].body.reducedMotion, false);
  h.requests[0].resolve({ok: true}); await settle();
  h.emit("change", {id: "reducedMotion", checked: true});
  assert.equal(h.requests.length, 1);
});

test("Reset follows an in-flight save and a newer edit follows Reset without a refresh", async () => {
  const h = uiHarness();
  h.editColor("highlight", "#89abcd"); h.time.next();
  h.click("resetPreferences");
  assert.deepEqual(Object.keys(h.applied.at(-1).detailColors), []);
  assert.equal(h.applied.at(-1).accentColor, h.defaults.accentColor);
  h.requests[0].resolve({ok: true}); await settle();
  assert.equal(h.requests.length, 2);
  assert.equal(Object.hasOwn(h.requests[1].body, "theme"), false);
  assert.equal(Object.hasOwn(h.requests[1].body, "accentColor"), false);
  assert.deepEqual(h.requests[1].body.detailColors, {});
  h.editColor("highlight", "#cc6688");
  h.requests[1].resolve({ok: true}); await settle();
  assert.equal(h.requests.length, 3);
  assert.equal(h.requests[2].body.detailColors.highlight, "#cc6688");
  h.requests[2].resolve({ok: true}); await settle();
  assert.equal(h.status.dataset.saveState, "saved");
  assert.equal(h.applied.at(-1).detailColors.highlight, "#cc6688");
});

test("a save failure exposes retry and a successful retry clears the error", async () => {
  const h = uiHarness();
  h.editColor("highlight", "#89abcd"); h.time.next();
  h.requests[0].reject(new Error("Offline")); await settle();
  assert.equal(h.status.dataset.saveState, "error");
  assert.equal(h.retry.hidden, false);
  assert.match(h.status.textContent, /не подтверждено/);
  h.click("retryPreferences");
  assert.equal(h.requests.length, 2);
  assert.equal(h.retry.hidden, true);
  h.requests[1].resolve({ok: true}); await settle();
  assert.equal(h.status.dataset.saveState, "saved");
});

test("native close flush awaits the latest persisted edit and rejects failed acknowledgement", async () => {
  const h = uiHarness();
  await h.context.window.ExperienceUI.flushPreferences();
  assert.equal(h.requests.length, 0);
  h.editColor("highlight", "#89abcd");
  let completed = false;
  const saved = h.context.window.ExperienceUI.flushPreferences().then(() => { completed = true; });
  h.editColor("highlight", "#cc6688");
  h.requests[0].resolve({ok: true}); await settle();
  assert.equal(completed, false);
  assert.equal(h.requests[1].body.detailColors.highlight, "#cc6688");
  h.requests[1].resolve({ok: true}); await saved;
  assert.equal(completed, true);
  assert.equal(h.time.timers.size, 0);
  h.editColor("highlight", "#113355");
  const failed = assert.rejects(h.context.window.ExperienceUI.flushPreferences(), /не подтверждено/);
  h.requests[2].reject(Error("No response")); await failed;
  assert.equal(h.status.dataset.saveState, "error");
});

test("native close flush times out a stalled response without cancelling the pending save", async () => {
  const h = uiHarness();
  h.editColor("highlight", "#89abcd");
  const failed = assert.rejects(h.context.window.ExperienceUI.flushPreferences(), /не подтверждено/);
  assert.equal(h.time.next(), 5000);
  await failed;
  assert.equal(h.status.dataset.saveState, "error");
  assert.equal(h.requests.length, 1);
  h.requests[0].resolve({ok: true}); await settle();
  assert.equal(h.status.dataset.saveState, "saved");
  assert.equal(h.time.timers.size, 0);
});

test("a stalled appearance mutation times out, clears its fetch timer and retries the same safe revision", async () => {
  const h = uiHarness();
  h.editColor("highlight", "#89abcd");
  assert.equal(h.time.next(), 180);
  assert.equal(h.time.next(), 8000);
  await settle();
  assert.equal(h.requests[0].options.signal.aborted, true);
  assert.equal(h.status.dataset.saveState, "error");
  assert.deepEqual([...h.time.timers.values()].map(timer => timer.delay), [1000]);
  h.time.next();
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].body.appearanceRevision, h.requests[0].body.appearanceRevision);
  h.requests[1].resolve({ok: true}); await settle();
  assert.equal(h.status.dataset.saveState, "saved");
  assert.equal(h.time.timers.size, 0);
});

test("font selection previews a single local family and reset clears it without a reload", async () => {
  const h = uiHarness();
  h.inputs["#uiFont"] = {id:"uiFont", value:"DejaVu Sans"};
  const html = h.context.window.ExperienceUI.settingsPanel();
  assert.match(html, /id="uiScale".*id="uiFont".*data-experience="resetPreferences"/s);
  assert.doesNotMatch(html, /reducedMotion|Уменьшить анимацию|appearance-motion/);
  h.emit("change", h.inputs["#uiFont"]);
  const style = h.context.document.documentElement.style;
  assert.equal(style.fontFamily, '"DejaVu Sans", var(--interface-fonts)');
  assert.equal(h.requests[0].body.fontFamily, "DejaVu Sans");
  h.requests[0].resolve({ok:true}); await settle();
  h.editColor("toggle","#7744cc"); h.time.next();
  assert.equal(h.requests[1].body.fontFamily, "DejaVu Sans");
  h.requests[1].resolve({ok:true}); await settle();
  h.click("resetPreferences");
  assert.equal(style.fontFamily, "");
  assert.equal(h.inputs["#uiFont"].value, "");
  assert.equal(h.requests[2].body.fontFamily, "");
  h.requests[2].resolve({ok:true}); await settle();
});
