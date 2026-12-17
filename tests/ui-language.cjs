const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const i18n = require("../ui/i18n.js");
const core = require("../ui/i18n-core.js");
const extra = require("../ui/i18n-extra.js");

test("all bundled messages have all nine translations and locale identifiers stay bounded", () => {
  const locales = ["ru", "en", "de", "es", "fr", "pt-BR", "pl", "zh-CN", "ja", "ar"];
  assert.deepEqual(i18n.languages.map(row => row.code), locales);
  assert.ok(Object.keys(i18n.messages).length >= 970);
  for (const [source, translations] of Object.entries({...extra, ...core})) {
    assert.ok(source.trim(), "Source keys must be nonempty");
    for (const locale of locales.slice(1)) {
      assert.equal(typeof translations[locale], "string", source + ": " + locale);
      assert.ok(translations[locale].trim(), source + ": " + locale);
      assert.doesNotMatch(translations[locale], /[<>]/, "Translations contain text, never HTML");
    }
  }
  for (const value of ["../../en", "en\u0000", "en<script>", {}, null, "constructor", "EN", "", "ko", "ar-SA", "ja-JP"])
    assert.equal(i18n.normalize(value), "ru");
});

test("Japanese and Arabic catalogs preserve protocol names, file names and placeholders", () => {
  const protocol = /\{\w+\}|\b(?:BlockHarbor|Minecraft|Microsoft|Steam|Fabric|Forge|NeoForge|Quilt|OptiFine|Cleanroom|Modrinth|CurseForge|OAuth|UUID|SHA-256|[A-Za-z][A-Za-z_-]*\.[a-z]{2,4})\b/g;
  for (const [source, translations] of Object.entries({...extra, ...core})) {
    for (const locale of ["ja", "ar"]) {
      for (const token of new Set(source.match(protocol) || []))
        assert.ok(translations[locale].includes(token), `${locale} changed ${token} in ${source}`);
      assert.doesNotMatch(translations[locale], /[А-Яа-яЁё]/, `${locale} has untranslated Russian in ${source}`);
    }
  }
  const name = "Настройки", file = "C:\\日本語\\العربية\\Моды.jar", log = "Steam: اتصال — エラー";
  for (const [locale, home] of [["ja", "ホーム"], ["ar", "الرئيسية"]]) {
    i18n.setLanguage(locale);
    assert.equal(i18n.text("Главная"), home);
    assert.equal(i18n.html`<span>Главная</span><b>${name}</b><code>${file}</code><pre>${log}</pre>`,
      `<span>${home}</span><b>${name}</b><code>${file}</code><pre>${log}</pre>`);
  }
  i18n.setLanguage("ru");
});

