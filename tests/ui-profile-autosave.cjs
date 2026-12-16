const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const settle = () => new Promise(setImmediate);
const plain = value => JSON.parse(JSON.stringify(value));
function harness() {
  const events = {}, windowEvents = {}, requests = [], timers = new Map();
  let tick = 0, time = 0, recordStateReads = false;
  const fields = {};
  function field(id, value = "") {
    return {id, value, hidden: false, disabled: false, textContent: "", innerHTML: "", attrs: {}, dataset: {},
      addEventListener(type, fn) { (events[id + ":" + type] ||= []).push(fn); },
      closest() { return null; }, classList: {toggle() {}},
      setCustomValidity(value) { this.error = value; },
      setAttribute(key, value) { this.attrs[key] = value; }, removeAttribute(key) { delete this.attrs[key]; }};
  }
  for (const [id, value] of Object.entries({nick: "Player", realName: "", skinModel: "classic", topUser: ""}))
    fields[id] = field(id, value);
  for (const id of ["profileSaveStatus", "profileSaveRetry", "profileSkinFilename", "skinPick", "filePick", "buildZipPick", "dialogClose", "dialog"])
    fields[id] = field(id);
  const dummy = field("dummy");
  const context = {AbortController, URLSearchParams, console,
    setTimeout(fn, delay) { const id = ++tick; timers.set(id, {fn, at: time + delay, delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    document: {hidden: false, visibilityState: "visible", getElementById: id => fields[id] || null,
      querySelector(selector) { return fields[selector.slice(1)] || (selector.startsWith("#") ? null : dummy); },
      querySelectorAll() { return []; },
      addEventListener(type, fn) { (events[type] ||= []).push(fn); }},
    window: {crypto: {randomUUID: () => "12345678-1234-1234-1234-123456789abc"}, scrollTo() {},
      addEventListener(type, fn) { (windowEvents[type] ||= []).push(fn); }},
    location: {hash: "#fixture-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "fixture-token"}, history: {replaceState() {}},
    fetch(url, options) {
      if (url === "/api/state" && !recordStateReads) return new Promise(() => {});
      return new Promise((resolve, reject) => {
        const query = new URLSearchParams(url.split("?")[1]);
        const request = {url, options, query, data: url === "/api/action" ? JSON.parse(options.body) : Object.fromEntries(query), resolve, reject};
        requests.push(request);
        options.signal?.addEventListener("abort", () => reject(Object.assign(Error("Aborted"), {name: "AbortError"})));
      });
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8"), context);
  const run = code => vm.runInContext(code, context);
  run(`state = {nickname:'Player',model:'classic',realName:'',account:'',mode:'local',skin:false,
    profiles:[],active:null,skinSharingEnabled:false,job:{id:'download',busy:true}};
    view='profile'; preview = async () => {}; render = () => window.ProfileUI?.mount();`);
  for (const file of ["appearance.js", "profile-autosave.js"])
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui", file), "utf8"), context);
  const ui = context.window.ProfileUI;
  ui.mount();
  return {context, fields, requests, timers, ui, run,
    recordStateReads() { recordStateReads = true; },
    clickExperience(skin) {
      const target = {dataset: {experience: "useSkin", skin}, disabled: false,
        closest(selector) { return selector === "[data-experience]" ? this : null; }};
      return (events.click || []).map(fn => fn({target, preventDefault() {}}));
    },
    emit(type, id, value) {
      const target = fields[id];
      if (value !== undefined) target.value = value;
      return (events[type] || []).map(fn => fn({target}));
    },
    event(type) { return (windowEvents[type] || events[type] || []).map(fn => fn({})); },
    next() { const [id, timer] = [...timers].sort((a, b) => a[1].at - b[1].at)[0]; timers.delete(id); time = timer.at; timer.fn(); return timer.delay; },
    async accept(index, extra = {}) {
      const request = requests[index];
      const profile = Object.fromEntries(Object.entries(request.data).filter(([name]) => ["nickname", "realName", "model"].includes(name)));
      if (request.options.body) profile.skin = true;
      request.resolve({ok: true, json: async () => ({ok: true, profileRevision: Number(request.data.profileRevision), profile, ...extra}), blob: async () => ({})});
      await settle();
    },
    async fail(index, message = "Disk unavailable", {connection = false} = {}) {
      if (connection) requests[index].reject(Error(message));
      else requests[index].resolve({ok: false, json: async () => ({error: message})});
      await settle();
    },
  };
}
const changed = request => Object.fromEntries(Object.entries(request.data).filter(([name]) => ["nickname", "realName", "model"].includes(name)));

test("nickname typing is debounced, partial, silent and independent of a running download", async () => {
  const h = harness();
  h.emit("input", "nick", "New"); h.emit("input", "nick", "NewPlayer");
  assert.equal(h.requests.length, 0); assert.equal(h.next(), 350);
  assert.deepEqual(changed(h.requests[0]), {nickname: "NewPlayer"});
  assert.equal(h.requests[0].data.skinDestination, "profile");
  assert.equal(h.requests[0].options.keepalive, true);
  await h.accept(0);
  assert.equal(h.run("state.nickname"), "NewPlayer");
  assert.equal(h.run("state.job.id"), "download");
  assert.equal(h.run("state.skinSharingEnabled"), false);
  assert.equal(h.fields.profileSaveStatus.hidden, true);
  assert.equal(h.fields.profileSaveRetry.hidden, true);
  assert.equal(h.fields.topUser.textContent, "NewPlayer");
});

test("invalid names remain editable while a valid model or real name saves independently", async () => {
  const h = harness();
  h.emit("input", "nick", "!");
  h.emit("change", "skinModel", "slim");
  assert.deepEqual(changed(h.requests[0]), {model: "slim"});
  await h.accept(0);
  assert.equal(h.run("state.nickname"), "Player");
  assert.equal(h.run("characterDraft().nickname"), "!");
  assert.match(h.fields.profileSaveStatus.textContent, /Ник должен/);
  await assert.rejects(h.ui.flushProfile(), /Ник должен/);
  h.emit("input", "nick", "ValidName");
  h.emit("change", "realName", "OfficialName");
  assert.deepEqual(changed(h.requests[1]), {nickname: "ValidName", realName: "OfficialName"});
  await h.accept(1); await h.ui.flushProfile();
  assert.equal(h.fields.profileSaveStatus.hidden, true);
});

test("edits during an unresolved write are saved next and cannot be overwritten by refresh", async () => {
  const h = harness();
  h.emit("change", "nick", "FirstName");
  h.emit("input", "nick", "FinalName"); h.emit("change", "skinModel", "slim");
  h.run("state.nickname='StaleName'; characterDraft()");
  assert.equal(h.run("characterDraft().nickname"), "FinalName");
  assert.equal(h.requests.length, 1);
  await h.accept(0);
  assert.equal(h.requests.length, 2);
  assert.deepEqual(changed(h.requests[1]), {nickname: "FinalName", model: "slim"});
  assert.equal(h.run("characterDraft().nickname"), "FinalName");
  await h.accept(1); await h.ui.flushProfile();
  assert.equal(h.run("state.nickname"), "FinalName");
  assert.equal(h.run("state.model"), "slim");
});

test("pagehide checkpoints are cumulative and a late response cannot roll back the saved identity", async () => {
  const h = harness();
  h.emit("change", "nick", "FirstName"); h.emit("input", "nick", "FinalName");
  h.emit("change", "skinModel", "slim"); h.event("pagehide");
  assert.equal(h.requests.length, 2);
  assert.deepEqual(changed(h.requests[1]), {nickname: "FinalName", model: "slim"});
  assert.ok(Number(h.requests[1].data.profileRevision) > Number(h.requests[0].data.profileRevision));
  await h.accept(1); await h.accept(0);
  assert.equal(h.run("state.nickname"), "FinalName");
  assert.equal(h.run("state.model"), "slim");
  assert.equal(h.fields.profileSaveStatus.hidden, true);
});

test("different PNG selections with identical names retain their order and latest file", async () => {
  const h = harness(), first = {name: "skin.png", size: 1000}, second = {name: "skin.png", size: 1000};
  const firstPick = h.ui.pickFile(first);
  await h.accept(0); await firstPick;
  assert.equal(h.requests[1].options.body, first);
  const secondPick = h.ui.pickFile(second);
  await h.accept(2); await secondPick;
  assert.equal(h.requests.length, 3, "The second validated PNG waits for the first write");
  await h.accept(1);
  assert.equal(h.requests[3].options.body, second);
  assert.equal(h.run("characterDraft().file"), second);
  await h.accept(3);
  assert.equal(h.run("characterDraft().file"), null);
  assert.equal(h.run("state.skin"), true);
});

test("a rejected PNG preserves the existing valid draft and a validation outage can retry the selected file", async () => {
  const h = harness(), file = {name: "chosen.png", size: 70000};
  const failed = h.ui.pickFile(file);
  await h.fail(0, "Disconnected", {connection: true}); await failed;
  assert.equal(h.run("characterDraft().file"), null);
  assert.equal(h.fields.profileSaveRetry.hidden, false);
  await assert.rejects(h.ui.flushProfile(), /Нет ответа/);
  const retry = h.ui.retry(); await h.accept(1); await retry;
  assert.equal(h.requests[2].options.body, file);
  assert.equal(h.requests[2].options.keepalive, false);
  await h.accept(2);
  const invalid = h.ui.pickFile({name: "bad.png", size: 100});
  await h.fail(3, "Invalid PNG"); await invalid;
  assert.equal(h.run("state.skin"), true);
  assert.equal(h.run("characterDraft().file"), null);
  assert.equal(h.fields.profileSaveStatus.textContent, "Invalid PNG");
});

test("failed persistence keeps its PNG and retries without requiring a new file selection", async () => {
  const h = harness(), file = {name: "skin.png", size: 1000};
  const picked = h.ui.pickFile(file); await h.accept(0); await picked;
  await h.fail(1); assert.equal(h.run("characterDraft().file"), file);
  assert.equal(h.next(), 1000); await h.fail(2);
  assert.equal(h.next(), 2000); await h.fail(3);
  assert.equal(h.timers.size, 0); assert.equal(h.fields.profileSaveRetry.hidden, false);
  const retry = h.ui.retry(); assert.equal(h.requests[4].options.body, file);
  await h.accept(4); await retry;
  assert.equal(h.run("characterDraft().file"), null);
  assert.equal(h.fields.profileSaveStatus.hidden, true);
});

test("flush waits for the acknowledged final edit and fails within a bounded time on a stalled request", async () => {
  const h = harness(); h.fields.nick.value = "CapturedName";
  let finished = false;
  const flush = h.ui.flushProfile().then(() => { finished = true; });
  await settle(); assert.equal(finished, false);
  assert.deepEqual(changed(h.requests[0]), {nickname: "CapturedName"});
  await h.accept(0); await flush; assert.equal(finished, true);
  h.emit("change", "nick", "PendingName");
  const stalled = assert.rejects(h.ui.flushProfile(), /Не удалось сохранить/);
  // Abort the transport at 8 seconds; the draft stays available for retry.
  assert.equal(h.next(), 8000); await settle();
  assert.match(h.requests[2].url, /^\/api\/profile-receipt\?/);
  assert.equal(h.requests[2].options.method, undefined);
  await h.accept(2, {ok: false});
  await stalled;
  assert.equal(h.run("characterDraft().nickname"), "PendingName");
  assert.equal(h.run("state.nickname"), "CapturedName");
});

test("wardrobe operations wait for autosave and later typing is saved after the selected skin", async () => {
  const h = harness(); h.emit("change", "nick", "BeforeWardrobe");
  let release, entered = false;
  const operation = h.ui.withSavedProfile(async () => {
    entered = true;
    await new Promise(resolve => { release = resolve; });
    h.run("state.skin=true; state.model='slim'; profileDraft.model='slim'; profileDraft.dirty.model=false;");
  });
  await settle(); assert.equal(entered, false);
  await h.accept(0); assert.equal(entered, true);
  h.emit("input", "nick", "AfterWardrobe");
  assert.equal(h.requests.length, 1);
  release(); await operation;
  assert.deepEqual(changed(h.requests[1]), {nickname: "AfterWardrobe"});
  await h.accept(1);
  assert.equal(h.run("state.model"), "slim");
  assert.equal(h.run("state.nickname"), "AfterWardrobe");
});

test("the character header contains the picker and neither a manual save nor empty action placeholder", () => {
  const h = harness(), markup = h.run("profile()");
  assert.match(markup, /class="profile-heading"><h3>Мой персонаж<\/h3><button[^>]*data-act="pickSkin"/);
  assert.doesNotMatch(markup, /data-act="saveProfile"|Сохранить все параметры|useFabricSkin/);
  assert.match(markup, /id="profileSaveStatus"[^>]*hidden/);
});

test("native Close waits for the actual profile receipt and stays open after a failed save", async () => {
  for (const success of [true, false]) {
    const h = harness();
    h.context.document.body = {classList: {add() {}}};
    h.fields.windowBar = {hidden: true, parentElement: h.context.document.body,
      addEventListener() {}, querySelector() { return null; }};
    h.context.MutationObserver = class { observe() {} };
    h.run("notice = () => {}");
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/desktop.js"), "utf8"), h.context);
    h.context.window.DesktopUI.attach({attached: true, customChrome: true, marker: "a".repeat(24)});
    h.emit("change", "nick", "CloseSavedName");
    const closing = h.context.window.DesktopUI.control("close");
    await settle(); assert.equal(h.requests.length, 1);
    if (success) {
      await h.accept(0);
      assert.equal(h.requests.length, 2);
      assert.equal(h.requests[1].data.action, "windowControl");
      assert.equal(h.requests[1].data.command, "close");
      await h.accept(1); await closing;
      assert.equal(h.run("state.nickname"), "CloseSavedName");
      assert.equal(h.context.window.BlockHarborClosing, true);
    } else {
      await h.fail(0); await closing;
      assert.equal(h.requests.length, 1);
      assert.equal(h.context.window.BlockHarborClosing, false);
      assert.equal(h.run("characterDraft().nickname"), "CloseSavedName");
      assert.equal(h.fields.profileSaveRetry.hidden, false);
    }
  }
});

test("the real wardrobe handler preserves a newer job/account and subsequent nickname edits", async () => {
  const h = harness();
  h.run("notice = () => {}");
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/experience.js"), "utf8"), h.context);
  h.emit("change", "nick", "BeforeWardrobe");
  h.clickExperience("saved-skin");
  await settle(); assert.equal(h.requests.length, 1);
  await h.accept(0);
  assert.deepEqual(h.requests[1].data, {action: "experienceUseSkin", skin: "saved-skin"});
  h.recordStateReads(); await h.accept(1);
  assert.equal(h.requests[2].url, "/api/state");
  h.run("state.job={id:'newer-download',busy:true}; state.account='CurrentAccount'; appliedAppSequence=++appRequestSequence");
  h.emit("input", "nick", "AfterWardrobe");
  assert.equal(h.requests.length, 3);
  h.requests[2].resolve({ok: true, json: async () => ({skin: true, model: "slim", nickname: "BeforeWardrobe",
    account: "OldAccount", job: {id: "old-job", busy: false}})});
  await settle();
  assert.equal(h.run("state.job.id"), "newer-download");
  assert.equal(h.run("state.account"), "CurrentAccount");
  assert.equal(h.run("state.model"), "slim");
  assert.equal(h.run("state.skin"), true);
  assert.deepEqual(changed(h.requests[3]), {nickname: "AfterWardrobe"});
  await h.accept(3);
  assert.equal(h.run("state.nickname"), "AfterWardrobe");
});

test("an exact read-back of the persisted skin clears a lost reply without another upload", async () => {
  const h = harness(), file = {name:"mine.png",size:1024};
  const picked = h.ui.pickFile(file); await h.accept(0); await picked;
  await h.fail(1, "lost", {connection:true});
  assert.match(h.requests[2].url, /^\/api\/profile-receipt\?/);
  assert.equal(h.requests[2].options.method, undefined);
  assert.equal(h.run("characterDraft().file"), file);
  await h.accept(2, {profileSession:h.requests[1].data.profileSession, profile:{skin:true,model:"classic"}});
  await h.ui.flushProfile();
  assert.equal(h.requests.length, 3);
  assert.equal(h.run("characterDraft().file"), null);
  assert.equal(h.fields.profileSaveStatus.hidden, true);
});
test("unconfirmed or stale receipts keep the edit and retry reads only", async () => {
  const h = harness(), file = {name:"mine.png",size:1024};
  const picked = h.ui.pickFile(file); await h.accept(0); await picked;
  await h.fail(1, "lost", {connection:true});
  await h.accept(2, {ok:false});
  assert.equal(h.next(),1000);
  assert.equal(h.requests[3].options.method, undefined);
  await h.accept(3, {profileSession:"stale",profile:{skin:true,model:"classic"}});
  assert.equal(h.run("characterDraft().file"),file);
  assert.equal(h.fields.profileSaveRetry.hidden, false);
  assert.equal(h.next(),2000);
  await h.accept(4, {profileSession:h.requests[1].data.profileSession, profile:{skin:true,model:"classic"}});
  assert.equal(h.run("characterDraft().file"),null);
  assert.equal(h.requests.filter(x=>x.options.body === file).length,2);
});
test("an uncertain wardrobe mutation can only be confirmed by the same save identifier and name", async () => {
  const h = harness(), input={value:"  Пример  "}, button={disabled:false};
  const form = {isConnected:true,querySelector:s=>s==="#wardrobeName"?input:button};
  h.context.form = form;
  h.run("notice = (message, danger) => { window.lastDanger = Boolean(danger) }");
  const src=fs.readFileSync(path.join(__dirname,"../ui/experience.js"),"utf8");
  h.run(src.replace("  function wardrobe() {","  bindWardrobeSave(form); function wardrobe() {"));
  const first=form.onsubmit({preventDefault(){}});
  await form.onsubmit({preventDefault(){}});
  await settle();
  assert.equal(h.requests.length,1);
  const {saveId,name}=h.requests[0].data;
  assert.equal(name,"Пример");
  await h.fail(0,"lost",{connection:true});
  assert.equal(h.requests[1].data.action,"experienceSkinReceipt");
  await h.accept(1,{saveId:"old",name}); await first;
  assert.equal(h.context.window.lastDanger,true);
  assert.equal(button.disabled,false);
  const retry=form.onsubmit({preventDefault(){}});
  await settle();
  assert.equal(h.requests[2].options.method,undefined);
  await h.accept(2,{saveId,name}); await retry;
  assert.equal(h.context.window.lastDanger,false);
  assert.equal(h.requests.filter(x=>x.options.method==="POST").length,1);
});

test("even tiny picker files are uploaded without fetch keepalive and a fast wardrobe click waits for the PNG", async () => {
  const h = harness(), file = {name:"classic.png",size:210};
  const picked = h.ui.pickFile(file);
  let saved = false;
  const save = h.ui.withSavedProfile(() => { saved = true; });
  await h.accept(0); await picked;
  assert.equal(h.requests[1].options.body, file);
  assert.equal(h.requests[1].options.keepalive, false);
  assert.equal(saved, false);
  await h.accept(1); await save;
  assert.equal(saved, true);
  assert.equal(h.run("state.skin"), true);
  assert.equal(h.run("characterDraft().file"), null);
});

test("explicit retry of a missing skin resends the same file under its original revision and verifies a duplicate", async () => {
  const h = harness(), file = {name:"again.png",size:1000};
  const picked = h.ui.pickFile(file); await h.accept(0); await picked;
  await h.fail(1,"lost",{connection:true});
  await h.accept(2,{ok:false});
  assert.equal(h.fields.profileSaveRetry.hidden,false);
  const retry=h.ui.retry();
  assert.equal(h.requests[3].url,h.requests[1].url);
  assert.equal(h.requests[3].options.body,file);
  assert.equal(h.requests[3].options.keepalive,false);
  await h.accept(3,{ignored:true});
  assert.equal(h.requests[4].url,h.requests[2].url);
  assert.equal(h.run("characterDraft().file"),file);
  await h.accept(4,{profileSession:h.requests[1].data.profileSession,profile:{model:"classic",skin:true}});
  await retry;
  assert.equal(h.run("characterDraft().file"),null);
  assert.equal(h.fields.profileSaveRetry.hidden,true);
});

test("a missing wardrobe receipt allows manual retry with the same saveId", async () => {
  const h=harness(), input={value:"Тест"}, button={disabled:false};
  const form={isConnected:true,querySelector:s=>s==="#wardrobeName"?input:button};
  h.context.form=form;
  h.run("notice = (message, danger) => { window.lastDanger = Boolean(danger) }");
  const src=fs.readFileSync(path.join(__dirname,"../ui/experience.js"),"utf8");
  h.run(src.replace("  function wardrobe() {","  bindWardrobeSave(form); function wardrobe() {"));
  const first=form.onsubmit({preventDefault(){}});
  await settle();
  const {saveId,name}=h.requests[0].data;
  await h.fail(0,"lost",{connection:true});
  await h.accept(1,{ok:false}); await first;
  assert.equal(button.disabled,false);
  assert.equal(h.context.window.lastDanger,true);
  const retry=form.onsubmit({preventDefault(){}});
  await settle();
  assert.equal(h.requests[2].options.method,"POST");
  assert.deepEqual(h.requests[2].data,h.requests[0].data);
  await h.accept(2,{saveId,name}); await retry;
  assert.equal(h.context.window.lastDanger,false);
});
