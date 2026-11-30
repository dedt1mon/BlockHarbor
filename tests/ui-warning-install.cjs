// Exercise the production request lifecycle, batch controller, and click handler.
// This small DOM harness models node ownership; Chromium tests own layout/focus.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const decode = value => String(value).replace(/&(amp|lt|gt|quot|#39);/g, (_, entity) => ({amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'"})[entity]);

class Element {
  constructor(tag, attributes = {}) {
    this.tagName = tag;
    this.attributes = {};
    this.dataset = {};
    this.children = [];
    this.parentElement = null;
    this._text = "";
    for (const [name, value] of Object.entries(attributes)) this.setAttribute(name, value);
    this.classList = {
      toggle: (name, force) => {
        const classes = new Set((this.attributes.class || "").split(/\s+/).filter(Boolean));
        const enabled = force === undefined ? !classes.has(name) : Boolean(force);
        enabled ? classes.add(name) : classes.delete(name);
        this.attributes.class = [...classes].join(" ");
        return enabled;
      },
    };
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name.startsWith("data-")) this.dataset[name.slice(5).replace(/-([a-z])/g, (_, char) => char.toUpperCase())] = String(value);
  }
  hasAttribute(name) { return Object.hasOwn(this.attributes, name); }
  get hidden() { return this.hasAttribute("hidden"); }
  set hidden(value) { value ? this.setAttribute("hidden", "") : delete this.attributes.hidden; }
  get open() { return this.hasAttribute("open"); }
  set open(value) { value ? this.setAttribute("open", "") : delete this.attributes.open; }
  get disabled() { return this.hasAttribute("disabled"); }
  set disabled(value) { value ? this.setAttribute("disabled", "") : delete this.attributes.disabled; }
  get isConnected() { return this.tagName === "document" || Boolean(this.parentElement?.isConnected); }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(""); }
  set textContent(value) {
    for (const child of this.children) child.parentElement = null;
    this.children = [];
    this._text = String(value);
  }
  append(child) { child.parentElement = this; this.children.push(child); }
  set innerHTML(html) {
    this.textContent = "";
    const stack = [this];
    for (const token of String(html).match(/<[^>]*>|[^<]+/g) || []) {
      if (token.startsWith("</")) { stack.pop(); continue; }
      if (token.startsWith("<")) {
        const tag = token.match(/^<([\w-]+)/)?.[1];
        assert.ok(tag, "Unsupported fixture markup: " + token);
        const child = new Element(tag);
        const attributes = token.slice(tag.length + 1, -1);
        for (const match of attributes.matchAll(/([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
          child.setAttribute(match[1], decode(match[2] ?? match[3] ?? match[4] ?? ""));
        }
        stack.at(-1).append(child);
        if (!/\/>$/.test(token) && !["input", "img", "br", "hr"].includes(tag)) stack.push(child);
      } else {
        const text = new Element("text");
        text.textContent = decode(token);
        stack.at(-1).append(text);
      }
    }
    assert.equal(stack.length, 1, "Unbalanced fixture markup");
  }
  matches(selector) {
    const parts = selector.match(/^[\w-]+|[.#][\w-]+|\[[^\]]+\]/g) || [];
    assert.equal(parts.join(""), selector, "Unsupported fixture selector: " + selector);
    return parts.every(part => {
      if (part[0] === ".") return (this.attributes.class || "").split(/\s+/).includes(part.slice(1));
      if (part[0] === "#") return this.attributes.id === part.slice(1);
      if (part[0] === "[") {
        const [name, value] = part.slice(1, -1).split("=");
        return this.hasAttribute(name) && (value === undefined || this.attributes[name] === value.replace(/^["']|["']$/g, ""));
      }
      return this.tagName === part;
    });
  }
  closest(selector) {
    for (let node = this; node; node = node.parentElement) if (node.matches(selector)) return node;
    return null;
  }
  contains(other) {
    for (let node = other; node; node = node.parentElement) if (node === this) return true;
    return false;
  }
  addEventListener() {}
  querySelectorAll(selector) {
    const selectors = selector.split(/\s+/), last = selectors.at(-1), found = [];
    const visit = node => {
      for (const child of node.children) {
        if (child.matches(last)) {
          let parent = child.parentElement, index = selectors.length - 2;
          while (parent && index >= 0) {
            if (parent.matches(selectors[index])) index--;
            parent = parent.parentElement;
          }
          if (index < 0) found.push(child);
        }
        visit(child);
      }
    };
    visit(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

const selection = (project = "mod-a") => ({project, kind: "mods", version: "release-1", source: "github"});
const request = (acknowledgement = "") => ({id: "profile-a", items: [selection()], acknowledgement});
const item = (status = "installed", extra = {}) => ({...selection(), status, error: "", ...extra});
const review = (token = "review-token") => ({request: {id: "profile-a", items: [selection()]}, token, warnings: ["Автор не подтвердил совместимость зависимости"]});
const job = (extra = {}) => ({id: "job-a", kind: "catalog-install", profileId: "profile-a", busy: false, ok: true, items: [item()], reviews: [], ...extra});
const needsReview = (extra = {}) => job({ok: false, items: [item("needs_review")], reviews: [review()], ...extra});
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

function harness() {
  const document = new Element("document"), dialog = new Element("dialog", {id: "dialog"});
  const toggle = new Element("button", {"data-batch-open": "", hidden: ""});
  const body = new Element("div", {id: "dialogBody"});
  document.append(toggle);
  document.append(dialog);
  dialog.append(body);
  for (const id of ["dialogClose", "filePick", "buildZipPick", "skinPick"]) document.append(new Element("button", {id}));
  dialog.open = false;
  const listeners = {}, actions = [], notices = [], modals = [];
  let closes = 0, polls = 0, implementation = async () => ({job: "accepted-" + actions.length}), poll = async () => {};
  document.addEventListener = (type, callback) => { (listeners[type] ||= []).push(callback); };
  const modal = (title, html) => { modals.push({title, html}); body.innerHTML = html; dialog.open = true; };
  const context = {
    window: {addEventListener() {}}, document,
    location: {hash: "#test-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "test-token"}, history: {replaceState() {}},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    // Startup's full-state fetch is independent of these controlled requests.
    async fetch(url, options) {
      if (url === "/api/state") return new Promise(() => {});
      assert.equal(url, "/api/action");
      const {action, ...params} = JSON.parse(options.body);
      actions.push({action, ...params});
      try {
        const result = await implementation(action, params);
        return {ok: true, json: async () => result};
      } catch (error) {
        return {ok: false, json: async () => ({error: error.message})};
      }
    },
    initialState: {profiles: [{id: "profile-a", name: "Сборка", loader: "fabric", version: "1.21.1"}]},
    showModalFixture: modal,
    closeDialogFixture() { closes++; dialog.open = false; },
    recordNotice(message, bad) { notices.push({message, bad}); },
    async pollFixture() { polls++; return poll(); },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "app.js"), "utf8"), context, {filename: "ui/app.js"});
  vm.runInContext(`
    state = initialState;
    modal = showModalFixture;
    closeDialog = closeDialogFixture;
    notice = recordNotice;
    tick = pollFixture;
  `, context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "batch-install.js"), "utf8"), context, {filename: "ui/batch-install.js"});
  const ui = context.window.BatchUI;
  return {
    ui, dialog, toggle, actions, notices,
    get closes() { return closes; }, get polls() { return polls; },
    get batchOpenings() { return modals.filter(value => value.html.includes('class="batch-panel"')).length; },
    get panel() { return document.querySelector(".batch-panel"); },
    query(selector) { return document.querySelector(selector); },
    find(selector) { const node = document.querySelector(selector); assert.ok(node, "Missing rendered control: " + selector); return node; },
    async click(selector) {
      const node = this.find(selector);
      for (let parent = node; parent; parent = parent.parentElement) assert.equal(parent.hidden, false, "Cannot click hidden control " + selector);
      assert.ok(!dialog.contains(node) || dialog.open, "Cannot click a closed dialog");
      if (node.disabled) return;
      await Promise.all((listeners.click || []).map(listener => listener({target: node})));
    },
    submit(data, origin, action = "installModrinth") { return context.runJob(action, data, {origin}); },
    catalog() { modal("Каталог", '<section class="catalog-root">Выбранные дополнения</section>'); return document.querySelector(".catalog-root"); },
    hide() { dialog.open = false; },
    otherDialog() { modal("Другая настройка", '<section class="unrelated-dialog">Несохранённая настройка</section>'); },
    otherNativeDialog() {
      const foreign = new Element("dialog", {id: "steamCompatibilityDialog", open: ""});
      document.append(foreign);
      return foreign;
    },
    set run(callback) { implementation = callback; },
    set poll(callback) { poll = callback; },
  };
}

for (const acknowledgement of ["", "review-token"]) {
  test(`${acknowledgement ? "confirmed" : "ordinary"} installation closes its selector only on acceptance and stays in the background`, async () => {
    const h = harness(), pending = deferred(), origin = h.catalog();
    h.run = () => pending.promise;
    h.poll = async () => {
      assert.equal(h.dialog.open, false, "Accepted selection must close before the first poll");
      h.ui.observe(job({id: "accepted", busy: true, items: [item("downloading")]}));
    };
    const accepting = h.submit(request(acknowledgement), origin);
    assert.equal(h.dialog.open, true, "A pending request must keep its selector");
    assert.equal(h.closes, 0);
    assert.equal(h.polls, 0);
    pending.resolve({job: "accepted"});
    assert.equal(await accepting, "accepted");
    assert.deepEqual(h.actions, [{action: "installModrinth", ...request(acknowledgement)}]);
    assert.equal(h.closes, 1);
    assert.equal(h.toggle.hidden, false);
    assert.equal(h.toggle.matches(".is-active"), true);
    h.ui.observe(job({id: "accepted", busy: true}));
    assert.equal(h.dialog.open, false, "Publishing successful rows is still background work");
    h.ui.observe(job({id: "accepted"}));
    h.ui.observe(job({id: "accepted"}));
    assert.equal(h.dialog.open, false);
    assert.equal(h.batchOpenings, 0, "Neither busy work nor ordinary success may open a progress/result modal");
    assert.equal(h.closes, 1);
    assert.equal(h.toggle.hidden, false, "The completed result remains available on demand");
    assert.equal(h.toggle.matches(".is-active"), false);
  });
}

test("a rejected start keeps the originating selector and never starts polling", async () => {
  const h = harness(), origin = h.catalog();
  h.run = async () => { throw new Error("Сборка уже запущена"); };
  await assert.rejects(h.submit(request(), origin), /Сборка уже запущена/);
  assert.equal(h.dialog.open, true);
  assert.equal(h.find(".catalog-root"), origin);
  assert.equal(h.closes, 0);
  assert.equal(h.polls, 0);
  assert.equal(h.toggle.hidden, true);
  assert.equal(h.batchOpenings, 0);
});

test("acceptance and completion cannot replace or close a newer unrelated dialog", async () => {
  const h = harness(), pending = deferred(), origin = h.catalog();
  h.run = () => pending.promise;
  const accepting = h.submit(request(), origin);
  h.otherDialog();
  const unrelated = h.find(".unrelated-dialog");
  assert.equal(origin.isConnected, false);
  pending.resolve({job: "accepted"});
  await accepting;
  h.ui.observe(job({id: "accepted", busy: true}));
  h.ui.observe(job({id: "accepted"}));
  assert.equal(h.dialog.open, true);
  assert.equal(h.find(".unrelated-dialog"), unrelated);
  assert.equal(h.closes, 0);
  assert.equal(h.batchOpenings, 0);
});

test("acceptance does not close an already closed origin a second time", async () => {
  const h = harness(), pending = deferred(), origin = h.catalog();
  h.run = () => pending.promise;
  const accepting = h.submit(request(), origin);
  h.hide();
  assert.equal(origin.isConnected, true, "Native close keeps the dialog body connected");
  pending.resolve({job: "accepted"});
  await accepting;
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 0);
});

for (const scenario of ["no origin", "unrelated action"]) {
  test(`${scenario} does not acquire permission to close an open dialog`, async () => {
    const h = harness(), origin = h.catalog();
    await h.submit(request(), scenario === "no origin" ? undefined : origin, scenario === "no origin" ? "installModrinth" : "packInstall");
    assert.equal(h.dialog.open, true);
    assert.equal(h.find(".catalog-root"), origin);
    assert.equal(h.closes, 0);
    assert.equal(h.batchOpenings, 0);
  });
}

test("a first successful snapshot needs no extra modal or close", () => {
  const h = harness();
  h.ui.start("job-a", request());
  assert.equal(h.dialog.open, false);
  h.ui.observe(job());
  assert.equal(h.batchOpenings, 0);
  assert.equal(h.closes, 0);
});

test("the first stale completion or warning cannot replace a newly accepted install", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview({id: "previous-job", items: [item("needs_review", {project: "old-mod"})]}));
  h.ui.observe(job({id: "previous-job"}));
  assert.equal(h.batchOpenings, 0);
  assert.equal(h.toggle.matches(".is-active"), true);
  await h.click("[data-batch-open]");
  assert.equal(h.find("[data-batch-project]").dataset.batchProject, "mod-a");
  assert.equal(h.find("[data-batch-project]").dataset.status, "queued");
  h.ui.observe(job());
  assert.equal(h.dialog.open, true, "A deliberate details view belongs to the user");
  assert.equal(h.closes, 0);
});

test("manually opened running details contain no collapse or remaining-items cancellation controls", async () => {
  const h = harness();
  h.ui.start("job-a", request("review-token"));
  h.ui.observe(job({busy: true, cancellable: true, items: [item("downloading")]}));
  await h.click("[data-batch-open]");
  assert.equal(h.query("[data-batch-hide]"), null);
  assert.equal(h.query("[data-batch-cancel]"), null);
  assert.equal(h.find(".batch-actions").hidden, true);
  assert.match(h.panel.textContent, /Скачивание/);
  h.hide();
  h.ui.observe(job({busy: true, items: [item("installing")]}));
  h.ui.observe(job());
  assert.equal(h.dialog.open, false);
  assert.equal(h.batchOpenings, 1);
  assert.equal(h.closes, 0);
});

test("manually opening a successful result survives subsequent polling", async () => {
  const h = harness();
  h.ui.start("job-a", request("review-token"));
  h.ui.observe(job());
  await h.click("[data-batch-open]");
  const panel = h.panel;
  h.ui.observe(job());
  h.ui.observe(job());
  assert.equal(h.dialog.open, true);
  assert.equal(h.panel, panel);
  assert.equal(h.find("[data-batch-project]").dataset.status, "installed");
  assert.equal(h.closes, 0);
  assert.equal(h.query("[data-batch-hide]"), null);
  assert.equal(h.query("[data-batch-cancel]"), null);
});

for (const [label, extra] of [
  ["partial installation", {ok: false, items: [item(), item("error", {project: "mod-b", error: "Контрольная сумма не совпадает"})]}],
  ["installation failure", {ok: false, items: [item("error", {error: "Не удалось загрузить файл"})]}],
  ["incompatible item", {ok: false, items: [item("incompatible")]}],
  ["cancelled item", {ok: false, items: [item("cancelled")]}],
  ["per-item warning", {items: [item("installed", {warning: "Не удалось сохранить сведения о моде"})]}],
  ["per-item error", {items: [item("installed", {error: "Ошибка сохранения"})]}],
]) {
  test(`${label} stays available on demand without interrupting background work`, async () => {
    const h = harness(), result = job(extra);
    h.ui.start("job-a", request());
    h.ui.observe(result);
    assert.equal(h.dialog.open, false);
    assert.equal(h.batchOpenings, 0);
    assert.equal(h.toggle.hidden, false);
    await h.click("[data-batch-open]");
    assert.equal(h.dialog.open, true);
    for (const resultItem of result.items) {
      const row = h.find(`[data-batch-project="${resultItem.project}"]`);
      assert.equal(row.dataset.status, resultItem.status);
      const message = resultItem.error || resultItem.warning;
      if (message) assert.equal(row.querySelector(".batch-item-error").textContent, message);
    }
    h.ui.observe(result);
    assert.equal(h.dialog.open, true);
    assert.equal(h.closes, 0);
  });
}

test("a terminal compatibility warning opens once and never submits consent by itself", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview({busy: true}));
  assert.equal(h.batchOpenings, 0, "Published review rows are not terminal while the worker is busy");
  h.ui.observe(needsReview({busy: undefined}));
  assert.equal(h.batchOpenings, 0, "An incomplete snapshot cannot request consent yet");
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, true);
  assert.equal(h.batchOpenings, 1);
  assert.equal(h.find("[data-batch-review]").disabled, false);
  assert.equal(h.find(".batch-actions").hidden, true);
  assert.equal(h.query("[data-batch-hide]"), null);
  assert.equal(h.query("[data-batch-cancel]"), null);
  assert.deepEqual(h.actions, [], "Displaying a warning must never accept it");
  h.hide();
  h.ui.observe(needsReview());
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, false, "A dismissed warning must not reopen on every poll");
  assert.equal(h.batchOpenings, 1);
  await h.click("[data-batch-open]");
  assert.equal(h.dialog.open, true);
  h.hide();
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, false);
  assert.equal(h.batchOpenings, 2, "A user may reopen the warning deliberately");
});