test("settings autosave validation and retry errors are translated in every language", () => {
  const script = fs.readFileSync(path.join(__dirname, "../ui/settings-autosave.js"), "utf8");
  const phrases = [...new Set([...script.matchAll(/\bbhAppText\(\s*("(?:\\.|[^"\\])*")\s*\)/g)]
    .map(match => JSON.parse(match[1])))];
  assert.ok(phrases.length >= 5, "Expected autosave validation, error and Microsoft labels");
  for (const source of phrases) {
    assert.ok(i18n.messages[source], `Unregistered autosave label: ${source}`);
    for (const {code} of i18n.languages.filter(row => row.code !== "ru"))
      assert.ok(i18n.messages[source][code]?.trim(), `${code} is missing autosave label: ${source}`);
  }
});

test("changing language translates source fragments but leaves interpolated names, paths and logs intact", () => {
  i18n.setLanguage("en");
  assert.equal(i18n.source("  Играть  "), "  Play  ");
  assert.equal(i18n.source('<button title="Скачать">Скачать</button>'), '<button title="Download">Download</button>');
  const name = "Удалить", file = "C:\\Моды\\Моды.jar", log = "Ошибка: неизвестный мод";
  assert.equal(i18n.html`<span>Сборки</span><b>${name}</b><code>${file}</code><pre>${log}</pre>`,
    `<span>Instances</span><b>${name}</b><code>${file}</code><pre>${log}</pre>`);
  assert.equal(i18n.text("This text is not registered"), "This text is not registered");
  i18n.setLanguage("de");
  assert.equal(i18n.text("Играть"), "Spielen");
  i18n.setLanguage("ru");
  assert.equal(i18n.source("  Играть  "), "  Играть  ");
});

test("catalog labels translate only allowlisted schema IDs and option groups", () => {
  i18n.setLanguage("en");
  assert.equal(i18n.catalogLabel("group", "category", "Категория"), "Category");
  assert.equal(i18n.catalogLabel("option", "library", "Библиотеки", "category"), "Libraries");
  assert.equal(i18n.catalogLabel("option", "telemetry_opt_in", "Телеметрия по согласию", "exclude"), "Opt-in telemetry");
  assert.equal(i18n.catalogLabel("sort", "downloads", "По скачиваниям"), "Most downloaded");
  assert.equal(i18n.catalogLabel("option", "library", "Библиотеки", "performance"), "Библиотеки");
  assert.equal(i18n.catalogLabel("option", "16x", "16×", "resolution"), "16×");
  assert.equal(i18n.catalogLabel("option", "fabric", "Fabric", "loader"), "Fabric");
  assert.equal(i18n.catalogLabel("option", "library", "Настройки", "loader"), "Настройки");
  for (const id of ["unknown", "constructor", "__proto__", "toString", null]) {
    assert.equal(i18n.catalogLabel("group", id, "Играть"), "Играть");
    assert.equal(i18n.catalogLabel("option", id, "Играть", "category"), "Играть");
    assert.equal(i18n.catalogLabel("option", "library", "Играть", id), "Играть");
  }
  for (const {code} of i18n.languages) {
    i18n.setLanguage(code);
    assert.equal(i18n.catalogLabel("option", "library", "Библиотеки", "category"), i18n.text("Библиотеки"));
    assert.equal(i18n.catalogLabel("group", "performance", "Нагрузка на компьютер"), i18n.text("Нагрузка на компьютер"));
  }
  i18n.setLanguage("ru");
});

test("catalog renderer translates schema labels live but preserves metadata and escapes it", async () => {
  const nodes = new Map();
  const node = selector => {
    if (!nodes.has(selector)) nodes.set(selector, {innerHTML: "", focus() {}});
    return nodes.get(selector);
  };
  const panel = {hidden: true, innerHTML: "", addEventListener() {}, querySelector: node, querySelectorAll: () => []};
  let openPanel;
  const toggle = {setAttribute() {}, addEventListener(type, callback) { if (type === "click") openPanel = callback; }};
  const browse = {hidden: false};
  const catalog = {isConnected: true, dataset: {}, closest: () => ({}), querySelector(selector) {
    return selector === ".catalog-browse" ? browse : selector === ".catalog-filter-panel" ? panel : toggle;
  }};
  const schema = {groups: [
    {id: "category", name: "Категория", description: "Удалить", mode: "both", options: [
      {id: "library", name: "Библиотеки", supportMessage: "Играть"},
      {id: "unknown-provider-value", name: "Настройки <script>"},
    ]},
    {id: "unknown-provider-group", name: "Играть", mode: "both", options: []},
  ]};
  const before = JSON.stringify(schema);
  const context = {BlockHarborI18n: i18n, catalog, schema, clearTimeout, setTimeout,
    esc: value => String(value).replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]),
    ic: () => "", whenDialogClosed() {}, api: async () => schema};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/catalog-filters.js"), "utf8"), context);
  vm.runInContext('setupCatalogFilters(catalog, {id:"user-instance",version:"1.21.1",loader:"neoforge"}, "mods", () => {}, () => {})', context);
  for (const locale of ["en", "de", "zh-CN", "ja", "ar", "ru"]) {
    i18n.setLanguage(locale);
    await openPanel();
    const markup = node(".catalog-filter-groups").innerHTML;
    assert.ok(markup.includes(`<legend>${i18n.text("Категория")}</legend>`));
    assert.ok(markup.includes(`<span>${i18n.text("Библиотеки")}</span>`));
    assert.ok(markup.includes('<p class="catalog-filter-hint">Удалить</p>'));
    assert.ok(markup.includes('<legend>Играть</legend>'));
    assert.ok(markup.includes('title="Играть"'));
    assert.ok(markup.includes("Настройки &lt;script&gt;"));
    assert.doesNotMatch(markup, /<script>/);
  }
  assert.equal(JSON.stringify(schema), before, "Rendering must not mutate the cached provider schema");
});

