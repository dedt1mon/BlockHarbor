const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const settle = () => new Promise(setImmediate);
const plain = value => JSON.parse(JSON.stringify(value));
function harness() {
  const events = {}, windowEvents = {}, requests = [], timers = new Map();
  let tick = 0, time = 0;
  const fields = {};
  for (const [id, value] of Object.entries({mode:"local", ram:"4096", clientId:""})) {
    fields[id] = {id, value,
      validity: {badInput:false}, attrs:{}, setCustomValidity(value) { this.error=value; },
      setAttribute(key,value) { this.attrs[key]=value; }, removeAttribute(key) { delete this.attrs[key]; }};
  }
  for (const id of ["settingsSaveStatus", "settingsSaveRetry", "authAction"])
    fields[id] = {hidden:true, textContent:"", innerHTML:""};
  const context = {AbortController, console,
    setTimeout(fn, delay) { const id=++tick; timers.set(id,{fn,at:time+delay,delay}); return id; },
    clearTimeout(id) { timers.delete(id); },
    document: {visibilityState:"visible", getElementById:id=>fields[id] || null,
      addEventListener(type,fn) { (events[type] ||= []).push(fn); }},
    window: {crypto:{randomUUID:()=>"12345678-1234-1234-1234-123456789abc"},
      addEventListener(type,fn) { (windowEvents[type] ||= []).push(fn); }},
    api(url,options) { return new Promise((resolve,reject)=>requests.push({url,options,data:JSON.parse(options.body),resolve,reject})); },
    bhAppText:value=>value, btn:(...args)=>args.join(" "),
    updateTopUser() { fields.topUserMode = context.state.mode; },
    state:{mode:"local",clientId:"",memory:4096,autoMemory:false,recommendedMemory:6144,
      steamAutoStart:false,account:{name:"Player"},job:{id:"running",busy:true}},
    view:"settings", settingsSection:"general", appliedAppSequence:0, appRequestSequence:0,
  };
  vm.createContext(context);
  for (const file of ["appearance.js", "settings-autosave.js"])
    vm.runInContext(fs.readFileSync(path.join(__dirname,"../ui",file),"utf8"),context);
  const emit = (type,id,value) => {
    const target=fields[id];
    if (typeof value==="boolean") target.checked=value; else if (value!==undefined) target.value=value;
    return (events[type] || []).map(fn=>fn({target}));
  };
  return {context,fields,requests,timers,ui:context.window.SettingsUI,emit,
    event(type) { return (windowEvents[type] || events[type] || []).map(fn=>fn({})); },
    next() { const [id,timer]=[...timers].sort((a,b)=>a[1].at-b[1].at)[0]; timers.delete(id);time=timer.at;timer.fn();return timer.delay; },
    async accept(index, extra={}) { const r=requests[index];r.resolve({ok:true,settingsRevision:r.data.settingsRevision,...extra});await settle(); },
    async fail(index) { requests[index].reject(Error("Offline"));await settle(); },
  };
}
const values = request => Object.fromEntries(Object.entries(request.data).filter(([key])=>!["action","settingsSession","settingsRevision"].includes(key)));

test("typing is debounced, only edited values are persisted, and normal status stays invisible", async()=>{
  const h=harness();
  h.emit("input","ram","6144");h.emit("input","ram","8192");
  assert.equal(h.requests.length,0);assert.equal(h.next(),350);
  assert.deepEqual(values(h.requests[0]),{memory:"8192"});
  assert.equal(h.requests[0].options.keepalive,true);
  await h.accept(0);
  assert.equal(h.context.state.memory,8192);
  assert.equal(h.context.state.job.id,"running");
  assert.equal(h.fields.settingsSaveStatus.hidden,true);
  assert.equal(h.fields.settingsSaveStatus.textContent,"");
  h.emit("change","ram");await settle();assert.equal(h.requests.length,1);
});

test("legacy Steam and skin settings never enter autosave or affect new draft values", async()=>{
  const h=harness();
  for (const id of ["steamAutoStart","skinSharingEnabled"]) {
    for (const enabled of [false,true]) {
      h.context.state[id]=enabled;
      assert.equal(Object.hasOwn(h.ui.values(),id),false);
      h.fields[id]={id,checked:enabled};
      h.emit("change",id,!enabled);
    }
  }
  await h.ui.flushSettings();
  assert.equal(h.requests.length,0);
  h.emit("change","ram","8192");
  assert.deepEqual(values(h.requests[0]),{memory:"8192"});
  await h.accept(0);
});

