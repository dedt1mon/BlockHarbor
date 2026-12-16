// Reproduce asynchronous UI responses with the real production scripts.
// Geometry and click accessibility remain the responsibility of the Chromium suite.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const source = name => fs.readFileSync(path.join(__dirname, "..", "ui", name), "utf8");
const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const response = data => ({ok: true, json: async () => data});

function appHarness({realRefresh = false} = {}) {
  const polls = [], states = [], started = [], observed = [], unread = [], notices = [];
  const dummy = {addEventListener() {}, classList: {toggle() {}}, querySelector() { return dummy; }};
  const context = {
    document: {hidden: false, querySelector: () => dummy, querySelectorAll: () => [], addEventListener() {}},
    window: {addEventListener() {}, scrollTo() {}, DownloadProgressUI: {isActive: () => false, relocate() {}, remember: id => started.push(id), observe: job => observed.push(job.id)}, ExperienceUI: {observeNotifications: value => unread.push(value)}},
    location: {hash: "#test-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "test-token"}, history: {replaceState() {}},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    fetch(url, options) {
      assert.equal(options.headers.Authorization, "Bearer test-token");
      if (url === "/api/state") {
        // The first request belongs to startup and remains independent of the
        // explicitly controlled state refreshes in the regression scenarios.
        const pending = deferred(); states.push(pending); return pending.promise;
      }
      if (url === "/api/action") return Promise.resolve(response({job: "new-job"}));
      assert.equal(url, "/api/job");
      const pending = deferred(); polls.push(pending); return pending.promise;
    },
    refreshed: 0,
    rendered: 0,
    recordNotice: message => notices.push(message),
  };
  vm.createContext(context);
  vm.runInContext(source("app.js"), context, {filename: "ui/app.js"});
  vm.runInContext(`
    state = {profiles: [], job: {id: 'initial', busy: false}};
    notice = message => recordNotice(message);
    backgroundNotice = () => {};
    updatePlayButtons = () => {};
    showGameExit = () => {};
    showStagedReview = () => {};
    render = () => { rendered++; };
    ${realRefresh ? "" : "refresh = async () => { refreshed++; };"}
  `, context);
  return {context, polls, states, started, observed, unread, notices, run: code => vm.runInContext(code, context)};
}

test("home counter distinguishes local and global counts and never leaks into stable", async () => {
  const h = appHarness();
  const summary = {dataset: {}, setAttribute(name, value) { this[name] = value; }};
  const label = {}, count = {};
  const find = h.context.document.querySelector;
  h.context.document.querySelector = id =>
    ({"#onlineSummary": summary, "#onlineLabel": label, "#onlineCount": count})[id] || find(id);
  const report = async online => {
    const poll = h.run("tick()");
    h.polls.at(-1).resolve(response({id: "", busy: false, online}));
    await poll;
  };
  h.run("state.buildProfile='development'; view='home'");
  await report({scope: "global", count: 0});
  assert.equal(summary.hidden, false);
  assert.equal(label.textContent, "Онлайн");
  assert.equal(count.textContent, "0");
  assert.match(summary["aria-label"], /BlockHarbor Development/);
  await report({scope: "local", count: 2});
  assert.equal(label.textContent, "На этом ПК");
  assert.equal(summary.title, "Окна BlockHarbor Development на этом компьютере");
  assert.equal(count.textContent, "2");
  for (const value of [null, -1, 5.5, "<img>"]) {
    await report({scope: "global", count: value});
    assert.equal(count.textContent, "—");
  }
  for (const value of [undefined, {scope: "unknown", count: 8}]) {
    await report(value);
    assert.equal(summary.hidden, true);
  }
  h.run("view='settings'");
  await report({scope: "local", count: 2});
  assert.equal(summary.hidden, true);
  h.run("view='home'; state.buildProfile='stable'");
  await report({scope: "global", count: 5});
  assert.equal(summary.hidden, true);
  assert.equal(h.context.rendered, 0);
  assert.equal(h.context.refreshed, 0);
});