test("restored catalog filters drop only removed groups and preserve dependencies and the selected build", async () => {
  const dependency = [{id: "dependency-a", types: ["required"], exclude: false}];
  const cases = [
    ["mods", {loader: ["babric"], license: ["open_source"], exclude: ["telemetry"], dependencies: dependency},
      {license: ["open_source"], exclude: ["telemetry"], dependencies: dependency}],
    ["shaderpacks", {renderer: ["iris"], license: ["open_source"], exclude: ["colored_lighting"], performance: ["low"], dependencies: dependency},
      {performance: ["low"], dependencies: dependency}],
    ["resourcepacks", {resolution: ["32x"], license: ["open_source"], exclude: ["shaders"], dependencies: dependency},
      {resolution: ["32x"], license: ["open_source"], exclude: ["shaders"], dependencies: dependency}],
  ];
  for (const [category, previous, expected] of cases) {
    const nodes = new Map(), requests = [], profile = {id: "user-instance", version: "1.21.1", loader: "neoforge"};
    const node = selector => {
      if (!nodes.has(selector)) nodes.set(selector, {innerHTML: "", focus() {}});
      return nodes.get(selector);
    };
    const panel = {hidden: true, innerHTML: "", addEventListener() {}, querySelector: node, querySelectorAll: () => []};
    let openPanel;
    const toggle = {setAttribute() {}, addEventListener(type, callback) {if (type === "click") openPanel = callback;}};
    const catalog = {isConnected: true, dataset: {}, closest: () => ({}), querySelector(selector) {
      return selector === ".catalog-browse" ? {hidden: false} : selector === ".catalog-filter-panel" ? panel : toggle;
    }};
    const schema = {groups: Object.keys(previous).filter(key => !["loader", "dependencies"].includes(key))
      .map(id => ({id, name: id, mode: "both", options: []})),
      loaderGroup: {id: "loader", name: "Legacy loader", mode: "include", options: [], messages: ["Old source status"]}};
    const context = {catalog, profile, category, clearTimeout, setTimeout, esc: String, ic: () => "", whenDialogClosed() {},
      api: async url => {requests.push(url); return schema;}};
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/catalog-filters.js"), "utf8"), context);
    const filters = vm.runInContext('setupCatalogFilters(catalog, profile, category, () => {}, () => {})', context);
    filters.restore({filters: JSON.stringify(previous)});
    assert.deepEqual(JSON.parse(filters.read().filters), expected, category);
    await openPanel();
    assert.deepEqual(requests, ["/api/catalog/filters?kind=" + category]);
    assert.doesNotMatch(node(".catalog-filter-groups").innerHTML, /Legacy loader|Old source status/);
    if (category === "shaderpacks") assert.doesNotMatch(node(".catalog-filter-groups").innerHTML, /renderer|license|exclude/);
    assert.match(panel.innerHTML, /Зависит от проекта/);
    assert.match(node(".catalog-dependencies").innerHTML, /dependency-a/);
    assert.deepEqual(profile, {id: "user-instance", version: "1.21.1", loader: "neoforge"});
  }
});