test("a subsequent job can present its own warning even when the review token repeats", () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview());
  h.hide();
  h.ui.start("job-b", request());
  h.ui.observe(needsReview({id: "job-a"}));
  assert.equal(h.dialog.open, false, "The previous job cannot reopen while the new job is awaited");
  h.ui.observe(needsReview({id: "job-b"}));
  assert.equal(h.dialog.open, true);
  assert.equal(h.batchOpenings, 2);
});

test("a warning waits for an unrelated dialog to close and advertises the pending confirmation", () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.otherDialog();
  const unrelated = h.find(".unrelated-dialog");
  h.ui.observe(needsReview());
  h.ui.observe(needsReview());
  assert.equal(h.find(".unrelated-dialog"), unrelated);
  assert.equal(h.batchOpenings, 0);
  assert.equal(h.closes, 0);
  assert.equal(h.toggle.matches(".is-active"), true);
  assert.match(h.toggle.title, /подтверждение совместимости/i);
  assert.equal(h.toggle.attributes["aria-label"], h.toggle.title);
  h.hide();
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, true);
  assert.equal(h.batchOpenings, 1);
  assert.deepEqual(h.actions, []);
});

test("a warning waits for a separate native dialog before opening the shared dialog", () => {
  const h = harness();
  h.ui.start("job-a", request());
  const foreign = h.otherNativeDialog();
  h.ui.observe(needsReview());
  h.ui.observe(needsReview());
  assert.equal(foreign.open, true);
  assert.equal(h.dialog.open, false, "Compatibility consent must not stack over another native dialog");
  assert.equal(h.batchOpenings, 0);
  assert.equal(h.toggle.matches(".is-active"), true);
  assert.equal(h.closes, 0);
  foreign.open = false;
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, true);
  assert.equal(h.batchOpenings, 1);
  assert.deepEqual(h.actions, []);
});

