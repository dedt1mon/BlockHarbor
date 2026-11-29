// Exercise the production batch controller and its real click handler.
// This small DOM harness models node ownership; Chromium tests own layout/focus.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");

const decode = value => String(value).replace(/&(amp|lt|gt|quot|#39);/g, (_, entity) => ({amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'"})[entity]);
const escape = value => String(value).replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
const copy = value => JSON.parse(JSON.stringify(value));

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
const request = (acknowledgement = "review-token") => ({id: "profile-a", items: [selection()], acknowledgement});
const item = (status = "installed", extra = {}) => ({...selection(), status, error: "", ...extra});
const review = (token = "review-token") => ({request: {id: "profile-a", items: [selection()]}, token, warnings: ["Автор не подтвердил совместимость зависимости"]});
const job = (extra = {}) => ({id: "job-a", kind: "catalog-install", profileId: "profile-a", busy: false, ok: true, items: [item()], reviews: [], ...extra});

function harness() {
  const document = new Element("document"), dialog = new Element("dialog", {id: "dialog"});
  const toggle = new Element("button", {"data-batch-open": ""});
  document.append(toggle);
  document.append(dialog);
  dialog.open = false;
  const listeners = {}, actions = [], notices = [];
  let closes = 0, implementation;
  document.addEventListener = (type, callback) => { (listeners[type] ||= []).push(callback); };
  const modal = (_title, html) => { dialog.innerHTML = html; dialog.open = true; };
  const context = {
    window: {}, document, state: {profiles: [{id: "profile-a", name: "Сборка", loader: "fabric", version: "1.21.1"}]},
    loaders: {fabric: "Fabric"}, modal, esc: escape, ic: () => "",
    closeDialog() { closes++; dialog.open = false; },
    notice(message, bad) { notices.push({message, bad}); },
    async runJob(action, params) { actions.push({action, ...copy(params)}); return implementation(action, params); },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "ui", "batch-install.js"), "utf8"), context, {filename: "ui/batch-install.js"});
  const ui = context.window.BatchUI;
  implementation = async (_action, params) => { const id = "accepted-" + actions.length; ui.start(id, params); return id; };
  return {
    ui, dialog, toggle, actions, notices,
    get closes() { return closes; }, get panel() { return document.querySelector(".batch-panel"); },
    find(selector) { const node = document.querySelector(selector); assert.ok(node, "Missing rendered control: " + selector); return node; },
    async click(selector) {
      const node = this.find(selector);
      assert.equal(node.hidden, false, "Cannot click hidden control " + selector);
      if (node.disabled) return;
      for (const listener of listeners.click || []) await listener({target: node});
    },
    hide() { dialog.open = false; },
    otherDialog() { modal("Другая настройка", '<section class="unrelated-dialog">Несохранённая настройка</section>'); },
    set run(callback) { implementation = callback; },
  };
}

test("confirmed installation waits through busy publication and closes on complete success", () => {
  const h = harness();
  h.ui.start("job-a", {...request(), items: [selection(), selection("mod-b")]});
  h.ui.observe(job({busy: true, items: [item(), item("already_installed", {project: "mod-b"})]}));
  assert.equal(h.dialog.open, true, "Published rows are not a finished operation");
  assert.equal(h.closes, 0);
  assert.equal(h.find("[data-batch-hide]").hidden, false);
  assert.equal(h.find("[data-batch-hide]").textContent, "Свернуть");
  h.ui.observe(job({items: [item(), item("already_installed", {project: "mod-b"})]}));
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 1);
  assert.equal(h.toggle.hidden, false, "The completed result remains available");
});

test("a confirmed operation may finish in its first observed snapshot", () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(job());
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 1);
});

test("ordinary unconfirmed installation retains its existing result dialog", () => {
  const h = harness();
  h.ui.start("job-a", request(""));
  h.ui.observe(job());
  assert.equal(h.dialog.open, true);
  assert.equal(h.closes, 0);
  assert.equal(h.find("[data-batch-hide]").hidden, false);
  assert.equal(h.find("[data-batch-hide]").textContent, "Закрыть");
});