test("translated HTML source and attribute fragments escape catalog markup", () => {
  const context = {BlockHarborMessagesCore: {"Ключ": {en: '\"><img src=x onerror=alert(1)>&'}}, Intl};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/i18n.js"), "utf8"), context);
  const local = context.BlockHarborI18n;
  local.setLanguage("en");
  assert.equal(local.source('<span title="Ключ">Ключ</span>'),
    '<span title="&quot;&gt;&lt;img src=x onerror=alert(1)&gt;&amp;">&quot;&gt;&lt;img src=x onerror=alert(1)&gt;&amp;</span>');
  assert.equal(local.source('title="Ключ'), 'title="&quot;&gt;&lt;img src=x onerror=alert(1)&gt;&amp;');
});

test("static translation only changes explicitly opted-in labels and safe attributes", () => {
  const opted = {attributes: {"data-i18n": "Главная"}, textContent: "Главная", getAttribute(key) { return this.attributes[key]; }};
  const title = {attributes: {"data-i18n-title": "Играть"}, getAttribute(key) { return this.attributes[key]; }, setAttribute(key, value) { this.attributes[key] = value; }};
  const userName = {textContent: "Главная"};
  const document = {documentElement: {lang: "ru"}, querySelectorAll(selector) {
    if (selector === "[data-i18n]") return [opted];
    if (selector === "[data-i18n-title]") return [title];
    return [];
  }};
  const context = {BlockHarborMessagesCore: core, BlockHarborMessagesExtra: extra, document, Intl,
    localStorage: {getItem() { throw new Error("Storage unavailable"); }, setItem() { throw new Error("Storage unavailable"); }}};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/i18n.js"), "utf8"), context);
  context.BlockHarborI18n.setLanguage("en");
  assert.equal(document.documentElement.lang, "en");
  assert.equal(document.documentElement.dir, "ltr");
  assert.equal(opted.textContent, "Home");
  assert.equal(title.attributes.title, "Play");
  assert.equal(userName.textContent, "Главная");
  context.BlockHarborI18n.setLanguage("pl");
  assert.equal(opted.textContent, "Strona główna");
  assert.equal(title.attributes.title, "Graj");
  context.BlockHarborI18n.setLanguage("ar");
  assert.equal(document.documentElement.lang, "ar");
  assert.equal(document.documentElement.dir, "rtl");
  assert.equal(opted.textContent, "الرئيسية");
  assert.equal(title.attributes.title, "العب");
  assert.equal(userName.textContent, "Главная");
  context.BlockHarborI18n.setLanguage("ja");
  assert.equal(document.documentElement.lang, "ja");
  assert.equal(document.documentElement.dir, "ltr");
  assert.equal(opted.textContent, "ホーム");
  assert.equal(title.attributes.title, "プレイ");
  context.BlockHarborI18n.setLanguage("ru");
  assert.equal(document.documentElement.dir, "ltr");
  assert.equal(opted.textContent, "Главная");
});

