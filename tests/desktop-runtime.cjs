// Production desktop runtime behavior without a browser or third-party packages.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const source = fs.readFileSync(path.join(__dirname, "../ui/desktop.js"), "utf8");
const MARKER = "a".repeat(24);
const flush = () => new Promise(setImmediate);
const response = (data = {}, ok = true) => ({ok, json: async () => data});

function harness({fetch: onFetch, noBar = false, popover = true} = {}) {
  const calls = [], notices = [], windowEvents = new Map(), documentEvents = new Map();
  const barEvents = new Map(), mutations = [], timers = new Map(), popoverEvents = [];
  let time = 0, nextTimer = 0;
  const classes = new Set(), dialogs = [];
  const body = {classList: {add: name => classes.add(name)}, append(child) { child.parentElement = this; }};
  const maximize = {title: "Развернуть", attributes: {}, setAttribute(name, value) {this.attributes[name] = value;}};
  const bar = {hidden: true, parentElement: body, popoverOpen: false,
    addEventListener(name, listener) {barEvents.set(name, listener);},
    querySelector(selector) {return selector === '[data-native-window="maximize"]' ? maximize : null;},
    matches(selector) {return selector === ":popover-open" && this.popoverOpen;},
  };
  if (popover) {
    bar.showPopover = () => {bar.popoverOpen = true; popoverEvents.push(["show", bar.parentElement]);};
    bar.hidePopover = () => {bar.popoverOpen = false; popoverEvents.push(["hide", bar.parentElement]);};
  }
  const connection = {hidden: true};
  const window = {addEventListener(name, listener, options) {windowEvents.set(name, {listener, options});}};
  const context = {window, AbortController, DOMException,
    location: {hash: "#test-token"}, sessionStorage: {getItem: () => "stored-token"},
    document: {body,
      querySelector(selector) {return selector === "#windowBar" ? noBar ? null : bar : selector === "#connectionState" ? connection : null;},
      querySelectorAll(selector) {return selector === "dialog[open]" ? dialogs.filter(dialog => dialog.open) : [];},
      addEventListener(name, listener) {documentEvents.set(name, listener);},
    },
    MutationObserver: class {constructor(callback) {mutations.push(callback);} observe() {}},
    setTimeout(callback, delay) {const id = ++nextTimer; timers.set(id, {at: time + delay, callback, delay}); return id;},
    clearTimeout(id) {timers.delete(id);},
    fetch(url, options) {calls.push({url, options}); return (onFetch || (() => Promise.resolve(response())))({url, options, call: calls.length});},
    notice(message, bad) {notices.push({message, bad});},
  };
  vm.createContext(context);
  vm.runInContext(source, context, {filename: "ui/desktop.js"});
  return {ui: window.DesktopUI, window, context, calls, notices, connection, bar, maximize, body, dialogs, classes,
    timers, mutations, popoverEvents, windowEvents,
    async advance(milliseconds) {
      const end = time + milliseconds;
      while (true) {
        const next = [...timers].filter(([, task]) => task.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!next) break;
        time = next[1].at; timers.delete(next[0]); next[1].callback();
        await flush();
      }
      time = end;
      await flush();
    },
    fire(name, values = {}) {
      const event = {ctrlKey: false, metaKey: false, key: "", defaultPrevented: false,
        preventDefault() {this.defaultPrevented = true;}, ...values};
      windowEvents.get(name)?.listener(event);
      return event;
    },
    fireBar(name, values = {}) {
      const event = {button: 0, defaultPrevented: false,
        preventDefault() {this.defaultPrevented = true;}, target: {closest: () => null}, ...values};
      barEvents.get(name)?.(event);
      return event;
    },
    closeDialog(dialog) {dialog.open = false; documentEvents.get("close")?.();},
    dialog() {const dialog = {open: true, append(child) {child.parentElement = this;}}; dialogs.push(dialog); return dialog;},
  };
}