test("stable privacy choices persist independently and do not reset an earlier refusal", async()=>{
  const h=harness();
  Object.assign(h.context.state,{buildProfile:"stable",privacyControls:true,steamAutoStart:false,skinSharingEnabled:true});
  h.fields.privacySkin={id:"privacySkin",checked:true};
  h.fields.privacySteam={id:"privacySteam",checked:false};
  await h.ui.flushSettings();
  assert.equal(h.requests.length,0);
  h.emit("change","privacySkin",false);
  assert.deepEqual(values(h.requests[0]),{skinSharingEnabled:false});
  await h.accept(0);
  assert.equal(h.context.state.skinSharingEnabled,false);
  h.emit("change","privacySteam",true);
  assert.deepEqual(values(h.requests[1]),{steamAutoStart:true});
  await h.accept(1);
  h.emit("change","ram","8192");
  assert.deepEqual(values(h.requests[2]),{memory:"8192"});
  await h.accept(2);
  assert.equal(h.context.state.skinSharingEnabled,false);
  Object.assign(h.context.state,{buildProfile:"development",privacyControls:false});
  h.emit("change","privacySkin",true);
  await h.ui.flushSettings();
  assert.equal(h.requests.length,3);
});

test("restored checkbox and stale settings responses do not grant automatic mod sharing", async()=>{
  const h=harness();
  Object.assign(h.context.state,{buildProfile:"development",allowPrivateMods:false});
  h.fields.privacyPrivateMods={id:"privacyPrivateMods",checked:true};
  h.ui.mount();
  h.emit("change","ram","6144");
  assert.deepEqual(values(h.requests[0]),{memory:"6144"});
  await h.accept(0,{settings:{memory:"6144",allowPrivateMods:true}});
  h.context.document.visibilityState="hidden";
  h.event("visibilitychange");
  h.event("pagehide");
  await h.ui.flushSettings();
  assert.equal(h.ui.values().allowPrivateMods,false);
  assert.equal(h.requests.length,1);
});

test("only explicit Development checkbox changes allow or revoke private mods", async()=>{
  const h=harness();
  Object.assign(h.context.state,{buildProfile:"development",privacyControls:false});
  assert.equal(h.ui.values().allowPrivateMods, false);
  h.fields.privacyPrivateMods={id:"privacyPrivateMods",checked:true};
  await h.ui.flushSettings();
  assert.equal(h.requests.length,0, "a stale checkbox cannot grant consent on navigation");
  h.emit("change","privacyPrivateMods",true);
  assert.deepEqual(values(h.requests[0]), {allowPrivateMods:true});
  assert.equal(h.ui.values().allowPrivateMods,true);
  h.emit("change","privacyPrivateMods",false);
  await h.accept(0);
  assert.equal(h.ui.values().allowPrivateMods,false);
  assert.deepEqual(values(h.requests[1]), {allowPrivateMods:false});
  await h.accept(1);
  assert.equal(h.context.state.allowPrivateMods,false);
  h.emit("change","ram","8192");
  assert.deepEqual(values(h.requests[2]), {memory:"8192"});
  await h.accept(2);
  Object.assign(h.context.state,{buildProfile:"stable",privacyControls:true});
  h.emit("change","privacyPrivateMods",true);
  await h.ui.flushSettings();
  assert.equal(h.requests.length,3);
  assert.equal(Object.hasOwn(h.ui.values(),"allowPrivateMods"),false);
});

test("profile changes save immediately and queued edits retain every unacknowledged field",async()=>{
  const h=harness();
  h.emit("change","mode","prism");
  assert.deepEqual(values(h.requests[0]),{mode:"prism"});
  h.emit("input","ram","8192");h.emit("change","ram");
  assert.equal(h.requests.length,1);
  assert.equal(h.fields.topUserMode,undefined);
  await h.accept(0);
  assert.deepEqual(values(h.requests[1]),{memory:"8192",mode:"prism"});
  assert.equal(h.fields.topUserMode,"prism");
  await h.accept(1);
  assert.equal(h.context.state.mode,"prism");
  assert.equal(h.context.state.memory,8192);
  assert.equal(h.context.state.account.name,"Player");
});

test("revealing an untouched direct Client ID stays quiet and sign-in still requires it",async()=>{
  const h=harness();
  h.emit("change","mode","direct");
  assert.equal(h.fields.settingsSaveStatus.hidden,true);
  assert.equal(h.requests.length,0);
  await assert.rejects(h.ui.flushSettings(),/Введи Client ID/);
  assert.equal(h.fields.settingsSaveStatus.hidden,false);
  assert.equal(h.fields.clientId.attrs["aria-invalid"],"true");
  assert.equal(h.requests.length,0);
});

test("an incomplete direct Client ID does not block independent memory changes",async()=>{
  const h=harness();
  h.emit("change","mode","direct");h.emit("input","clientId","incomplete");
  assert.equal(h.requests.length,0);
  assert.match(h.fields.settingsSaveStatus.textContent,/UUID/);
  h.emit("input","ram","8192");h.emit("change","ram");
  assert.deepEqual(values(h.requests[0]),{memory:"8192"});
  await h.accept(0);
  assert.equal(h.ui.values().mode,"direct");
  assert.equal(h.ui.values().clientId,"incomplete");
  assert.equal(h.context.state.mode,"local");
  await assert.rejects(h.ui.flushSettings(),/UUID/);
  h.emit("input","clientId","{12345678-ABCD-1234-1234-123456789ABC}");
  const flushed=h.ui.flushSettings();
  const expected={mode:"direct",clientId:"12345678-abcd-1234-1234-123456789abc"};
  assert.deepEqual(values(h.requests[1]),expected);
  await h.accept(1,{settings:expected});await flushed;
  assert.equal(h.fields.topUserMode,"direct");
  assert.equal(h.context.state.mode,"direct");assert.equal(h.context.state.account,null);
});