test("live game days update only the selected build widget without rerendering the page", async () => {
  const h = appHarness();
  const renderedActivity = [];
  h.context.window.PlayActivityUI = {update: snapshot => renderedActivity.push(JSON.stringify(snapshot))};
  h.run("state.active = 'first'; view = 'home'");
  const activity = {available: true, profileId: "first", today: "2026-12-02", streakDays: 1,
    days: [{date: "2026-12-02", played: true, anyPlayed: true}]};
  for (const snapshot of [activity, activity, {...activity, profileId: "second", streakDays: 9}]) {
    const pending = h.run("tick()");
    h.polls.at(-1).resolve(response({id: "", busy: false, playActivity: snapshot}));
    await pending;
  }
  assert.equal(renderedActivity.length, 1, "Unchanged or another build's history replaced the widget");
  assert.equal(h.run("state.playActivity.streakDays"), 1);
  assert.equal(h.context.rendered, 0, "Live history reset the whole page");
  assert.equal(h.context.refreshed, 0, "Live history required a full-state request");
  h.run("view = 'settings'");
  const pending = h.run("tick()");
  h.polls.at(-1).resolve(response({id: "", busy: false, playActivity: {...activity, streakDays: 2}}));
  await pending;
  assert.equal(h.run("state.playActivity.streakDays"), 2);
  assert.equal(renderedActivity.length, 1, "Background history touched the settings form");
});

test("an obsolete game-day poll cannot replace a newly accepted operation", async () => {
  const h = appHarness();
  h.run("state.active = 'first'");
  const pending = h.run("tick()");
  await h.run("runJob('installModrinth', {id:'first',items:[{project:'new-project'}]})");
  h.polls[0].resolve(response({id: "old-job", busy: false,
    playActivity: {available: true, profileId: "first", streakDays: 99}}));
  await pending;
  assert.equal(h.run("state.playActivity"), undefined);
});

for (const busy of [false, true]) {
  test(`an old ${busy ? "running" : "completed"} poll cannot replace a newly accepted job`, async () => {
    const h = appHarness();
    const oldPoll = h.run("tick(true)");
    assert.equal(h.polls.length, 1);
    await h.run("runJob('installModrinth', {id:'profile',items:[{project:'new-project',kind:'mods'}]})");
    assert.deepEqual(h.started, ["new-job"]);
    h.polls[0].resolve(response({id: "old-job", busy, ok: true, message: "Old result", notificationUnread: 0}));
    await oldPoll;
    assert.equal(h.run("state.job.id"), "initial", "Stale poll replaced global state.job");
    assert.equal(h.run("lastJob"), "new-job", "Stale poll replaced the accepted job id");
    assert.deepEqual(h.observed, [], "Stale poll reached download progress");
    assert.deepEqual(h.unread, [], "Stale job response also replaced notification state");
    assert.equal(h.context.refreshed, 0);
    const nextPoll = h.run("tick(true)");
    h.polls[1].resolve(response({id: "new-job", busy: false, ok: true, message: "Installed", notificationUnread: 1}));
    await nextPoll;
    assert.equal(h.run("state.job.id"), "new-job");
    assert.equal(h.context.refreshed, 1, "Current completion did not refresh installed content");
    assert.deepEqual(h.observed, ["new-job"]);
    assert.deepEqual(h.unread, [1]);
  });
}

test("a completion paused in its state refresh cannot publish over a newly accepted job", async () => {
  const h = appHarness({realRefresh: true});
  h.run("lastJob = 'old-job'");
  const oldPoll = h.run("tick(true)");
  h.polls[0].resolve(response({id: "old-job", busy: false, ok: true, message: "Old result", notificationUnread: 0}));
  await flush();
  assert.equal(h.states.length, 2, "Completion did not enter the delayed state refresh");
  await h.run("runJob('installModrinth', {id:'profile',items:[{project:'new-project'}]})");
  h.states[1].resolve(response({profiles: [], job: {id: "old-job", busy: false}, nickname: "Stale profile", notificationUnread: 0}));
  await oldPoll;
  assert.equal(h.run("lastJob"), "new-job");
  assert.equal(h.run("state.nickname"), undefined, "Stale full state replaced the current profile");
  assert.equal(h.context.rendered, 0, "Stale state refresh rerendered the new operation");
  assert.deepEqual(h.observed, [], "Old completion reached observers after its delayed refresh");
  assert.deepEqual(h.unread, []);
  const currentPoll = h.run("tick(true)");
  h.polls[1].resolve(response({id: "new-job", busy: false, ok: true, message: "Installed", notificationUnread: 1}));
  await flush();
  h.states[2].resolve(response({profiles: [], job: {id: "new-job", busy: false}, nickname: "Current profile", notificationUnread: 1}));
  await currentPoll;
  assert.equal(h.run("state.nickname"), "Current profile");
  assert.equal(h.context.rendered, 1);
  assert.deepEqual(h.observed, ["new-job"]);
  assert.deepEqual(h.unread, [1]);
});