test("day plurals and number/date formatting follow the selected language after live changes", () => {
  const forms = {one: "день", few: "дня", many: "дней", other: "дней"};
  i18n.setLanguage("en");
  assert.equal(i18n.plural(1, forms), "day");
  assert.equal(i18n.plural(21, forms), "days");
  assert.equal(i18n.number(1234.5), "1,234.5");
  i18n.setLanguage("de");
  assert.equal(i18n.number(1234.5), "1.234,5");
  assert.match(i18n.date(new Date("2026-12-05T12:00:00Z"), {month: "long", timeZone: "UTC"}), /Dezember/);
  i18n.setLanguage("pl");
  assert.equal(i18n.plural(21, forms), "dni");
  i18n.setLanguage("ja");
  assert.equal(i18n.plural(1, forms), "日");
  assert.equal(i18n.plural(21, forms), "日");
  assert.equal(i18n.number(1234.5), new Intl.NumberFormat("ja-JP").format(1234.5));
  assert.match(i18n.date(new Date("2026-12-05T12:00:00Z"), {month: "long", timeZone: "UTC"}), /12月/);
  i18n.setLanguage("ar");
  for (const [count, word] of [[0, "أيام"], [1, "يوم"], [2, "يومان"], [3, "أيام"], [11, "يومًا"], [100, "يوم"]])
    assert.equal(i18n.plural(count, forms), word, `Arabic day category for ${count}`);
  assert.equal(i18n.number(1234.5), new Intl.NumberFormat("ar").format(1234.5));
  assert.equal(i18n.date(new Date("2026-12-05T12:00:00Z"), {month: "long", timeZone: "UTC"}),
    new Intl.DateTimeFormat("ar", {month: "long", timeZone: "UTC"}).format(new Date("2026-12-05T12:00:00Z")));
  i18n.setLanguage("ru");
  assert.equal(i18n.plural(21, forms), "день");
  assert.equal(i18n.plural(22, forms), "дня");
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const response = (data, ok = true) => ({ok, json: async () => data});
function languageHarness() {
  const events = new Map(), requests = [], states = [], notices = [], progress = [];
  const defaults = {mode: "local", ram: "4096", clientId: ""};
  let fields = {};
  const field = (id, value, checked = false) => ({id, value, checked, type: "text", disabled: false,
    closest() { return null; }, addEventListener() {}, focus() {}, selectionStart: null, selectionEnd: null});
  const rebuild = () => {
    for (const [id, value] of Object.entries(defaults)) fields[id] = field(id, value);
    fields.interfaceLanguage = field("interfaceLanguage", "ru");
    fields.languageSaveStatus = {textContent: "", hidden: false};
    fields.advancedAuth = {hidden: true}; fields.authAction = {hidden: true};
  };
  rebuild();
  const main = {scrollTop: 42}, dummy = {addEventListener() {}, classList: {toggle() {}}, querySelector() { return dummy; }};
  const context = {BlockHarborMessagesCore: core, BlockHarborMessagesExtra: extra, Intl,
    document: {hidden: false, documentElement: {lang: "ru"}, activeElement: null,
      querySelector(selector) { return selector === "main" ? main : fields[selector.slice(1)] || dummy; },
      getElementById(id) { return fields[id] || null; },
      querySelectorAll(selector) { return selector.startsWith("#settingsPanel input") ? Object.values(fields).filter(row => row.id) : []; },
      addEventListener(type, callback) { if (!events.has(type)) events.set(type, []); events.get(type).push(callback); }},
    window: {addEventListener() {}, scrollTo() {}, DownloadProgressUI: {observe: job => progress.push(job.id)}},
    location: {hash: "#language-test-token", pathname: "/"},
    sessionStorage: {setItem() {}, getItem: () => "language-test-token"}, history: {replaceState() {}},
    setTimeout: () => 1, clearTimeout() {}, URLSearchParams, AbortController,
    fetch(url, options) {
      const pending = deferred();
      if (url === "/api/state") states.push(pending);
      else {
        assert.equal(url, "/api/action");
        requests.push({...pending, options, data: JSON.parse(options.body)});
      }
      return pending.promise;
    },
    rebuild, recordNotice: message => notices.push(message),
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/i18n.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/app.js"), "utf8"), context);
  const run = code => vm.runInContext(code, context);
  run(`state = {language:'ru', profiles:[], job:{id:'active-download',busy:true}};
    view='settings'; settingsSection='general';
    render = () => rebuild(); notice = message => recordNotice(message);`);
  return {context, run, requests, states, notices, progress, main,
    get fields() { return fields; },
    change(language) {
      const target = fields.interfaceLanguage; target.value = language;
      return Promise.all((events.get("change") || []).map(callback => callback({target})));
    }};
}

test("the launch profile reveals developer controls in tab order without any launch checkboxes", () => {
  const h = languageHarness();
  for (const mode of ["local", "prism", "direct"]) {
    const html = h.run(`state.mode = "${mode}"; generalSettings()`);
    assert.doesNotMatch(html, /type="checkbox"|launch-checks|steamAutoStart|skinSharingEnabled|Публиковать ник и скин/);
    assert.match(html, /id="mode".*id="clientId".*id="authAction".*data-act="signin".*id="interfaceLanguage".*id="ram"/s);
    assert.equal(html.includes('id="advancedAuth" hidden'), mode !== "direct");
    assert.equal(html.includes('id="authAction" hidden'), mode !== "direct");
  }
  const signed = h.run('state.account = "TestUser"; state.steamAutoStart = false; generalSettings()');
  assert.match(signed, /id="authAction"><button[^>]*data-act="logout"/);
  assert.doesNotMatch(signed, /type="checkbox"|steamAutoStart/);
});

test("stable privacy settings stay collapsed and reflect the retained choices", () => {
  const h=languageHarness();
  const html=h.run('Object.assign(state,{buildProfile:"stable", privacyControls:true, skinSharingEnabled:false, steamAutoStart:true}); generalSettings()');
  assert.match(html,/<details class="launch-privacy"><summary>Приватность<\/summary>/);
  assert.match(html,/id="privacySteam" checked>/);
  assert.match(html,/id="privacySkin">/);
  assert.match(html, /Делиться ником и скином/);
  assert.doesNotMatch(html, /доступен всем по нику/);
  assert.doesNotMatch(html, /privateModsRisk|privacyPrivateMods/);
});

test("Development private mods are a separate opt-in with localised file risks", () => {
  const h=languageHarness();
  h.run('state.buildProfile="development"; state.privacyControls=false');
  const html=h.run('generalSettings()');
  assert.match(html,/<details class="launch-privacy"><summary>Приватность<\/summary>/);
  assert.match(html,/aria-describedby="privateModsRisk" id="privacyPrivateMods">/);
  assert.match(html,/отправку и установку приватных модов/);
  assert.match(html,/JAR-файлы выполняют код/);
  assert.doesNotMatch(html,/privacySteam|privacySkin/);
  assert.doesNotMatch(h.run('state.allowPrivateMods="true"; generalSettings()'), /id="privacyPrivateMods" checked/);
  for (const {code} of i18n.languages) {
    h.run(`BlockHarborI18n.setLanguage("${code}"); state.allowPrivateMods=true`);
    const local=h.run('generalSettings()').match(/<details class="launch-privacy">.*?<\/details>/s)[0];
    assert.match(local,/id="privacyPrivateMods" checked>/);
    assert.match(local,/Steam/);
    assert.match(local,/Modrinth/);
    assert.match(local,/JAR/);
    if (code !== "ru") assert.doesNotMatch(local, /[А-Яа-яЁё]/);
  }
});

test("actual language change handler sends one partial update and retains drafts and running job", async () => {
  const h = languageHarness();
  h.fields.mode.value = "direct";
  h.fields.ram.value = "8192";
  h.fields.clientId.value = "unsaved-client-id";
  const pending = h.change("en");
  assert.equal(h.fields.interfaceLanguage.disabled, true);
  assert.deepEqual(h.requests[0].data, {action: "settings", language: "en"});
  assert.equal(h.requests[0].options.keepalive, true);
  assert.equal(h.run("state.language"), "ru", "Unacknowledged choice must not replace persisted state");
  h.fields.ram.value = "12288"; // A later edit while the request is pending wins.
  h.requests[0].resolve(response({ok: true, language: "en"}));
  await pending;
  assert.equal(h.run("state.language"), "en");
  assert.equal(h.context.document.documentElement.lang, "en");
  assert.equal(h.fields.ram.value, "12288");
  assert.equal(h.fields.mode.value, "direct");
  assert.equal(h.fields.clientId.value, "unsaved-client-id");
  assert.equal(h.fields.advancedAuth.hidden, false);
  assert.equal(h.fields.languageSaveStatus.textContent, "");
  assert.equal(h.fields.languageSaveStatus.hidden, true);
  assert.equal(h.run("state.job.id"), "active-download");
  assert.deepEqual(h.progress, ["active-download"]);
  assert.equal(h.main.scrollTop, 42);
  assert.deepEqual(h.notices, []);
});

test("failed locale save preserves the acknowledged language and allows an explicit retry", async () => {
  const h = languageHarness();
  const pending = h.change("de");
  h.requests[0].resolve(response({error: "Offline"}, false));
  await pending;
  assert.equal(h.run("state.language"), "ru");
  assert.equal(h.fields.interfaceLanguage.value, "ru");
  assert.equal(h.fields.interfaceLanguage.disabled, false);
  assert.match(h.fields.languageSaveStatus.textContent, /Не удалось сохранить язык/);
  assert.deepEqual(h.notices, ["Offline"]);
  const retry = h.change("de");
  h.requests[1].resolve(response({ok: true, language: "de"}));
  await retry;
  assert.equal(h.run("state.language"), "de");
});

test("closing the native window waits for the current language save and stops on its failure", async () => {
  for (const success of [true, false]) {
    const h = languageHarness(), document = h.context.document;
    const originalQuery = document.querySelector;
    document.body = {classList: {add() {}}};
    const bar = {hidden: true, parentElement: document.body, addEventListener() {},
      querySelector() {return null;}, matches() {return false;}};
    document.querySelector = selector => selector === "#windowBar" ? bar : originalQuery(selector);
    h.context.MutationObserver = class {observe() {}};
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/desktop.js"), "utf8"), h.context);
    h.context.window.DesktopUI.attach({attached: true, customChrome: true, marker: "a".repeat(24)});

    const changing = h.change("ja");
    const closing = h.context.window.DesktopUI.control("close");
    await new Promise(setImmediate);
    assert.equal(h.requests.length, 1, "The host must stay open until the locale write acknowledges");
    assert.deepEqual(h.requests[0].data, {action: "settings", language: "ja"});
    h.requests[0].resolve(response(success ? {ok: true, language: "ja"} : {error: "Language disk failure"}, success));
    await changing;
    await new Promise(setImmediate);
    if (success) {
      assert.equal(h.requests.length, 2);
      assert.equal(h.requests[1].data.action, "windowControl");
      assert.equal(h.requests[1].data.command, "close");
      h.requests[1].resolve(response({ok: true}));
      await closing;
      assert.equal(h.run("state.language"), "ja");
      assert.equal(h.context.window.BlockHarborClosing, true);
    } else {
      await closing;
      assert.equal(h.requests.length, 1, "A failed locale write must not close the host");
      assert.equal(h.run("state.language"), "ru");
      assert.notEqual(h.context.window.BlockHarborClosing, true);
      assert.ok(h.notices.includes("Language disk failure"));
    }
  }
});

test("a full state response requested before the saved language cannot roll it back", async () => {
  const h = languageHarness();
  const stale = h.run("updateAppState()");
  const pending = h.change("fr");
  h.requests[0].resolve(response({ok: true, language: "fr"}));
  await pending;
  h.states.at(-1).resolve(response({language: "ru", profiles: [], job: {id: "stale", busy: false}}));
  assert.equal(await stale, false);
  assert.equal(h.run("state.language"), "fr");
  assert.equal(h.context.document.documentElement.lang, "fr");
  assert.equal(h.run("state.job.id"), "active-download");
});

test("catalog, Friends and recorded error labels follow the locale without translating filenames", () => {
  const labels = ["Установить", "Выбрать выпуск", "Подключиться", "Установить моды", "Приглашений пока нет.",
    "Ошибки сборки", "Загружаем записи…", "Очистить", "Название сборки"];
  try {
    for (const {code} of i18n.languages) {
      i18n.setLanguage(code);
      for (const key of labels) {
        const expected = code === "ru" ? key : (core[key] || extra[key])[code];
        assert.equal(i18n.source(key),expected,code + " " + key);
      }
      assert.equal(i18n.html`<b>Ошибки сборки</b><pre>${"Моды.jar"}</pre>`,
        "<b>" + i18n.text("Ошибки сборки") + "</b><pre>Моды.jar</pre>");
    }
  } finally {i18n.setLanguage("ru");}
});
