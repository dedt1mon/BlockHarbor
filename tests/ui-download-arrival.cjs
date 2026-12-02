const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = name => fs.readFileSync(path.join(__dirname, "../ui", name), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));

function element(rect = {left: 0, top: 0, width: 40, height: 40}) {
  const classes = new Set(), attributes = new Map();
  return {rect, classes, attributes, isConnected: true, disabled: false, style: {}, dataset: {},
    classList: {contains: value => classes.has(value), add: value => classes.add(value), remove: value => classes.delete(value)},
    getBoundingClientRect() { return this.rect; },
    setAttribute(name, value) { attributes.set(name, value); },
    removeAttribute(name) { attributes.delete(name); },
    addEventListener() {},
  };
}

function animationHarness() {
  const nodes = [], frames = new Map(), timers = new Map(), listeners = {};
  let sequence = 0, systemReduced = false;
  const folder = element({left: 1000, top: 20, width: 40, height: 40});
  const nativeFolder = element({left: 900, top: 0, width: 0, height: 0});
  const button = element({left: 300, top: 500, width: 40, height: 40});
  const body = element();
  body.append = node => { node.isConnected = true; nodes.push(node); };
  const context = {
    window: {innerWidth: 1440, innerHeight: 900, addEventListener(name, fn) { listeners[name] = fn; },
      matchMedia: () => ({matches: systemReduced})},
    document: {body, hidden: false, addEventListener(name, fn) { listeners[name] = fn; },
      querySelector: selector => selector === ".header-downloads" ? folder : nativeFolder,
      createElement() { const node = element(); node.remove = () => { node.isConnected = false; }; return node; }},
    requestAnimationFrame(fn) { const id = ++sequence; frames.set(id, fn); return id; },
    cancelAnimationFrame(id) { frames.delete(id); },
    setTimeout(fn) { const id = ++sequence; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
  };
  vm.createContext(context);
  vm.runInContext(source("download-arrival.js"), context);
  return {context, folder, nativeFolder, button, body, nodes, frames, timers, listeners,
    ui: context.window.DownloadArrivalUI,
    reduced(value) { systemReduced = value; },
    frame(time) { const current = [...frames.values()]; frames.clear(); for (const fn of current) fn(time); },
    live: () => nodes.filter(node => node.isConnected),
  };
}

test("a receipt starts only on completion, tracks a moved folder and cleans up without taking focus", () => {
  const h = animationHarness(), origin = h.ui.capture(h.button);
  assert.equal(h.live().length, 0);
  h.button.rect.top = 400;
  assert.equal(h.ui.complete(origin), true);
  const node = h.live()[0];
  assert.match(node.style.transform, /320px, 420px/);
  assert.equal(node.attributes.get("aria-hidden"), "true");
  h.frame(10);
  h.frame(300);
  const travelling = node.style.transform;
  assert.doesNotMatch(travelling, /320px, 420px/);
  h.folder.rect = {left: 700, top: 80, width: 40, height: 40};
  h.context.window.innerWidth = 1000;
  h.frame(770);
  assert.match(node.style.transform, /720px, 100px/);
  assert.equal(h.live().length, 0);
  assert.equal(h.frames.size, 0);
  assert.ok(h.folder.classes.has("download-arrival-received"));
  assert.equal(h.timers.size, 1);
});

test("scrolling and replaced source nodes use a bounded origin and the folder's viewport edge", () => {
  const h = animationHarness();
  h.button.rect = {left: 3000, top: 2000, width: 40, height: 40};
  const origin = h.ui.capture(h.button);
  h.button.isConnected = false;
  h.folder.rect.top = -200;
  h.ui.complete(origin);
  const node = h.live()[0];
  assert.match(node.style.transform, /1422px, 882px/);
  h.frame(0); h.frame(760);
  assert.match(node.style.transform, /1020px, 18px/);
  assert.equal(h.live().length, 0);
});

test("native fallback targets its visible Downloads control when the classic folder is hidden", () => {
  const h = animationHarness();
  h.folder.rect = {left: 0, top: 0, width: 0, height: 0};
  h.nativeFolder.rect = {left: 900, top: 0, width: 40, height: 40};
  h.ui.complete(h.ui.capture(h.button));
  const node = h.live()[0];
  h.frame(0); h.frame(760);
  assert.match(node.style.transform, /920px, 20px/);
  assert.ok(h.nativeFolder.classes.has("download-arrival-received"));
  assert.equal(h.folder.classes.size, 0);
});

for (const preference of ["system", "saved"]) test(`${preference} reduced motion uses a static folder receipt`, () => {
  const h = animationHarness();
  if (preference === "system") h.reduced(true);
  else h.body.classes.add("reduced-motion");
  assert.equal(h.ui.complete(h.ui.capture(h.button)), false);
  assert.equal(h.nodes.length, 0);
  assert.equal(h.frames.size, 0);
  assert.ok(h.folder.classes.has("download-arrival-received"));
  for (const fn of h.timers.values()) fn();
  assert.equal(h.folder.classes.size, 0);
});

test("concurrent receipts stay bounded and hiding the page leaves no flight or timers", () => {
  const h = animationHarness();
  for (let i = 0; i < 10; i++) h.ui.complete(h.ui.capture(h.button));
  assert.equal(h.live().length, 6);
  assert.equal(h.frames.size, 6);
  h.frame(0); h.frame(760);
  assert.equal(h.live().length, 0);
  assert.equal(h.timers.size, 1, "Arrivals share one refreshed folder highlight");
  h.ui.complete(h.ui.capture(h.button));
  h.context.document.hidden = true;
  h.listeners.visibilitychange();
  assert.equal(h.live().length, 0);
  assert.equal(h.frames.size, 0);
  assert.equal(h.timers.size, 0);
  assert.equal(h.folder.classes.size, 0);
  assert.equal(h.ui.complete(h.ui.capture(h.button)), false);
});

function actionHarness(kind) {
  const listeners = {}, calls = [], notices = [], arrivals = [], progress = [];
  let resolve, reject;
  const pending = new Promise((yes, no) => { resolve = yes; reject = no; });
  const button = element();
  button.dataset = kind === "build" ? {exportBuild: "profile-a"} : {
    experience: "downloadScreenshot", galleryProfile: "profile-a", galleryName: "My screenshot.png", galleryToken: "token-a",
  };
  const dummy = element(); dummy.open = false;
  const context = {
    document: {hidden: false, querySelector: () => dummy,
      querySelectorAll: selector => selector.includes("data-export-build") || selector === "[data-gallery-profile]" ? [button] : [],
      addEventListener(name, fn) { (listeners[name] ||= []).push(fn); }},
    window: {addEventListener() {}, DownloadArrivalUI: {
      capture(source) { assert.equal(source, button); return {source}; },
      complete(origin) { assert.equal(origin.source, button); arrivals.push("saved"); },
    }, DownloadProgressUI: {begin: () => progress.push("begin"), end: () => progress.push("end")}},
    location: {hash: "", pathname: "/"}, history: {replaceState() {}},
    sessionStorage: {getItem: () => "token", setItem() {}}, CSS: {escape: value => value},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    fetch(url, options) {
      if (url === "/api/state") return new Promise(() => {});
      calls.push({url, data: JSON.parse(options.body)});
      return pending.then(data => ({ok: true, json: async () => data}));
    },
    recordNotice(message, bad) { notices.push({message, bad}); },
  };
  vm.createContext(context);
  vm.runInContext(source("app.js"), context);
  vm.runInContext(`state = {profiles: [{id:'profile-a',name:'My build',loader:'fabric'}],
    active:'profile-a', deletedProfiles: [], job: {}};
    view = 'profile'; notice = (message, bad) => recordNotice(message, bad);`, context);
  if (kind === "screenshot") vm.runInContext(source("experience.js"), context);
  return {button, calls, notices, arrivals, progress, resolve, reject,
    async click() {
      const event = {target: {closest: selector => selector === "button" || selector === "[data-experience]" ? button : null}, preventDefault() {}};
      const work = listeners.click.map(fn => fn(event));
      return Promise.all(work);
    }};
}

for (const kind of ["build", "screenshot"]) {
  test(`${kind} save uses its real handler, waits for receipt and stays out of notification history`, async () => {
    const h = actionHarness(kind), action = h.click();
    await flush();
    assert.equal(h.calls.length, 1);
    assert.equal(h.button.disabled, true);
    await h.click();
    assert.equal(h.calls.length, 1, "A disabled action was submitted twice");
    assert.equal(h.arrivals.length, 0, "The animation ran before native save acknowledgement");
    h.resolve(kind === "build" ? {saved: true, name: "build.zip"} : {ok: true, name: "My screenshot.png"});
    await action; await flush();
    assert.deepEqual(h.arrivals, ["saved"]);
    assert.deepEqual(h.notices, []);
    assert.equal(h.button.disabled, false);
    assert.equal(h.calls[0].url, kind === "build" ? "/api/build-export" : "/api/action");
    if (kind === "build") assert.equal(h.calls[0].data.saveToDownloads, true);
    else assert.equal(h.calls[0].data.action, "experienceDownloadScreenshot");
  });
  test(`${kind} save failure retains error feedback without a success animation`, async () => {
    const h = actionHarness(kind), action = h.click();
    h.resolve(kind === "build" ? {saved: false} : {ok: false});
    await action; await flush();
    assert.equal(h.arrivals.length, 0);
    assert.equal(h.notices.length, 1);
    assert.equal(h.notices[0].bad, true);
    assert.match(h.notices[0].message, /не подтвердил сохранение/);
    assert.equal(h.button.disabled, false);
    if (kind === "build") assert.deepEqual(h.progress, ["begin", "end"]);
  });
}
