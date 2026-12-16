// Exercise the production catalog controller with delayed preparation/acceptance.
// Browser geometry stays in the existing focused release smoke flow.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const flush = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
function element(dataset = {}) {
  const classes = new Set();
  return {dataset, isConnected: true, disabled: false, textContent: "", attributes: {},
    classList: {add: name => classes.add(name), remove: name => classes.delete(name)},
    setAttribute(name, value) {this.attributes[name] = value;},
    matches: () => false, closest() {return this;}, focus() {}, scrollIntoView() {}};
}
function harness(overrides = {}) {
  const listeners = {}, closeListeners = [], previews = [], jobs = [], discards = [], notices = [], modals = [];
  let host = null, prepare = null, trigger = null, closes = 0;
  const dialog = {open: false, addEventListener: (type, fn) => closeListeners.push(fn)};
  function close() {
    closes++;
    dialog.open = false;
    closeListeners.forEach(fn => fn());
  }
  const context = {
    URLSearchParams, AbortController, Intl,
    window: {},
    document: {
      body: {}, activeElement: null,
      addEventListener: (type, fn) => {listeners[type] = fn;},
      querySelector(selector) {
        if (selector === "#dialog") return dialog;
        return null;
      },
    },
    modal(title) {modals.push(title);},
    closeDialog: close,
    api: async () => ({project: "Project", title: "Catalog pack", description: "Details", versions: [
      {id: "Release", type: "release", minecraft: ["1.16.5"], loaders: ["fabric"], steam: {supported: false}},
    ]}),
    act(action, data) {
      if (action === "packPreview") {
        const pending = deferred(); previews.push({...pending, data}); return pending.promise;
      }
      assert.equal(action, "packDiscard");
      discards.push(data.token);
      return Promise.resolve({ok: true});
    },
    runJob(action, data) {
      assert.equal(action, "packInstall");
      const pending = deferred(); jobs.push({...pending, data}); return pending.promise;
    },
    confirmSteamCompatibility() {throw new Error("Unexpected confirmation dialog");},
    esc: value => String(value ?? ""), ic: () => "", loaders: {fabric: "Fabric"},
    notice: message => notices.push(message), ...overrides,
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "pack-hub.js"), "utf8"), context);
  const click = target => listeners.click({target});
  return {
    async open(project = "Project") {
      const feedback = element(), copy = element();
      host = {...element(), feedback, copy, hidden: true, querySelector(selector) {
        if (selector === "[data-pack-install-status]") return feedback;
        return null;
      }, querySelectorAll: () => [prepare],
        replaceChildren() { this.innerHTML = ""; this.textContent = ""; }};
      const card = {querySelector(selector) {return selector === ".pack-release" ? host : copy;}};
      trigger = {...element({packProject: project}), closest(selector) {return selector === "button" ? this : card;}};
      prepare = {...element({packVersion: "Release"}), closest(selector) {return selector === "button" ? this : host;}};
      dialog.open = true;
      await click(trigger);
    },
    toggle: () => click(trigger),
    install: () => click(prepare), close,
    replace() {host.isConnected = false; prepare.isConnected = false; host = null; prepare = null; dialog.open = true;},
    get host() {return host;}, get prepare() {return prepare;}, get closes() {return closes;},
    previews, jobs, discards, notices, modals, dialog, pack: context.window.PackHubUI,
  };
}

test("opening versions does not install, one release click installs without another dialog or duplicate request", async () => {
  const h = harness();
  await h.open();
  assert.equal(h.previews.length, 0);
  assert.equal(h.host.hidden, false);
  assert.doesNotMatch(h.host.innerHTML, /steam|без него|отдельную сборку|Необязательные компоненты/i);
  assert.match(h.host.innerHTML, /Minecraft 1.16.5 · Fabric · Релиз/);
  assert.match(h.host.copy.textContent, /Details/);
  const pending = h.install();
  await h.install();
  assert.equal(h.previews.length, 1);
  assert.equal(h.jobs.length, 0, "Installation ran before the archive was verified");
  assert.equal(h.prepare.disabled, true);
  h.previews[0].resolve({token: "checked-archive", name: "Author pack"});
  await flush();
  assert.equal(h.jobs.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(h.jobs[0].data)), {
    token: "checked-archive", name: "Author pack", allowWithoutSteam: true, discardOnFinish: true,
  }, "Backend defaults must own the optional component selection");
  assert.deepEqual(h.discards, [], "A token awaiting job acceptance was discarded");
  h.jobs[0].resolve("accepted-job");
  await pending;
  assert.deepEqual(h.modals, []);
  assert.deepEqual(h.notices, []);
  assert.deepEqual(h.discards, []);
  assert.equal(h.dialog.open, false);
});

