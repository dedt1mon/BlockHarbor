/* The Errors tab now reads only persisted launch incidents. The offline
   conflict analysis API is covered separately by test_mod_conflicts_api. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const ui = file => fs.readFileSync(path.join(__dirname, "..", "ui", file), "utf8");
const source = ui("experience.js").replace("window.ExperienceUI = {", "window.ExperienceUI = {loadBuildErrors, clearBuildErrors, exportBuildErrors,");
const defer = () => {
  let resolve, reject;
  const promise = new Promise((ok, error) => {resolve = ok; reject = error;});
  return {promise, resolve, reject};
};
function fixture(exportReply) {
  const reads = [], writes = [], notices = [], receipts = [], profile = {id:"a"};
  const list = {innerHTML:"", textContent:"", isConnected:true};
  const button = {
    dataset: {experienceProfile:"a"}, disabled:true, attributes:{},
    setAttribute(key, value) {this.attributes[key] = value;},
    removeAttribute(key) {delete this.attributes[key];},
    closest() {return {querySelector: () => list};},
  };
  const save = {...button, attributes:{}, hidden:true};
  const ctx = {
    window:{DownloadArrivalUI:{capture: el => el, complete: el => receipts.push(el)}},
    document:{addEventListener() {}}, URLSearchParams,
    active: () => profile,
    esc: s => String(s).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;"),
    $: selector => selector.includes("clearBuildErrors") ? button : selector.includes("exportBuildErrors") ? save : list,
    notice(message) {notices.push(message);},
    api(url) {const r = defer(); reads.push({url, ...r}); return r.promise;},
    act(action, data) {
      writes.push({action, ...data});
      return action === "exportBuildErrors" ? exportReply : Promise.resolve({message:"OK"});
    },
  };
  vm.runInNewContext(source,ctx);
  return {...ctx.window.ExperienceUI, reads,writes,profile,list,button,save,notices,receipts};
}
const incident = (id, evidence) => ({
  lastId:id,
  groups:[{title:"Ошибка Minecraft",advice:"Проверь release.jar",events:[
    {stage:"Запуск",created:1770000000,evidence}
  ]}],
});
const empty = {groups:[],lastId:0};

test("the launcher does not mount a standalone conflict panel or request a diagnostic scan", () => {
  for (const name of ["app.js", "index.html", "experience.js"]) {
    assert.doesNotMatch(ui(name), /mod-conflicts|ModConflictsUI|data-mod-conflicts-panel/);
  }
  assert.doesNotMatch(ui("i18n-extra.js"), /Версия зависимости не подтверждена/);
});

test("no incidents show just the empty state even with extra catalog metadata", async () => {
  const f = fixture();
  const work = f.loadBuildErrors();
  assert.equal(f.button.disabled,true);
  f.reads[0].resolve({...empty, summary:{checked:5}, warnings:["unconfirmed dependency"], json:"forbidden"});
  await work;
  assert.match(f.list.innerHTML,/Пока нет записанных ошибок/);
  assert.doesNotMatch(f.list.innerHTML,/unconfirmed|forbidden|JSON|JAR|Проверить|Повторить/);
  assert.equal(f.button.disabled,true);
  assert.equal(f.save.hidden, true);
  await f.exportBuildErrors(f.save);
  await f.clearBuildErrors(f.button);
  assert.equal(f.writes.length,0);
  assert.deepEqual(f.reads.map(r => r.url),["/api/feature?action=buildErrors&id=a"]);
});

test("recorded launch evidence is readable text, with no executable markup or report dump", async () => {
  const f = fixture();
  const work = f.loadBuildErrors();
  const data = incident(5, "world.jar <img src=x>");
  data.groups[0].events.push({stage:"Игра", created:1770000100, evidence:"second.jar"});
  f.reads[0].resolve(data);
  await work;
  assert.match(f.list.innerHTML,/Проверь release\.jar/);
  assert.match(f.list.innerHTML,/world\.jar &lt;img src=x&gt;/);
  assert.match(f.list.innerHTML,/second\.jar/);
  assert.doesNotMatch(f.list.innerHTML,/<img|JSON|Проверить|Повторить/);
  assert.equal(f.button.disabled,false);
});

test("late results cannot overwrite a newer history or the active build", async () => {
  const f = fixture(), old = f.loadBuildErrors(), fresh = f.loadBuildErrors();
  f.reads[1].resolve(incident(12,"fresh.jar"));
  await fresh;
  f.reads[0].resolve(incident(9,"old.jar"));
  await old;
  assert.match(f.list.innerHTML,/fresh\.jar/);
  assert.doesNotMatch(f.list.innerHTML,/old\.jar/);
  f.profile.id = "b";
  await f.exportBuildErrors(f.save);
  await f.clearBuildErrors(f.button);
  assert.equal(f.writes.length,0);
});

test("clear is bounded to the last displayed id, protects new events and ignores duplicate clicks", async () => {
  const f = fixture(), loaded = f.loadBuildErrors();
  f.reads[0].resolve(incident(8,"old.jar"));
  await loaded;
  const pending = f.clearBuildErrors(f.button);
  await f.clearBuildErrors(f.button);
  await f.exportBuildErrors(f.save);
  assert.deepEqual(f.writes,[{action:"experienceClearBuildErrors",id:"a",throughId:8}]);
  assert.equal(f.button.disabled,true);
  f.reads[1].resolve(incident(9,"new.jar"));
  await pending;
  assert.match(f.list.innerHTML,/new\.jar/);
  assert.doesNotMatch(f.list.innerHTML,/old\.jar/);
  assert.equal(f.button.disabled,false);
});

test("a failed history read cannot issue clear against stale history", async () => {
  const f = fixture(), work = f.loadBuildErrors();
  f.reads[0].reject(new Error("Local storage unavailable"));
  await work;
  assert.equal(f.list.textContent,"Local storage unavailable");
  await f.clearBuildErrors(f.button);
  await f.exportBuildErrors(f.save);
  assert.equal(f.button.disabled,true);
  assert.equal(f.writes.length,0);
});

test("one click exports all stored incidents for the active build without clearing or replacing details", async () => {
  const reply = defer(), f = fixture(reply.promise), loaded = f.loadBuildErrors();
  assert.equal(f.save.hidden, true);
  await f.exportBuildErrors(f.save);
  assert.equal(f.writes.length, 0);
  f.reads[0].resolve(incident(21,"broken.jar"));
  await loaded;
  assert.equal(f.save.hidden, false);
  assert.equal(f.save.disabled, false);
  const listing = f.list.innerHTML;
  const pending = f.exportBuildErrors(f.save);
  assert.equal(f.save.attributes["aria-busy"], "true");
  assert.equal(f.button.disabled, true);
  await f.exportBuildErrors(f.save);
  await f.clearBuildErrors(f.button);
  assert.deepEqual(f.writes, [{action:"exportBuildErrors", id:"a"}]);
  assert.deepEqual(f.receipts, []);
  reply.resolve({ok:true, name:"BlockHarbor-report (1).json", count:21});
  await pending;
  assert.deepEqual(f.receipts, [f.save]);
  assert.deepEqual(f.notices, ["Отчёт об ошибках сохранён в папке «Загрузки» · BlockHarbor-report (1).json"]);
  assert.equal(f.reads.length, 1);
  assert.equal(f.list.innerHTML, listing);
  assert.equal(f.save.disabled, false);
  assert.equal(f.button.disabled, false);
  assert.equal(f.save.attributes["aria-busy"], undefined);
});

test("failed or unconfirmed error exports release controls without a success receipt", async () => {
  for (const fail of [reply => reply.reject(Error("Disk full")), reply => reply.resolve({ok:true})]) {
    const reply = defer(), f = fixture(reply.promise), loaded = f.loadBuildErrors();
    f.reads[0].resolve(incident(4,"problem.jar"));
    await loaded;
    const pending = f.exportBuildErrors(f.save);
    fail(reply);
    await assert.rejects(pending, /Disk full|не подтвердил/);
    assert.deepEqual(f.receipts, []);
    assert.deepEqual(f.notices, []);
    assert.equal(f.save.disabled, false);
    assert.equal(f.button.disabled, false);
  }
});