function apiFor(h) {
  const app = fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8");
  const api = app.slice(app.indexOf("async function api("), app.indexOf("const act ="));
  assert.ok(api.includes("async function api("));
  vm.runInContext('const key = "test-token";\n' + api + '\nwindow.testApi = api;', h.context, {filename: "ui/app.js:api"});
  return h.window.testApi;
}

test("read requests retry transient transport failures and remove stale connection warnings on recovery", async () => {
  const h = harness({fetch: ({call}) => call < 3 ? Promise.reject(Error("connection reset")) : Promise.resolve(response({ready: true}))});
  const result = h.ui.request("/api/state", {headers: {Authorization: "Bearer local-token"}});
  await flush();
  assert.equal(h.calls.length, 1);
  assert.equal(h.connection.hidden, false);
  await h.advance(200);
  assert.equal(h.calls.length, 2);
  await h.advance(400);
  assert.equal((await result).ok, true);
  assert.equal(h.calls.length, 3);
  assert.equal(h.connection.hidden, true);
  assert.equal(h.timers.size, 0, "Successful requests must remove timeout timers");
  assert.ok(h.calls.every(call => call.options.headers.Authorization === "Bearer local-token"));
});

test("POST writes are never replayed when the server may have committed before losing its reply", async () => {
  const body = JSON.stringify({action: "deleteBuild", id: "one"});
  const h = harness({fetch: () => Promise.reject(Error("lost reply after write"))});
  await assert.rejects(h.ui.request("/api/action", {method: "POST", body}), error => error.connection && /Проверь результат/.test(error.message));
  assert.equal(h.calls.length, 1);
  assert.equal(h.calls[0].options.body, body);
  assert.equal(h.timers.size, 0);
  assert.equal(h.connection.hidden, false);
});

test("an HTTP validation error is returned to the caller instead of retrying the operation", async () => {
  const result = response({error: "Неверный запрос"}, false);
  const h = harness({fetch: () => Promise.resolve(result)});
  assert.equal(await h.ui.request("/api/feature?action=buildErrors"), result);
  assert.equal(h.calls.length, 1);
  assert.equal(h.timers.size, 0);
  assert.equal(h.connection.hidden, true);
});

test("a caller's abort cancels an active read without retrying or reporting a disconnected launcher", async () => {
  const controller = new AbortController(), reason = Error("View was replaced");
  const h = harness({fetch: ({options}) => new Promise((resolve, reject) => {
    options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true});
  })});
  const pending = h.ui.request("/api/state", {signal: controller.signal});
  const rejected = assert.rejects(pending, error => error === reason);
  controller.abort(reason);
  await rejected;
  assert.equal(h.calls.length, 1);
  assert.equal(h.connection.hidden, true);
  assert.equal(h.timers.size, 0);
});

test("an already cancelled read never calls fetch", async () => {
  const controller = new AbortController(), reason = Error("No longer needed");
  controller.abort(reason);
  const h = harness();
  await assert.rejects(h.ui.request("/api/state", {signal: controller.signal}), error => error === reason);
  assert.equal(h.calls.length, 0);
  assert.equal(h.timers.size, 0);
});

test("cancelling during retry backoff rejects immediately and never dispatches a second request", async () => {
  const controller = new AbortController(), reason = Error("Search replaced");
  const h = harness({fetch: () => Promise.reject(Error("temporary outage"))});
  let completed = false;
  const pending = h.ui.request("/api/state", {signal: controller.signal});
  const rejected = assert.rejects(pending, error => error === reason).then(() => {completed = true;});
  await flush();
  assert.equal(h.calls.length, 1);
  controller.abort(reason);
  await flush();
  assert.equal(completed, true, "Cancellation must not wait for the retry timer");
  await rejected;
  await h.advance(1000);
  assert.equal(h.calls.length, 1);
  assert.equal(h.timers.size, 0);
});