test("an obsolete poll error cannot replace the new job's notice", async () => {
  const h = appHarness();
  const oldPoll = h.run("tick(true)");
  await h.run("runJob('installModrinth', {id:'profile',items:[{project:'new-project'}]})");
  const currentNotices = [...h.notices];
  h.polls[0].reject(new Error("Old request failed"));
  await oldPoll;
  assert.deepEqual(h.notices, currentNotices);
  assert.equal(h.run("pollError"), "");
  assert.equal(h.run("lastJob"), "new-job");
});

test("completion observers retain the newer full-state job and unread count", async () => {
  const h = appHarness({realRefresh: true});
  // ExperienceUI.mount observes this count during the actual render path.
  h.run("lastJob = 'completed-job'; render = () => { rendered++; window.ExperienceUI.observeNotifications(state.notificationUnread); }");
  const poll = h.run("tick(true)");
  h.polls[0].resolve(response({id: "completed-job", busy: false, ok: true, message: "Done", notificationUnread: 0}));
  await flush();
  h.states[1].resolve(response({profiles: [], job: {id: "current-job", busy: true, message: "Current operation", notificationUnread: 0}, notificationUnread: 1}));
  await poll;
  assert.deepEqual(h.unread, [1, 1], "The old completion or embedded counter hid the newer unread event");
  assert.deepEqual(h.observed, ["current-job"], "Observers reused the pre-refresh completed job");
  assert.equal(h.run("state.job.notificationUnread"), 1);
});

test("startup observes the full state's latest counter instead of its earlier embedded job counter", async () => {
  const h = appHarness({realRefresh: true});
  h.run("render = () => { rendered++; window.ExperienceUI.observeNotifications(state.notificationUnread); }");
  h.states[0].resolve(response({profiles: [], job: {id: "initial", busy: false, notificationUnread: 0}, notificationUnread: 1}));
  await flush();
  assert.deepEqual(h.unread, [1, 1]);
  assert.deepEqual(h.observed, ["initial"]);
});

test("a direct running job poll still advances unread state without a full refresh", async () => {
  const h = appHarness({realRefresh: true});
  h.run("state.notificationUnread = 0");
  const poll = h.run("tick(true)");
  h.polls[0].resolve(response({id: "running-job", busy: true, message: "Downloading", notificationUnread: 2}));
  await poll;
  assert.deepEqual(h.unread, [2]);
  assert.deepEqual(h.observed, ["running-job"]);
  assert.equal(h.states.length, 1, "A running poll unexpectedly fetched the full state");
});

test("a newer running poll supersedes an earlier full-state response for the same job", async () => {
  const h = appHarness({realRefresh: true});
  h.run("render = () => { rendered++; window.ExperienceUI.observeNotifications(state.notificationUnread); }");
  const olderState = h.run("refresh()");
  const currentPoll = h.run("tick(true)");
  h.polls[0].resolve(response({id: "same-job", busy: true, message: "Downloading", notificationUnread: 2}));
  await currentPoll;
  h.states[1].resolve(response({profiles: [], job: {id: "same-job", busy: true, message: "Checking", notificationUnread: 0}, notificationUnread: 0}));
  await olderState;
  assert.equal(h.run("state.job.message"), "Downloading");
  assert.deepEqual(h.unread, [2]);
  assert.equal(h.context.rendered, 0);
});

for (const outcome of ["success", "error"]) {
  test(`a newer full state supersedes an earlier running poll ${outcome} for the same job`, async () => {
    const h = appHarness({realRefresh: true});
    h.run("render = () => { rendered++; window.ExperienceUI.observeNotifications(state.notificationUnread); }");
    const olderPoll = h.run("tick(true)");
    const currentState = h.run("refresh()");
    h.states[1].resolve(response({profiles: [], job: {id: "same-job", busy: true, message: "Downloading", notificationUnread: 2}, notificationUnread: 2}));
    await currentState;
    const notices = [...h.notices];
    if (outcome === "success") h.polls[0].resolve(response({id: "same-job", busy: true, message: "Checking", notificationUnread: 0}));
    else h.polls[0].reject(new Error("Old poll failed"));
    await olderPoll;
    assert.equal(h.run("state.job.message"), "Downloading");
    assert.deepEqual(h.unread, [2]);
    assert.deepEqual(h.observed, []);
    assert.deepEqual(h.notices, notices);
    assert.equal(h.context.rendered, 1);
  });
}