test("a warning already visible in manually opened details is not reopened after dismissal", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  await h.click("[data-batch-open]");
  const panel = h.panel;
  h.ui.observe(needsReview({busy: true}));
  assert.equal(h.find("[data-batch-review]").disabled, true);
  h.ui.observe(needsReview());
  assert.equal(h.panel, panel);
  assert.equal(h.find("[data-batch-review]").disabled, false);
  h.hide();
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, false);
  assert.equal(h.batchOpenings, 1);
});

test("manually opening a deferred review consumes its automatic presentation", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.otherDialog();
  h.ui.observe(needsReview());
  await h.click("[data-batch-open]");
  assert.equal(h.dialog.open, true);
  assert.equal(h.find("[data-batch-review]").disabled, false);
  h.hide();
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, false);
  assert.equal(h.batchOpenings, 1);
});

for (const invalidReview of [{...review(), token: ""}, {...review(), request: undefined}]) {
  test(`a review without ${invalidReview.token ? "a request" : "a token"} cannot open an automatic consent dialog`, () => {
    const h = harness();
    h.ui.start("job-a", request());
    h.ui.observe(needsReview({reviews: [invalidReview]}));
    assert.equal(h.dialog.open, false);
    assert.equal(h.batchOpenings, 0);
    assert.deepEqual(h.actions, []);
  });
}