const nonSuccess = [
  ["partial installation", {ok: false, items: [item(), item("error", {project: "mod-b", error: "Контрольная сумма не совпадает"})]}],
  ["installation failure", {ok: false, items: [item("error", {error: "Не удалось загрузить файл"})]}],
  ["incompatible item", {ok: false, items: [item("incompatible")]}],
  ["cancelled item", {ok: false, items: [item("cancelled")]}],
  ["unfinished item", {items: [item("installing")]}],
  ["fresh compatibility review", {ok: false, items: [item("needs_review")], reviews: [review("new-token")]}],
  ["legacy singular review", {review: review("legacy-token")}],
  ["post-install warning", {warnings: ["Не удалось сохранить дополнительные сведения"]}],
  ["per-item warning", {items: [item("installed", {warning: "Не удалось сохранить сведения о моде"})]}],
  ["per-item error", {items: [item("installed", {error: "Ошибка сохранения"})]}],
  ["missing server success", {ok: undefined}],
  ["empty result", {items: []}],
];
for (const [label, state] of nonSuccess) {
  test(`confirmed ${label} remains visible and consumes automatic dismissal`, () => {
    const h = harness();
    h.ui.start("job-a", request());
    h.ui.observe(job(state));
    assert.equal(h.dialog.open, true, label);
    assert.equal(h.closes, 0, label);
    h.ui.observe(job());
    assert.equal(h.dialog.open, true, "A later poll must not dismiss an already presented terminal result");
    assert.equal(h.closes, 0);
  });
}

test("an incomplete snapshot is not treated as terminal completion", () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(job({busy: undefined}));
  assert.equal(h.dialog.open, true);
  h.ui.observe(job());
  assert.equal(h.closes, 1);
});

test("the first stale job cannot replace the accepted installation or dismiss it", () => {
  const h = harness();
  h.ui.start("job-a", request());
  const panel = h.panel;
  h.ui.observe(job({id: "previous-job", items: [item("installed", {project: "old-mod"})]}));
  assert.equal(h.dialog.open, true);
  assert.equal(h.closes, 0);
  assert.equal(h.panel, panel);
  assert.equal(h.find("[data-batch-project]").dataset.batchProject, "mod-a");
  h.ui.observe(job());
  assert.equal(h.closes, 1);
});

test("a newer ordinary operation replaces an older confirmation's dismissal intent", () => {
  const h = harness();
  h.ui.start("old-job", request());
  h.ui.start("job-a", request(""));
  h.ui.observe(job({id: "old-job"}));
  h.ui.observe(job());
  assert.equal(h.dialog.open, true);
  assert.equal(h.closes, 0);
});

test("background completion cannot dismiss or replace an unrelated dialog", () => {
  const h = harness();
  h.ui.start("job-a", request());
  const original = h.panel;
  h.otherDialog();
  const unrelated = h.find(".unrelated-dialog");
  assert.equal(original.isConnected, false);
  h.ui.observe(job());
  assert.equal(h.dialog.open, true);
  assert.equal(h.find(".unrelated-dialog"), unrelated);
  assert.equal(h.closes, 0);
});

test("completion while collapsed does not issue another close or reopen a dialog", () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.hide();
  assert.equal(h.panel.isConnected, true, "Native close keeps the body connected");
  h.ui.observe(job());
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 0);
  h.ui.open();
  h.ui.observe(job());
  assert.equal(h.dialog.open, true, "A manually reopened result is not an active operation");
  assert.equal(h.closes, 0);
});

test("reopening the active confirmed operation binds dismissal to its new panel", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  const original = h.panel;
  h.ui.observe(job({busy: true, items: [item("downloading")]}));
  h.hide();
  await h.click("[data-batch-open]");
  assert.notEqual(h.panel, original);
  assert.equal(original.isConnected, false);
  h.ui.observe(job());
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 1);
});

