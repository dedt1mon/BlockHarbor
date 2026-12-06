// Run the production launch controls against delayed, authoritative API replies.
// The browser release smoke separately checks the actual layout and clicks.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const flush = () => new Promise(resolve => setImmediate(resolve));
const response = (data, ok = true) => ({ok, json: async () => data});
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
function element(dataset = {}) {
  return {dataset, disabled: false, hidden: false, innerHTML: "", textContent: "", title: "",
    addEventListener() {}, classList: {toggle() {}}, querySelector() {return this;}};
}
function harness() {
  const polls = [], actions = [], notices = [], delays = [], confirmations = [];
  const play = element(), steam = element(), folders = element();
  const activeCount = element({runningProfile: "one"});
  const rows = [element({runningProfile: "one"}), element({runningProfile: "two"})];
  const dummy = element();
  const context = {
    document: {hidden: false, addEventListener() {},
      querySelector(selector) {return selector === '[data-act="enableSteam"]' ? steam : dummy;},
      querySelectorAll(selector) {
        if (selector === '[data-act="play"]') return [play];
        if (selector === '[data-act="gameRunsFolder"]') return [folders];
        if (selector === '[data-running-profile]') return [activeCount, ...rows];
        return [];
      }},
    window: {addEventListener() {}, scrollTo() {}},
    location: {hash: "#test-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "test-token"}, history: {replaceState() {}},
    setTimeout(_fn, delay) {delays.push(delay); return delays.length;}, clearTimeout() {},
    URLSearchParams, AbortController,
    confirmSteamCompatibility(data) {
      confirmations.push(data.id);
      return Promise.resolve({allowWithoutSteam: false});
    },
    fetch(url, options) {
      assert.equal(options.headers.Authorization, "Bearer test-token");
      if (url === "/api/state") return new Promise(() => {}); // Startup stays independent of the controlled snapshots.
      const pending = deferred();
      if (url === "/api/action") {
        const data = JSON.parse(options.body);
        actions.push({...pending, data});
      } else {
        assert.equal(url, "/api/job");
        polls.push(pending);
      }
      return pending.promise;
    },
    recordNotice: (message, bad) => notices.push({message, bad}),
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8"), context);
  const run = code => vm.runInContext(code, context);
  run(`state = {active:'one', mode:'local', profiles:[{id:'one',name:'First'},{id:'two',name:'Second'}],
    runningProfiles:[], runningCounts:{}, preparingProfiles:[], gameRunning:false, job:{id:'',busy:false}};
    notice = (message,bad) => recordNotice(message,bad);
    showGameExit = () => {};
    showStagedReview = () => {};
    refresh = async () => { updatePlayButtons(); };
    updatePlayButtons();`);
  const state = data => run(`Object.assign(state, ${JSON.stringify(data)}); updatePlayButtons();`);
  async function poll(data) {
    const pending = run("tick()");
    polls.at(-1).resolve(response({id:"", busy:false, ok:true, message:"", gameExit:null,
      runningProfiles:[], runningCounts:{}, preparingProfiles:[], gameRunning:false, ...data}));
    await pending;
  }
  return {run, state, poll, play, steam, folders, activeCount, rows, polls, actions, notices, delays, confirmations};
}

test("same-build Play remains available and live window counts survive 2 to 1 to 0", async () => {
  const h = harness();
  assert.equal(h.play.dataset.label, "Играть");
  assert.equal(h.activeCount.hidden, true);
  assert.equal(h.folders.hidden, true);
  await h.poll({runningProfiles:["one"], runningCounts:{one:2}, gameRunning:true});
  assert.equal(h.play.disabled, false);
  assert.equal(h.play.dataset.label, "Запустить ещё");
  assert.equal(h.activeCount.textContent, "Открыто окон: 2");
  assert.equal(h.rows[0].textContent, "Открыто окон: 2");
  assert.equal(h.rows[1].hidden, true);
  assert.equal(h.steam.disabled, true, "Live build mutation must remain blocked");
  assert.equal(h.folders.hidden, false);
  assert.equal(h.delays.at(-1), 3000, "Live windows should not wait for the idle 15-second poll");
  await h.poll({runningProfiles:["one"], runningCounts:{one:1}, gameRunning:true});
  assert.equal(h.activeCount.textContent, "Открыто окон: 1");
  assert.equal(h.play.dataset.label, "Запустить ещё");
  assert.equal(h.play.disabled, false);
  assert.equal(h.steam.disabled, true);
  assert.equal(h.folders.hidden, false, "A closed extra window must not hide its saved files");
  await h.poll({});
  assert.equal(h.activeCount.hidden, true);
  assert.equal(h.rows[0].hidden, true);
  assert.equal(h.play.dataset.label, "Играть");
  assert.equal(h.play.disabled, false);
  assert.equal(h.steam.disabled, false);
  assert.equal(h.folders.hidden, false);
});

test("running counts and separate-window folders belong to the selected build", async () => {
  const h = harness();
  h.state({runningProfiles:["two"], runningCounts:{two:3}, gameRunning:true});
  assert.equal(h.play.dataset.label, "Играть");
  assert.equal(h.play.disabled, false);
  assert.equal(h.steam.disabled, false);
  assert.equal(h.activeCount.hidden, true);
  assert.equal(h.rows[1].textContent, "Открыто окон: 3");
  assert.equal(h.folders.hidden, true);
  h.activeCount.dataset.runningProfile = "two";
  h.state({active:"two"});
  assert.equal(h.play.dataset.label, "Запустить ещё");
  assert.equal(h.activeCount.textContent, "Открыто окон: 3");
  assert.equal(h.folders.hidden, false);
  const open = h.run("dispatch('gameRunsFolder')");
  assert.deepEqual(h.actions[0].data, {action:"gameRunsFolder", id:"two"});
  h.actions[0].resolve(response({ok:true}));
  await open;
  assert.equal(h.actions.length, 1, "Opening saved files must not start another game");
});

test("preparing reservations do not count as open windows and block repeat preparation", async () => {
  const h = harness();
  await h.poll({runningProfiles:["one"], preparingProfiles:["one"], runningCounts:{}});
  assert.equal(h.activeCount.hidden, true);
  assert.equal(h.play.disabled, true);
  assert.equal(h.play.dataset.label, "Подождите…");
  assert.equal(h.steam.disabled, true);
  await h.run("dispatch('play')");
  assert.equal(h.actions.length, 0);
  await h.poll({runningProfiles:["one"], runningCounts:{one:1}, gameRunning:true});
  assert.equal(h.play.disabled, false);
  await h.poll({id:"settings-job", busy:true, runningProfiles:["one"], runningCounts:{one:1}, gameRunning:true});
  assert.equal(h.play.disabled, true);
  assert.equal(h.activeCount.textContent, "Открыто окон: 1");
  await h.run("dispatch('play')");
  assert.equal(h.actions.length, 0);
});

test("duplicate clicks and an older poll cannot reopen Play before the accepted launch snapshot", async () => {
  const h = harness();
  h.state({runningProfiles:["one"], runningCounts:{one:1}, gameRunning:true});
  const oldPoll = h.run("tick()");
  const launch = h.run("dispatch('play')");
  await h.run("dispatch('play')");
  await flush();
  assert.equal(h.actions.length, 1);
  assert.deepEqual(h.actions[0].data, {action:"play", id:"one", allowWithoutSteam:false});
  assert.equal(h.play.disabled, true);
  h.actions[0].resolve(response({job:"launch-2"}));
  await launch;
  assert.equal(h.run("pendingPlayJob"), "launch-2");
  assert.equal(h.play.disabled, true, "In-flight old poll caused the accepted launch to become clickable");
  h.polls[0].resolve(response({id:"old",busy:false,ok:true,message:"",runningCounts:{one:1},runningProfiles:["one"]}));
  await oldPoll;
  assert.equal(h.play.disabled, true);
  await h.poll({id:"launch-2",busy:true,runningProfiles:["one"],preparingProfiles:["one"],runningCounts:{one:1},gameRunning:true});
  assert.equal(h.play.disabled, true);
  assert.equal(h.run("pendingPlayJob"), "");
  await h.poll({id:"launch-2",busy:false,ok:true,message:"Запущен Minecraft",runningProfiles:["one"],runningCounts:{one:2},gameRunning:true});
  assert.equal(h.play.disabled, false);
  assert.equal(h.play.dataset.label, "Запустить ещё");
  assert.equal(h.activeCount.textContent, "Открыто окон: 2");
  assert.equal(h.actions.length, 1);
});

test("a rejected launch preserves the first window and releases the submission guard for retry", async () => {
  const h = harness();
  h.state({runningProfiles:["one"],runningCounts:{one:1},gameRunning:true});
  const launch = h.run("dispatch('play')");
  await flush();
  h.actions[0].resolve(response({error:"Another operation is running"},false));
  await assert.rejects(launch,/Another operation is running/);
  assert.equal(h.play.disabled,false);
  assert.equal(h.play.dataset.label,"Запустить ещё");
  assert.equal(h.activeCount.textContent,"Открыто окон: 1");
  assert.equal(h.run("playSubmission"),false);
  const retry = h.run("dispatch('play')");
  await flush();
  assert.equal(h.actions.length,2);
  h.actions[1].resolve(response({job:"retry"}));
  await flush();
  h.polls.at(-1).resolve(response({id:"retry",busy:true,ok:false,message:"Preparing",runningCounts:{one:1},runningProfiles:["one"],preparingProfiles:["one"],gameRunning:true}));
  await retry;
  assert.equal(h.play.disabled,true);
});

test("legacy running-profile snapshots still allow another launch without claiming another build", () => {
  const h = harness();
  h.run("delete state.runningCounts; state.runningProfiles=['two']; state.gameRunning=true; updatePlayButtons()");
  assert.equal(h.play.disabled,false);
  assert.equal(h.play.dataset.label,"Играть");
  h.run("state.runningProfiles=['one']; updatePlayButtons()");
  assert.equal(h.play.disabled,false);
  assert.equal(h.play.dataset.label,"Запустить ещё");
});