test("a closed, collapsed or replaced release selector discards its late preview without installing", async () => {
  for (const leave of ["close", "replace", "toggle"]) {
    const h = harness();
    await h.open();
    const pending = h.install();
    h[leave]();
    h.previews[0].resolve({token: "abandoned-archive", name: "Author pack"});
    await pending;
    assert.equal(h.jobs.length, 0);
    assert.deepEqual(h.discards, ["abandoned-archive"]);
    assert.deepEqual(h.notices, []);
  }
});

test("a pending install keeps its token and never closes a replacement dialog", async () => {
  const h = harness();
  await h.open();
  const pending = h.install();
  h.previews[0].resolve({token: "installing-archive", name: "Author pack"});
  await flush();
  h.close();
  h.replace();
  assert.deepEqual(h.discards, []);
  h.jobs[0].resolve("accepted-job");
  await pending;
  assert.deepEqual(h.discards, []);
  assert.equal(h.dialog.open, true);
  assert.equal(h.closes, 1);
});

test("rejected installation releases the staged archive and leaves an inline retryable error", async () => {
  const h = harness();
  await h.open();
  const pending = h.install();
  h.previews[0].resolve({token: "rejected-archive", name: "Author pack"});
  await flush();
  h.jobs[0].reject(new Error("Another operation is running"));
  await pending;
  assert.deepEqual(h.discards, ["rejected-archive"]);
  assert.equal(h.dialog.open, true);
  assert.equal(h.prepare.disabled, false);
  assert.equal(h.host.feedback.textContent, "Another operation is running");
  const retry = h.install();
  assert.equal(h.previews.length, 2);
  h.previews[1].reject(new Error("Download failed"));
  await retry;
  assert.deepEqual(h.discards, ["rejected-archive"]);
});

test("rapid release selection shares one read, errors retry and late responses cannot repaint", async () => {
  const request = deferred();
  let n = 0;
  const h = harness({api: async () => {
    n++;
    if (n === 1) throw Error("offline");
    return request.promise;
  }});
  await h.open();
  assert.equal(h.host.textContent, "offline");
  const pending = h.open();
  const old = h.host;
  h.close();
  const next = h.open();
  request.resolve({project:"Project", title:"Latest", descriptions:{ru:"Свежий выпуск"}, versions:[
    {id:"release", type:"release", minecraft:["1.21"], loaders:["fabric"]}]});
  await Promise.all([pending,next]);
  assert.equal(n, 2);
  assert.match(h.host.copy.textContent, /Свежий выпуск/);
  assert.ok(!old.innerHTML);
  h.close();
  await h.open();
  assert.equal(n, 2);
});

test("collapsing and reopening the same card cannot revive a previous install", async () => {
  const h = harness();
  await h.open();
  const pending = h.install();
  await h.toggle();
  assert.ok(h.host.hidden);
  await h.toggle();
  assert.equal(h.host.hidden, false);
  assert.ok(h.prepare.disabled);
  h.previews[0].resolve({token: "abandoned", name: "Pack"});
  await pending;
  assert.equal(h.jobs.length, 0);
  assert.deepEqual(h.discards, ["abandoned"]);
  assert.equal(h.prepare.disabled, false);
});

test("a stale or foreign version cannot request an archive", async () => {
  const h = harness();
  await h.open();
  h.prepare.dataset.packVersion = "BadId";
  await h.install();
  assert.equal(h.previews.length, 0);
  assert.equal(h.jobs.length, 0);
  assert.deepEqual(h.notices, ["Выбери выпуск модпака ещё раз."]);
});

test("author locales override category summaries, all UI languages have a fallback and models never download", async () => {
  const i18n = require("../ui/i18n.js");
  let engines = 0;
  const translator = {availability: async () => "downloadable", create: async () => { engines++; }};
  const h = harness({BlockHarborI18n: i18n, Translator: translator});
  const item = {description:"Resource-friendly experience", categories:["optimization"], descriptions:{"pt_br":"Pacote leve"}};
  for (const {code} of i18n.languages) {
    i18n.setLanguage(code);
    const line = h.pack.description(item);
    if (code === "pt-BR") assert.equal(line, "Pacote leve");
    else if (code === "en") assert.equal(line, item.description);
    else {
      assert.match(line, /Resource-friendly experience/);
      assert.ok(line.startsWith(i18n.text("Сборка для повышения производительности Minecraft.")));
      if (code !== "ru") assert.doesNotMatch(line, /[А-Яа-я]/);
    }
  }
  i18n.setLanguage("ru");
  const target = {isConnected:true, textContent:"test"};
  await h.pack.localizeDescription(target, item);
  assert.equal(engines, 0);
  assert.equal(target.textContent, "test");
  translator.availability = async () => "available";
  translator.create = async () => ({translate: async () => "Бережно использует ресурсы", destroy() {}});
  await h.pack.localizeDescription(target, item);
  assert.equal(target.textContent, "Бережно использует ресурсы");
  assert.equal(h.pack.description(item), target.textContent);
});