test("one review click sends exact consent once and closes on acceptance before completion", async () => {
  const h = harness(), pending = deferred();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview({reviews: [review("chosen-token")]}));
  h.run = () => pending.promise;
  h.poll = async () => {
    assert.equal(h.dialog.open, false);
    h.ui.observe(job({id: "accepted", busy: true, items: [item("downloading")]}));
  };
  const first = h.click("[data-batch-review]");
  assert.equal(h.find("[data-batch-review]").disabled, true);
  assert.equal(h.dialog.open, true, "Pending acceptance must not hide the consent view");
  await h.click("[data-batch-review]");
  assert.deepEqual(h.actions, [{action: "installModrinth", ...request("chosen-token")}]);
  pending.resolve({job: "accepted"});
  await first;
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 1);
  h.ui.observe(job({id: "accepted"}));
  assert.equal(h.dialog.open, false);
  assert.equal(h.batchOpenings, 1, "Confirmation must not be followed by a progress/result modal");
  assert.equal(h.closes, 1);
});

test("a rejected confirmation keeps its warning actionable and its error visible", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview());
  const panel = h.panel;
  h.run = async () => { throw new Error("Сборка уже запущена"); };
  await h.click("[data-batch-review]");
  assert.equal(h.dialog.open, true);
  assert.equal(h.panel, panel);
  assert.equal(h.closes, 0);
  assert.equal(h.find(".batch-request-error").hidden, false);
  assert.equal(h.find(".batch-request-error").textContent, "Сборка уже запущена");
  assert.equal(h.find("[data-batch-review]").disabled, false);
  h.run = async () => ({job: "accepted"});
  await h.click("[data-batch-review]");
  assert.equal(h.actions.length, 2);
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 1);
});