test("manually reopening a successful result survives subsequent polling", async () => {
  const h = harness();
  h.ui.start("job-a", request());
  h.ui.observe(job());
  await h.click("[data-batch-open]");
  h.ui.observe(job());
  h.ui.observe(job());
  assert.equal(h.dialog.open, true);
  assert.equal(h.closes, 1);
  assert.equal(h.find("[data-batch-hide]").hidden, false);
});

test("review hides the redundant Close while busy work preserves Collapse", async () => {
  const h = harness();
  h.ui.start("job-a", request(""));
  const needsReview = job({ok: false, items: [item("needs_review")], reviews: [review()]});
  h.ui.observe(needsReview);
  assert.equal(h.find("[data-batch-hide]").hidden, true);
  assert.equal(h.find(".batch-actions").hidden, true, "The empty footer must not remain over the warning");
  assert.equal(h.find("[data-batch-review]").disabled, false);
  assert.deepEqual(h.actions, [], "Displaying a warning must never accept it");
  h.ui.observe({...needsReview, busy: true});
  assert.equal(h.find("[data-batch-hide]").hidden, false);
  assert.equal(h.find("[data-batch-hide]").textContent, "Свернуть");
  assert.equal(h.find(".batch-actions").hidden, false);
  assert.equal(h.find("[data-batch-review]").disabled, true);
});

test("partial failure beside a review keeps the retry footer available", () => {
  const h = harness();
  h.ui.start("job-a", {...request(""), items: [selection(), selection("mod-b")]});
  h.ui.observe(job({ok: false, items: [item("needs_review"), item("error", {project: "mod-b", error: "Файл недоступен"})], reviews: [review()]}));
  assert.equal(h.find("[data-batch-hide]").hidden, true);
  assert.equal(h.find("[data-batch-retry-failed]").hidden, false);
  assert.equal(h.find(".batch-actions").hidden, false);
  assert.equal(h.dialog.open, true);
});

test("one review click sends its exact consent and closes after its accepted job succeeds", async () => {
  const h = harness();
  h.ui.start("job-a", request(""));
  h.ui.observe(job({ok: false, items: [item("needs_review")], reviews: [review("chosen-token")]}));
  await h.click("[data-batch-review]");
  assert.deepEqual(h.actions, [{action: "installModrinth", ...request("chosen-token")}]);
  assert.equal(h.dialog.open, true, "Acceptance alone is not installation success");
  h.ui.observe(job({id: "accepted-1"}));
  assert.equal(h.dialog.open, false);
  assert.equal(h.closes, 1);
});

test("request rejection keeps the warning actionable without inventing completion", async () => {
  const h = harness();
  h.ui.start("job-a", request(""));
  h.ui.observe(job({ok: false, items: [item("needs_review")], reviews: [review()]}));
  h.run = async () => { throw new Error("Сборка уже запущена"); };
  await h.click("[data-batch-review]");
  assert.equal(h.dialog.open, true);
  assert.equal(h.closes, 0);
  assert.equal(h.find(".batch-request-error").hidden, false);
  assert.equal(h.find(".batch-request-error").textContent, "Сборка уже запущена");
  assert.equal(h.find("[data-batch-review]").disabled, false);
  assert.equal(h.find("[data-batch-hide]").hidden, true);
});

test("a pending consent request cannot be submitted twice", async () => {
  const h = harness();
  h.ui.start("job-a", request(""));
  h.ui.observe(job({ok: false, items: [item("needs_review")], reviews: [review()]}));
  let accept;
  h.run = (_action, params) => new Promise(resolve => { accept = () => { h.ui.start("accepted", params); resolve("accepted"); }; });
  const first = h.click("[data-batch-review]");
  assert.equal(h.find("[data-batch-review]").disabled, true);
  await h.click("[data-batch-review]");
  assert.equal(h.actions.length, 1);
  accept();
  await first;
  h.ui.observe(job({id: "accepted"}));
  assert.equal(h.closes, 1);
});