for (const outcome of ["success", "error"]) {
  test(`a navigation ${outcome} captured before a new job preserves that job and the requested destination`, async () => {
    const h = appHarness({realRefresh: true});
    const navigation = h.run("navigateFresh('settings', 'downloads')");
    const accepted = h.run("runJob('installModrinth', {id:'profile',items:[{project:'new-project'}]})");
    await flush();
    h.polls[0].resolve(response({id: "new-job", busy: true, message: "Installing", notificationUnread: 2}));
    await accepted;
    const currentNotices = [...h.notices];
    if (outcome === "success") h.states[1].resolve(response({profiles: [], job: {id: "old-job"}, nickname: "Stale profile", notificationUnread: 0}));
    else h.states[1].reject(new Error("Old navigation request failed"));
    await navigation;
    assert.equal(h.run("state.job.id"), "new-job");
    assert.equal(h.run("state.nickname"), undefined);
    assert.deepEqual(h.unread, [2]);
    assert.deepEqual(h.notices, currentNotices);
    assert.equal(h.run("view"), "settings");
    assert.equal(h.run("settingsSection"), "downloads");
    assert.equal(h.context.rendered, 1, "The current destination was not rendered from the retained state");
  });
}

test("a current navigation failure still reaches its error handler", async () => {
  const h = appHarness({realRefresh: true});
  const navigation = h.run("navigateFresh('settings')");
  h.states[1].reject(new Error("Current request failed"));
  await assert.rejects(navigation, error => error.connection === true && /Нет ответа от приложения/.test(error.message));
  assert.equal(h.run("view"), "home");
  assert.equal(h.context.rendered, 0);
});

for (const [older, newer] of [["refresh()", "refresh()"], ["navigateFresh('settings')", "refresh()"], ["refresh()", "navigateFresh('settings')"]]) {
  test(`a newer ${newer} survives an out-of-order ${older} response in the same job generation`, async () => {
    const h = appHarness({realRefresh: true});
    const previous = h.run(older);
    const current = h.run(newer);
    h.states[2].resolve(response({profiles: [], job: {id: "current-job"}, nickname: "Current profile", notificationUnread: 2}));
    await current;
    h.states[1].resolve(response({profiles: [], job: {id: "previous-job"}, nickname: "Stale profile", notificationUnread: 0}));
    await previous;
    assert.equal(h.run("state.job.id"), "current-job");
    assert.equal(h.run("state.nickname"), "Current profile");
    assert.equal(h.run("state.notificationUnread"), 2);
    assert.equal(h.context.rendered, older === "refresh()" ? 1 : 2);
    if (older !== "refresh()") assert.equal(h.run("view"), "settings");
  });
}

test("partial catalog failures reach the bell once without opening a second dialog", async () => {
  const h = appHarness();
  vm.runInContext(source("batch-install.js"), h.context);
  h.run("lastJob = 'new-job'");
  for (const index of [0, 1]) {
    const poll = h.run("tick(true)");
    h.polls[index].resolve(response({id: "new-job", kind: "catalog-install", ok: false, busy: false, message: "Partial",
      items: [{status: "error", title: "Project", error: "Checksum mismatch"}]}));
    await poll;
  }
  assert.equal(h.notices.filter(message => message.includes("Project — Checksum mismatch")).length, 1);
  assert.equal(h.context.refreshed, 1);
  assert.equal(h.context.window.BatchUI.open, undefined);
});