test("a rejected pending confirmation reports its error after the warning is dismissed", async () => {
  const h = harness(), pending = deferred();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview());
  const origin = h.panel;
  h.run = () => pending.promise;
  const accepting = h.click("[data-batch-review]");
  h.hide();
  assert.equal(origin.isConnected, true, "Native close retains the original warning DOM");
  pending.reject(new Error("Сборка уже запущена"));
  await accepting;
  assert.equal(h.dialog.open, false);
  assert.equal(origin.querySelector(".batch-request-error").hidden, true, "The error must not disappear into a closed dialog");
  assert.deepEqual(h.notices, [{message: "Сборка уже запущена", bad: true}]);
  h.ui.observe(needsReview());
  assert.equal(h.dialog.open, false, "Reporting rejection must not reopen the dismissed warning");
  assert.equal(h.batchOpenings, 1);
  assert.equal(h.closes, 0);
});

test("a rejected pending confirmation cannot write its error into a newly opened panel", async () => {
  const h = harness(), pending = deferred();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview());
  const origin = h.panel;
  h.run = () => pending.promise;
  const accepting = h.click("[data-batch-review]");
  h.otherDialog();
  await h.click("[data-batch-open]");
  const replacement = h.panel;
  assert.notEqual(replacement, origin);
  assert.equal(origin.isConnected, false);
  pending.reject(new Error("Сборка уже запущена"));
  await accepting;
  assert.equal(h.dialog.open, true);
  assert.equal(h.panel, replacement);
  assert.equal(h.find(".batch-request-error").hidden, true);
  assert.equal(h.find(".batch-request-error").textContent, "");
  assert.equal(h.find("[data-batch-review]").disabled, false);
  assert.deepEqual(h.notices, [{message: "Сборка уже запущена", bad: true}]);
  assert.equal(h.actions.length, 1);
  assert.equal(h.closes, 0);
});

