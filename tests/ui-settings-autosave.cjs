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
  for (const [id, value] of Object.entries({mode:"local", ram:"4096", clientId:"", steamAutoStart:false, skinSharingEnabled:true})) {
    fields[id] = {id, value: typeof value === "string" ? value : "on", checked: value === true,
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
    state:{mode:"local",clientId:"",memory:4096,autoMemory:false,recommendedMemory:6144,
      steamAutoStart:false,skinSharingEnabled:true,account:{name:"Player"},job:{id:"running",busy:true}},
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

test("switches save immediately and queued edits retain every unacknowledged field",async()=>{
  const h=harness();
  h.emit("change","steamAutoStart",true);
  assert.deepEqual(values(h.requests[0]),{steamAutoStart:true});
  h.emit("input","ram","8192");h.emit("change","skinSharingEnabled",false);
  assert.equal(h.requests.length,1);
  await h.accept(0);
  assert.deepEqual(values(h.requests[1]),{memory:"8192",steamAutoStart:true,skinSharingEnabled:false});
  await h.accept(1);
  assert.equal(h.context.state.steamAutoStart,true);
  assert.equal(h.context.state.skinSharingEnabled,false);
  assert.equal(h.context.state.account.name,"Player");
});

test("an incomplete direct Client ID does not block independent privacy or memory changes",async()=>{
  const h=harness();
  h.emit("change","mode","direct");h.emit("input","clientId","incomplete");
  assert.equal(h.requests.length,0);
  assert.match(h.fields.settingsSaveStatus.textContent,/UUID/);
  h.emit("input","ram","8192");h.emit("change","skinSharingEnabled",false);
  assert.deepEqual(values(h.requests[0]),{memory:"8192",skinSharingEnabled:false});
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
  assert.equal(h.context.state.mode,"direct");assert.equal(h.context.state.account,null);
});

test("invalid RAM is kept as a draft while valid switches persist, and blank RAM returns to automatic",async()=>{
  const h=harness();
  h.emit("input","ram","100");h.emit("change","steamAutoStart",true);
  assert.deepEqual(values(h.requests[0]),{steamAutoStart:true});await h.accept(0);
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
  h.emit("change","skinSharingEnabled",false);h.event("pagehide");
  assert.equal(h.requests.length,2);
  assert.deepEqual(values(h.requests[1]),{memory:"12288",skinSharingEnabled:false});
  assert.ok(h.requests[1].data.settingsRevision>h.requests[0].data.settingsRevision);
  await h.accept(1);await h.accept(0);
  assert.equal(h.context.state.memory,12288);assert.equal(h.ui.values().memory,"12288");
  assert.equal(h.context.state.skinSharingEnabled,false);assert.equal(h.fields.settingsSaveStatus.hidden,true);
});

test("late failure of an older checkpoint does not undo a newer acknowledged change",async()=>{
  const h=harness();h.emit("change","ram","8192");h.emit("input","ram","12288");h.event("pagehide");
  await h.accept(1);await h.fail(0);assert.equal(h.context.state.memory,12288);
  assert.equal(h.fields.settingsSaveStatus.hidden,true);assert.equal(h.timers.size,0);
});

test("failed saves retain the edited value, retry twice, then expose explicit retry",async()=>{
  const h=harness();h.emit("change","steamAutoStart",true);await h.fail(0);
  assert.equal(h.ui.values().steamAutoStart,true);assert.equal(h.context.state.steamAutoStart,false);
  assert.equal(h.fields.settingsSaveStatus.hidden,false);assert.equal(h.fields.settingsSaveRetry.hidden,false);
  assert.equal(h.next(),1000);await h.fail(1);assert.equal(h.next(),2000);await h.fail(2);
  assert.equal(h.timers.size,0);const retry=h.ui.retry();assert.equal(h.requests.length,4);
  await h.accept(3);await retry;assert.equal(h.context.state.steamAutoStart,true);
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