test("stalled state polling times out each attempt and ends with a recoverable connection error", async () => {
  const h = harness({fetch: ({options}) => new Promise((resolve, reject) => {
    options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true});
  })});
  const pending = h.ui.request("/api/job?after=1");
  const rejected = assert.rejects(pending, error => error.connection && /Нет ответа/.test(error.message));
  await h.advance(15000);
  assert.equal(h.calls.length, 1);
  assert.equal(h.calls[0].options.signal.aborted, true);
  assert.equal(h.connection.hidden, false);
  await h.advance(200 + 15000 + 400 + 15000);
  await rejected;
  assert.equal(h.calls.length, 3);
  assert.ok(h.calls.every(call => call.options.signal.aborted));
  assert.equal(h.timers.size, 0);
});

test("state timeouts still apply after headers while a JSON body has stalled", async () => {
  const h = harness({fetch: ({call, options}) => Promise.resolve(call > 1 ? response({ready: true}) : {
    ok: true, json: () => new Promise((resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true});
    }),
  })});
  const pending = apiFor(h)("/api/state");
  await flush();
  assert.equal(h.calls.length, 1);
  await h.advance(15000);
  assert.equal(h.calls[0].options.signal.aborted, true);
  assert.equal(h.connection.hidden, false);
  await h.advance(200);
  assert.deepEqual(await pending, {ready: true});
  assert.equal(h.calls.length, 2);
  assert.equal(h.connection.hidden, true);
  assert.equal(h.timers.size, 0);
});

test("a truncated read response is retried through the production API's body consumer", async () => {
  const h = harness({fetch: ({call}) => Promise.resolve(call > 1 ? response({profiles: []}) : {
    ok: true, json: async () => {throw Error("socket closed before the JSON body finished");},
  })});
  const pending = apiFor(h)("/api/state");
  await flush();
  assert.equal(h.connection.hidden, false);
  await h.advance(200);
  assert.deepEqual(await pending, {profiles: []});
  assert.equal(h.calls.length, 2);
  assert.equal(h.connection.hidden, true);
});

test("a truncated mutation reply is marked ambiguous and never replays the write", async () => {
  const h = harness({fetch: () => Promise.resolve({ok: true, json: async () => {throw Error("incomplete body");}})});
  await assert.rejects(apiFor(h)("/api/action", {method: "POST", body: '{"action":"create"}'}),
    error => error.connection && /Проверь результат/.test(error.message));
  assert.equal(h.calls.length, 1);
  assert.equal(h.timers.size, 0);
});

test("cancelling a read while consuming its body stays silent and prevents retries", async () => {
  const controller = new AbortController(), reason = new DOMException("View closed", "AbortError");
  const h = harness({fetch: ({options}) => Promise.resolve({ok: true, json: () => new Promise((resolve, reject) => {
    options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true});
  })})});
  const pending = apiFor(h)("/api/state", {signal: controller.signal});
  const rejected = assert.rejects(pending, error => error === reason && !error.connection);
  await flush();
  controller.abort(reason);
  await rejected;
  assert.equal(h.calls.length, 1);
  assert.equal(h.connection.hidden, true);
  assert.equal(h.timers.size, 0);
});

test("valid JSON business errors stay outside the transport retry and connection UI", async () => {
  const h = harness({fetch: () => Promise.resolve(response({error: "Недопустимое имя"}, false))});
  await assert.rejects(apiFor(h)("/api/action", {method: "POST"}), error => /Недопустимое имя/.test(error.message) && !error.connection);
  assert.equal(h.calls.length, 1);
  assert.equal(h.connection.hidden, true);
  assert.equal(h.timers.size, 0);
});

test("binary API responses keep their blob consumer and work without the desktop wrapper", async () => {
  const blob = new Uint8Array([137, 80, 78, 71]);
  for (const desktop of [true, false]) {
    const h = harness({fetch: () => Promise.resolve({ok: true, blob: async () => blob,
      json: async () => {throw Error("A PNG must not be decoded as JSON");}})});
    const api = apiFor(h);
    if (!desktop) delete h.window.DesktopUI;
    assert.equal(await api("/api/preview?model=slim"), blob);
    assert.equal(h.calls.length, 1);
    assert.equal(h.calls[0].options.headers.Authorization, "Bearer test-token");
  }
});