test("invalid RAM is kept as a draft while valid profile changes persist, and blank RAM returns to automatic",async()=>{
  const h=harness();
  h.emit("input","ram","100");h.emit("change","mode","prism");
  assert.deepEqual(values(h.requests[0]),{mode:"prism"});await h.accept(0);
  assert.equal(h.context.state.memory,4096);assert.equal(h.ui.values().memory,"100");
  await assert.rejects(h.ui.flushSettings(),/1024/);
  h.emit("input","ram","");const flushed=h.ui.flushSettings();
  assert.deepEqual(values(h.requests[1]),{memory:"auto"});await h.accept(1);await flushed;
  assert.equal(h.context.state.autoMemory,true);assert.equal(h.context.state.memory,6144);
  assert.equal(h.fields.ram.attrs["aria-invalid"],"false");
});

test("returning to local mode is possible even with an unfinished hidden Client ID",async()=>{
  const h=harness();h.emit("change","mode","direct");h.emit("input","clientId","broken");
  h.emit("change","mode","local");assert.deepEqual(values(h.requests[0]),{mode:"local"});
  await h.accept(0);await h.ui.flushSettings();assert.equal(h.fields.settingsSaveStatus.hidden,true);
});

test("a rebuilt number input cannot silently turn an unfinished exponent into automatic memory",async()=>{
  const h=harness();h.fields.ram.validity.badInput=true;h.emit("input","ram","");
  assert.equal(h.requests.length,0);
  // A language remount clears the native badInput flag, but is not an edit.
  h.fields.ram.validity.badInput=false;h.ui.mount();h.ui.flushPending();
  assert.equal(h.requests.length,0);await assert.rejects(h.ui.flushSettings(),/1024/);
  h.emit("input","ram","");const flushed=h.ui.flushSettings();
  assert.deepEqual(values(h.requests[0]),{memory:"auto"});await h.accept(0);await flushed;
  assert.equal(h.context.state.autoMemory,true);
});

test("pagehide checkpoints carry unacknowledged edits and an older success cannot roll them back",async()=>{
  const h=harness();h.emit("change","ram","8192");h.emit("input","ram","12288");
  h.emit("change","mode","prism");h.event("pagehide");
  assert.equal(h.requests.length,2);
  assert.deepEqual(values(h.requests[1]),{memory:"12288",mode:"prism"});
  assert.ok(h.requests[1].data.settingsRevision>h.requests[0].data.settingsRevision);
  await h.accept(1);await h.accept(0);
  assert.equal(h.context.state.memory,12288);assert.equal(h.ui.values().memory,"12288");
  assert.equal(h.context.state.mode,"prism");assert.equal(h.fields.settingsSaveStatus.hidden,true);
});

test("late failure of an older checkpoint does not undo a newer acknowledged change",async()=>{
  const h=harness();h.emit("change","ram","8192");h.emit("input","ram","12288");h.event("pagehide");
  await h.accept(1);await h.fail(0);assert.equal(h.context.state.memory,12288);
  assert.equal(h.fields.settingsSaveStatus.hidden,true);assert.equal(h.timers.size,0);
});

test("failed saves retain the edited value, retry twice, then expose explicit retry",async()=>{
  const h=harness();h.emit("change","mode","prism");await h.fail(0);
  assert.equal(h.ui.values().mode,"prism");assert.equal(h.context.state.mode,"local");
  assert.equal(h.fields.settingsSaveStatus.hidden,false);assert.equal(h.fields.settingsSaveRetry.hidden,false);
  assert.equal(h.next(),1000);await h.fail(1);assert.equal(h.next(),2000);await h.fail(2);
  assert.equal(h.timers.size,0);const retry=h.ui.retry();assert.equal(h.requests.length,4);
  await h.accept(3);await retry;assert.equal(h.context.state.mode,"prism");
  assert.equal(h.fields.settingsSaveStatus.hidden,true);assert.equal(h.fields.settingsSaveRetry.hidden,true);
});

test("flush captures an uncommitted editor and resolves only after its persisted acknowledgement",async()=>{
  const h=harness();h.fields.ram.value="8192";let completed=false;
  const flushed=h.ui.flushSettings().then(()=>{completed=true;});
  assert.equal(h.requests.length,1);await settle();assert.equal(completed,false);
  await h.accept(0);await flushed;assert.equal(completed,true);
  assert.equal(h.context.state.memory,8192);assert.equal(h.context.appliedAppSequence,1);
});

test("a newer local draft survives a preceding save and view navigation",async()=>{
  const h=harness();h.emit("change","ram","8192");h.emit("input","ram","12288");
  h.ui.flushPending();h.context.view="home";await h.accept(0);
  assert.equal(h.ui.values().memory,"12288");assert.equal(h.requests.length,2);
  await h.accept(1);h.context.view="settings";h.ui.mount();
  assert.equal(h.context.state.memory,12288);assert.equal(h.fields.settingsSaveStatus.hidden,true);
});