test("a queued close from the previous modal does not cancel the newly opened scope", () => {
  const h = appHarness();
  const listeners = new Set(), scope = {isConnected: true};
  let cancelled = 0;
  const dialog = {open: true, addEventListener(_type, listener) { listeners.add(listener); }, removeEventListener(_type, listener) { listeners.delete(listener); }};
  h.context.dialogFixture = dialog;
  h.context.scopeFixture = scope;
  h.context.cancelFixture = () => cancelled++;
  h.run("whenDialogClosed(dialogFixture, scopeFixture, cancelFixture)");
  for (const listener of listeners) listener(); // A close queued before this scope opened.
  assert.equal(cancelled, 0);
  assert.equal(listeners.size, 1, "Stale close consumed the scope's actual cleanup listener");
  dialog.open = false;
  for (const listener of listeners) listener();
  assert.equal(cancelled, 1);
  assert.equal(listeners.size, 0);
  dialog.open = true;
  scope.isConnected = false;
  h.run("whenDialogClosed(dialogFixture, scopeFixture, cancelFixture)");
  for (const listener of listeners) listener();
  assert.equal(cancelled, 2, "Detached old scope was not cleaned up");
});

test("a ready command-only wardrobe keeps its literal hint while menu guidance stays hidden", async () => {
  const hint = {hidden: true, textContent: "", innerHTML: ""};
  const wardrobe = {isConnected: true, innerHTML: ""};
  const queries = [];
  let game;
  const context = {
    window: {AppearanceColors: {apply() {}}}, state: {experience: {}}, view: "profile", URLSearchParams,
    document: {addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
      documentElement: {style: {}}, body: {classList: {toggle() {}}}},
    $: selector => selector === "#wardrobe" ? wardrobe : selector === "#gameWardrobeHint" ? hint : null,
    active: () => ({id: "one"}), ic: () => "", esc: String,
    api: async url => {queries.push(url); return {wardrobe: [], gameWardrobe: game};},
    act: () => {throw Error("Viewing a hint must not change the instance");},
  };
  vm.createContext(context);
  vm.runInContext(source("experience.js"), context, {filename: "ui/experience.js"});
  for (const [status, expected] of [
    [{supported: true, ready: true, interaction: "menu", hint: "Open the menu"}, ""],
    [{supported: true, ready: true, interaction: "commands", hint: "Use /skinss skin classic <file.png>"}, "Use /skinss skin classic <file.png>"],
    [{supported: true, ready: false, interaction: "commands", running: true, hint: "Not installed"}, "Для подключения гардероба один раз перезапусти сборку."],
    [{supported: false, ready: false, interaction: "unavailable", hint: "Could not determine the loader"}, "Could not determine the loader"],
  ]) {
    game = status;
    context.window.ExperienceUI.mount();
    await flush();
    assert.equal(hint.textContent, expected);
    assert.equal(hint.hidden, !expected);
    assert.equal(hint.innerHTML, "", "The command placeholder was treated as HTML");
  }
  assert.equal(queries.length, 4);
  assert.ok(queries.every(url => url === "/api/feature?action=experienceState&id=one"));
});

function notificationHarness({delayHistory = false} = {}) {
  const history = deferred(), ack = deferred(), latest = deferred();
  const dot = {hidden: true}, refresh = {hidden: true}, clear = {disabled: true}, error = {};
  const host = {isConnected: true, innerHTML: "", querySelector: selector => selector === "[data-notifications-refresh]" ? refresh : error};
  const bell = {querySelector: () => dot, setAttribute() {}};
  const listeners = {}, actions = [], queries = [], notices = [];
  const context = {
    window: {}, state: {profiles: [], experience: {}}, URLSearchParams,
    document: {
      addEventListener(type, listener) { (listeners[type] ||= []).push(listener); },
      querySelector(selector) { return selector === ".notification-panel" ? host : selector === ".notification-bell" ? bell : selector === "[data-notifications-refresh]" ? refresh : selector === '#dialogHeaderActions [data-experience="clearNotifications"]' ? clear : null; },
    },
    $: () => ({open: true}), modal() {}, active: () => null, ic: () => "", esc: value => String(value), notice: message => notices.push(message),
    api(url) {
      const action = new URL("http://test" + url).searchParams.get("action");
      queries.push(action);
      if (action === "experienceNotifications") return history.promise;
      assert.equal(action, "experienceState");
      return latest.promise;
    },
    act(action, data) { actions.push({action, ...data}); return ack.promise; },
  };
  vm.createContext(context);
  vm.runInContext(source("experience.js"), context, {filename: "ui/experience.js"});
  const snapshot = {items: [{id: 1, created: 1, message: "Shown event", level: "info", read: false}], unread: 1, lastId: 1};
  if (!delayHistory) history.resolve(snapshot);
  function open() {
    listeners.click[0]({target: {closest: () => ({dataset: {experience: "notifications"}})}, preventDefault() {}});
    return flush();
  }
  return {context, dot, refresh, error, actions, queries, notices, history, ack, latest, snapshot, open, observe: context.window.ExperienceUI.observeNotifications};
}