test("expected native shutdown suppresses reconnect UI and further read retries", async () => {
  const h = harness({fetch: () => Promise.reject(Error("server stopped"))});
  h.window.BlockHarborClosing = true;
  await assert.rejects(h.ui.request("/api/state"), error => error.connection);
  assert.equal(h.calls.length, 1);
  assert.equal(h.connection.hidden, true);
  assert.equal(h.timers.size, 0);
});

test("frameless native zoom gestures are blocked while ordinary wheel and typing remain usable", () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  assert.equal(h.windowEvents.get("wheel").options.passive, false);
  for (const modifier of ["ctrlKey", "metaKey"]) {
    assert.equal(h.fire("wheel", {[modifier]: true}).defaultPrevented, true);
    for (const key of ["+", "=", "-", "_", "0"]) {
      assert.equal(h.fire("keydown", {key, [modifier]: true}).defaultPrevented, true, key);
    }
  }
  assert.equal(h.fire("wheel").defaultPrevented, false);
  for (const key of ["+", "-", "0", "a", "ArrowDown", "Tab"]) {
    assert.equal(h.fire("keydown", {key}).defaultPrevented, false, key);
  }
  assert.equal(h.fire("keydown", {key: "c", ctrlKey: true}).defaultPrevented, false);
});

test("classic app-window keeps zoom gestures without exposing duplicate window controls", () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: false, marker: MARKER});
  for (const modifier of ["ctrlKey", "metaKey"]) {
    assert.equal(h.fire("wheel", {[modifier]: true}).defaultPrevented, false);
    for (const key of ["+", "=", "-", "_", "0"]) {
      assert.equal(h.fire("keydown", {key, [modifier]: true}).defaultPrevented, false, key);
    }
  }
  assert.equal(h.fire("wheel").defaultPrevented, false);
  assert.equal(h.bar.hidden, true);
  assert.equal(h.classes.has("native-window"), false);
  assert.equal(h.fire("keydown", {key: "r", ctrlKey: true}).defaultPrevented, true);
  assert.equal(h.fire("keydown", {key: "F5"}).defaultPrevented, true);
});

test("classic browser shell never exposes native controls or sends native minimize commands", async () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: false, marker: MARKER});
  await h.ui.control("minimize");
  assert.equal(h.bar.hidden, true);
  assert.equal(h.classes.has("native-window"), false);
  assert.equal(h.calls.length, 0);
  const missing = harness({noBar: true});
  missing.ui.attach({attached: true, customChrome: true, marker: MARKER});
  assert.equal(missing.classes.has("native-window"), false);
});

test("attached titlebar controls preserve their native marker and maximize accessibility label", async () => {
  const h = harness({fetch: ({options}) => Promise.resolve(response({ok: true, maximized: JSON.parse(options.body).command === "maximize"}))});
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  assert.equal(h.bar.hidden, false);
  assert.equal(h.classes.has("native-window"), true);
  assert.equal(h.bar.popoverOpen, true);
  await h.ui.control("maximize");
  assert.deepEqual(JSON.parse(h.calls[0].options.body), {action: "windowControl", command: "maximize", marker: MARKER});
  assert.equal(h.calls[0].options.headers.Authorization, "Bearer test-token");
  assert.equal(h.maximize.attributes["aria-label"], "Восстановить окно");
  await h.ui.control("minimize");
  assert.equal(h.maximize.attributes["aria-label"], "Развернуть");
  h.fire("resize");
  await h.advance(120);
  assert.equal(JSON.parse(h.calls.at(-1).options.body).command, "state");
  assert.equal(h.maximize.attributes["aria-label"], "Развернуть");
});