test("pending confirmation acceptance preserves a newer unrelated dialog", async () => {
  const h = harness(), pending = deferred();
  h.ui.start("job-a", request());
  h.ui.observe(needsReview());
  h.run = () => pending.promise;
  const first = h.click("[data-batch-review]");
  h.otherDialog();
  const unrelated = h.find(".unrelated-dialog");
  pending.resolve({job: "accepted"});
  await first;
  h.ui.observe(job({id: "accepted"}));
  assert.equal(h.dialog.open, true);
  assert.equal(h.find(".unrelated-dialog"), unrelated);
  assert.equal(h.closes, 0);
});

test("partial failure beside a review keeps explicit retries available", () => {
  const h = harness();
  h.ui.start("job-a", {...request(), items: [selection(), selection("mod-b")]});
  h.ui.observe(needsReview({items: [item("needs_review"), item("error", {project: "mod-b", error: "Файл недоступен"})]}));
  assert.equal(h.find("[data-batch-retry-failed]").hidden, false);
  assert.equal(h.find(".batch-actions").hidden, false);
  assert.equal(h.find('[data-batch-retry="mod-b"]').hidden, false);
  assert.equal(h.dialog.open, true);
  assert.deepEqual(h.actions, []);
});

for (const bulk of [false, true]) {
  test(`an explicit ${bulk ? "bulk" : "item"} retry sends only the requested failures and resumes in the background`, async () => {
    const h = harness();
    h.ui.start("job-a", {...request(), items: [selection(), selection("mod-b"), selection("mod-c"), selection("mod-d")]});
    h.ui.observe(job({ok: false, items: [item(), item("error", {project: "mod-b"}), item("incompatible", {project: "mod-c"}), item("cancelled", {project: "mod-d"})]}));
    assert.equal(h.dialog.open, false);
    assert.deepEqual(h.actions, []);
    await h.click("[data-batch-open]");
    assert.equal(h.find('[data-batch-retry="mod-a"]').hidden, true);
    await h.click(bulk ? "[data-batch-retry-failed]" : '[data-batch-retry="mod-b"]');
    assert.deepEqual(h.actions, [{action: "installModrinth", id: "profile-a", acknowledgement: "", items: (bulk ? ["mod-b", "mod-c", "mod-d"] : ["mod-b"]).map(selection)}]);
    assert.equal(h.dialog.open, false);
    assert.equal(h.closes, 1);
    h.ui.observe(job({id: "accepted-1", items: [item("installed", {project: "mod-b"})]}));
    assert.equal(h.dialog.open, false);
    assert.equal(h.batchOpenings, 1);
  });
}