test("reading an unchanged notification snapshot clears the dot without an extra fetch", async () => {
  const h = notificationHarness();
  await h.open();
  assert.equal(h.dot.hidden, false);
  assert.deepEqual(h.actions, [{action: "experienceReadNotifications", throughId: 1}]);
  h.ack.resolve({unread: 0, lastId: 1});
  await flush();
  assert.equal(h.dot.hidden, true);
  assert.deepEqual(h.queries, ["experienceNotifications"]);
});

test("a delayed read ACK cannot hide a new event observed by polling", async () => {
  const h = notificationHarness();
  await h.open();
  h.observe(1); // The server has read event 1 and added a new event 2.
  h.ack.resolve({unread: 0, lastId: 1}); // Response captured before event 2 arrived.
  await flush();
  assert.equal(h.dot.hidden, false, "The stale ACK hid the new event before the refresh");
  assert.equal(h.context.state.notificationUnread, 1);
  assert.deepEqual(h.queries, ["experienceNotifications", "experienceState"]);
  h.latest.resolve({notificationUnread: 1});
  await flush();
  assert.equal(h.dot.hidden, false);
  assert.equal(h.refresh.hidden, false);
});

test("a delayed post-ACK refresh also cannot replace a newer polling observation", async () => {
  const h = notificationHarness();
  await h.open();
  h.observe(1);
  h.ack.resolve({unread: 0, lastId: 1});
  await flush();
  h.observe(2);
  h.latest.resolve({notificationUnread: 0});
  await flush();
  assert.equal(h.context.state.notificationUnread, 2);
  assert.equal(h.dot.hidden, false);
});

test("an old history response does not clear new unread state or acknowledge unseen events", async () => {
  const h = notificationHarness({delayHistory: true});
  await h.open();
  h.observe(2);
  h.history.resolve({items: [], unread: 0, lastId: 0});
  await flush();
  assert.equal(h.context.state.notificationUnread, 2);
  assert.equal(h.dot.hidden, false);
  assert.equal(h.refresh.hidden, false);
  assert.deepEqual(h.actions, []);
});


test("confirmed mod toggle supersedes an older full snapshot without rerendering", async () => {
  const h = appHarness({realRefresh: true});
  h.run("state.active='profile'; state.contents={mods:[{name:'a.jar',size:100},{name:'b.jar',size:200}],shaderpacks:[],resourcepacks:[]}");
  const pending=h.run("refresh()");
  assert.equal(h.run("applyContentChanges('profile','mods',[{previousName:'a.jar',name:'a.jar.disabled',enabled:false,size:100}])"), true);
  h.states.at(-1).resolve(response({active:'profile', profiles:[], job:{id:'',busy:false}, contents:{mods:[{name:'a.jar'},{name:'b.jar'}]}}));
  await pending;
  assert.deepEqual(JSON.parse(h.run("JSON.stringify(state.contents.mods)")), [{name:'b.jar',size:200}]);
  assert.equal(h.context.rendered, 0);
  assert.equal(h.run("applyContentChanges('profile','mods',[{previousName:'a.jar.disabled',name:'a.jar',enabled:true,size:100,icon:'cached-icon'}])"), true);
  assert.deepEqual(JSON.parse(h.run("JSON.stringify(state.contents.mods.map(row=>row.name))")), ['a.jar','b.jar']);
  assert.equal(h.run("state.contents.mods[0].icon"), 'cached-icon');
});

test("mod completion for another profile cannot alter the selected build", () => {
  const h = appHarness();
  h.run("state.active='other'; state.contents={mods:[{name:'stay.jar'}]}");
  assert.equal(h.run("applyContentChanges('profile','mods',[{previousName:'stay.jar',name:'stay.jar.disabled',enabled:false}])"), false);
  assert.deepEqual(JSON.parse(h.run("JSON.stringify(state.contents.mods)")), [{name:'stay.jar'}]);
  assert.equal(h.context.rendered, 0);
});