test("caption mouse input is left to the native drag region without competing HTTP gestures", async () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  assert.equal(h.fireBar("mousedown").defaultPrevented, false);
  h.fireBar("mousedown", {target: {closest: () => ({})}});
  h.fireBar("mousedown", {button: 2});
  h.fireBar("dblclick");
  await flush();
  assert.equal(h.calls.length, 0);
});

test("titlebar stays in the latest modal's top layer and returns to the body after closing", () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  const first = h.dialog();
  h.mutations[0]();
  assert.equal(h.bar.parentElement, first);
  assert.equal(h.bar.popoverOpen, true);
  const second = h.dialog();
  h.mutations[0]();
  assert.equal(h.bar.parentElement, second);
  h.closeDialog(second);
  assert.equal(h.bar.parentElement, first);
  h.closeDialog(first);
  assert.equal(h.bar.parentElement, h.body);
  assert.equal(h.bar.popoverOpen, true);
  assert.equal(h.popoverEvents.filter(([event]) => event === "hide").length, 4);
});

test("close is sent once and a truncated response body keeps the launcher available", async () => {
  const h = harness({fetch: () => Promise.resolve({ok: true, json: async () => {throw Error("lost close reply");}})});
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  await h.ui.control("close");
  assert.equal(h.calls.length, 1);
  assert.equal(JSON.parse(h.calls[0].options.body).command, "close");
  assert.equal(h.window.BlockHarborClosing, false);
  assert.equal(h.notices.length, 1);
  assert.equal(h.notices[0].bad, true);
});

test("native controls remain independent of an in-flight polling read", async () => {
  const controller = new AbortController();
  const h = harness({fetch: ({url, options}) => url === "/api/state" ? new Promise((resolve, reject) => {
    options.signal.addEventListener("abort", () => reject(options.signal.reason), {once: true});
  }) : Promise.resolve(response({ok: true}))});
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  const read = h.ui.request("/api/state", {signal: controller.signal});
  const cancelled = assert.rejects(read, error => error.name === "AbortError");
  await h.ui.control("minimize");
  assert.equal(h.calls.length, 2);
  assert.equal(JSON.parse(h.calls[1].options.body).command, "minimize");
  controller.abort();
  await cancelled;
});

test("native close awaits preference persistence once without delaying minimize or maximize", async () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  let saved, saves = 0;
  h.window.ExperienceUI = {flushPreferences: () => { saves++; return new Promise(resolve => {saved = resolve;}); }};
  const closing = h.ui.control("close");
  await h.ui.control("close");
  assert.equal(saves, 1);
  assert.equal(h.calls.length, 0);
  assert.notEqual(h.window.BlockHarborClosing, true);
  await h.ui.control("minimize");
  await h.ui.control("maximize");
  assert.deepEqual(h.calls.map(call => JSON.parse(call.options.body).command), ["minimize", "maximize"]);
  saved(); await closing;
  assert.equal(JSON.parse(h.calls.at(-1).options.body).command, "close");
  assert.equal(h.window.BlockHarborClosing, true);
  await h.ui.control("close");
  assert.equal(h.calls.length, 3);
});

test("a failed appearance flush keeps the native window open and permits a later close retry", async () => {
  const h = harness();
  h.ui.attach({attached: true, customChrome: true, marker: MARKER});
  h.window.ExperienceUI = {flushPreferences: async () => { throw Error("Сохранение оформления не подтверждено."); }};
  await h.ui.control("close");
  assert.equal(h.calls.length, 0);
  assert.equal(h.window.BlockHarborClosing, false);
  assert.match(h.notices[0].message, /не подтверждено/);
  assert.equal(h.notices[0].bad, true);
  h.window.ExperienceUI.flushPreferences = async () => {};
  await h.ui.control("close");
  assert.equal(h.calls.length, 1);
  assert.equal(JSON.parse(h.calls[0].options.body).command, "close");
});
