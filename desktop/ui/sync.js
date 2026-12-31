"use strict";

// Only the Rust session can authorize a fix. Neither a dropped manifest nor a
// download link can supply a launch address or choose the local destination.
function createModSync({el, btn, run, status, changed}) {
  const panel = document.querySelector("#modSyncView");
  const dialog = document.querySelector("#syncDialog");
  const locales = localeNames;
  const maxBytes = 4 * 1024 * 1024;
  const preference = "bh4:sync:language";
  const languages = Object.keys(locales);
  let selection = 0;
  let lang = "ru";
  try {
    const saved = localStorage.getItem(preference) || localStorage.getItem("bh4:ui:language");
    if (languages.includes(saved)) lang = saved;
  } catch { /* Storage can be disabled. */ }

  let profile, undo, reportView, draft, timer, expiry, generation = 0;
  let mode = "guest", url = "", online = false, address = "", message = "";
  const t = key => syncText[lang]?.[key] || syncText.ru[key];
  const setId = (id, node) => {
    node.id = "sync" + id;
    return node;
  };
  const button = (id, key, icon, click, cls = "btn") =>
    setId(id, btn(t(key), cls, click, icon));
  const size = n => {
    const mib = n >= 1048576;
    const label = lang === "ru" ? ["КиБ", "МиБ"] : ["KiB", "MiB"];
    const value = mib ? n / 1048576 : Math.ceil(n / 1024);
    return value.toLocaleString(lang, {maximumFractionDigits: 1}) + " " + label[Number(mib)];
  };
  function textField(id, label, value, change, hint = "", limit = 2048) {
    const input = el("input", "", "field");
    if (id) setId(id, input);
    input.value = value;
    input.autocomplete = "off";
    input.dir = "ltr";
    input.spellcheck = false;
    input.placeholder = hint || label;
    input.setAttribute("aria-label", label);
    input.maxLength = limit;
    input.oninput = () => change(input.value);
    return input;
  }
  function tick(id, caption, value, change) {
    const label = el("label", "", "sync-tick");
    const box = setId(id, el("input"));
    box.type = "checkbox";
    box.checked = value;
    box.onchange = () => change(box.checked);
    label.append(box, el("span", t(caption)));
    return label;
  }
  function named(key, input) {
    const label = el("label", t(key), "sync-label");
    label.append(input);
    return label;
  }
  function picker(keys, value, label, change, name = t) {
    const field = el("select", "", "field");
    field.setAttribute("aria-label", label);
    field.append(...keys.map(k => new Option(name(k), k)));
    field.value = value;
    field.onchange = () => change(field.value);
    return field;
  }
  function block(cls = "") {
    return el("div", "", "sync-box panel " + cls);
  }
  function title(text, info) {
    const head = el("div", "", "sync-head");
    const h = setId("Title", el("h2", text));
    h.setAttribute("role", "status");
    head.append(h);
    if (info) head.append(el("p", info));
    return head;
  }
  function gameLabel(game) {
    return [loaders[game.loader] || game.loader, game.loaderVersion, "Minecraft " + game.minecraft]
      .filter(Boolean).join(" · ");
  }
  function isCurrent(ticket) {
    return ticket === generation && profile && active()?.id === profile && !panel.hidden;
  }
  function clearData() {
    generation++;
    clearTimeout(timer);
    if (dialog.open) dialog.close();
    draft = reportView = null;
    message = address = url = "";
    online = false;
  }
  function reset() {
    clearData();
    undo = profile = null;
    mode = "guest";
    panel.replaceChildren();
    dialog.replaceChildren();
  }
  async function open(id) {
    profile = id;
    const ticket = generation;
    // A legacy independent sync preference is loaded only when this view opens.
    if (!BlockHarborLocales.has(lang)) {
      const saved = lang;
      const loaded = await BlockHarborLocales.load(saved);
      if (!isCurrent(ticket)) return;
      if (!loaded && lang === saved) lang = "ru";
    }
    draw();
    try {
      const result = await status();
      if (isCurrent(ticket)) {
        undo = result.undo;
        draw();
      }
    } catch (error) {
      if (isCurrent(ticket)) report(error);
    }
  }
  function switchTo(next) {
    if (busy() || mode === next) return;
    clearData();
    mode = next;
    draw();
  }
  function startOver() {
    clearData();
    draw();
  }
  function alive() {
    if (Date.now() < expiry) return true;
    clearData();
    message = "stale";
    draw();
    return false;
  }
  function expireLater() {
    clearTimeout(timer);
    expiry = Date.now() + 15 * 60 * 1000;
    timer = setTimeout(() => {
      if (!busy() && !dialog.open) alive();
    }, 15 * 60 * 1000 + 100);
  }
  function draw() {
    const rtl = lang === "ar";
    panel.lang = dialog.lang = lang;
    panel.dir = dialog.dir = rtl ? "rtl" : "ltr";
    panel.setAttribute("aria-label", t("title"));
    const top = el("div", "", "sync-bar");
    const guest = button("Guest", "guest", "user", () => switchTo("guest"), "sync-choice");
    const host = button("Host", "host", "users", () => switchTo("host"), "sync-choice");
    guest.setAttribute("aria-pressed", String(mode === "guest"));
    host.setAttribute("aria-pressed", String(mode === "host"));
    const locale = setId("Language", picker(languages, lang, t("language"), async v => {
      const stamp = ++selection;
      if (!BlockHarborLocales.has(v)) {
        const loaded = await BlockHarborLocales.load(v);
        if (stamp !== selection || !locale.isConnected) return;
        if (!loaded) { locale.value = lang; return; }
      }
      lang = v;
      try { localStorage.setItem(preference, v); } catch { /* Keep it for this session. */ }
      draw();
      $("#syncLanguage").focus({preventScroll: true});
    }, k => locales[k]));
    top.append(guest, host);
    if (undo) {
      const revert = button("Undo", "undo", "restore", () => ask(true), "linkbtn");
      revert.setAttribute("aria-haspopup", "dialog");
      top.append(revert);
    }
    top.append(locale);
    panel.replaceChildren(top);
    if (message) {
      const note = el("p", t(message), "sync-note");
      note.setAttribute("role", "status");
      panel.append(note);
    }
    if (mode === "guest") panel.append(reportView ? guestPlan() : guestSource());
    else panel.append(draft ? editManifest() : hostSource());
  }
  function guestSource() {
    const box = setId("Drop", block("sync-source"));
    const file = button("Open", "open", "folder", () => load("file", ""), "btn main");
    const drop = el("div", "", "sync-drop");
    drop.append(file, el("span", t("drop")));
    const row = el("div", "", "sync-inline");
    const link = textField("Url", t("url"), url, value => {
      url = value;
      check.disabled = !value.trim();
    });
    link.type = "url";
    const check = button("Compare", "compare", "link", () => load("url", url.trim()));
    check.disabled = !url.trim();
    link.onkeydown = e => { if (e.key === "Enter") check.click(); };
    row.append(link, check);
    box.append(title(t("guestTitle"), t("guestInfo")), drop, row);
    return box;
  }
  async function load(kind, value) {
    const ticket = generation;
    if (!isCurrent(ticket) || mode !== "guest" || busy()) return;
    const data = await run("syncLoad", {kind, value}, t("checking"));
    if (!data || !isCurrent(ticket)) return;
    accept(data);
  }
  function accept(data) {
    reportView = data;
    url = "";
    undo = data.undo;
    message = "";
    expireLater();
    draw();
  }
  function hostSource() {
    const box = block("sync-source");
    const intro = title(t("hostTitle"), t("hostInfo"));
    const choice = el("div", "", "sync-consent");
    choice.append(tick("Online", "online", online, v => { online = v; }), el("p", t("privacy")));
    box.append(intro, choice, button("Build", "build", "share", build, "btn main"));
    return box;
  }
  async function build() {
    const ticket = generation;
    if (busy() || !isCurrent(ticket)) return;
    const result = await run("syncBuild", {online}, t("build"));
    if (!result || !isCurrent(ticket)) return;
    const {manifest} = result;
    draft = {
      token: result.token,
      manifest,
      allow: manifest.policy.allowedClientMods.join(", "),
      deny: manifest.forbidden.map(rule => rule.modId || rule.sha512).join(", "),
      links: new Map(),
      filter: ""
    };
    message = "";
    expireLater();
    draw();
  }
  const split = text => [...new Set(text.trim().split(/[,;\s]+/).filter(Boolean))];
  async function save() {
    const ticket = generation;
    if (busy() || !isCurrent(ticket) || !draft || !alive()) return;
    const manifest = structuredClone(draft.manifest);
    manifest.policy.allowedClientMods = split(draft.allow);
    manifest.forbidden = split(draft.deny).map(value =>
      /^[a-fA-F0-9]{128}$/.test(value) ? {sha512: value.toLowerCase()} : {modId: value});
    for (const file of manifest.files) {
      const url = draft.links.get(file.path)?.trim();
      if (url) file.sources = [{type: "github", url}];
    }
    const result = await run("syncSave", {token: draft.token, manifest}, t("save"));
    if (result && isCurrent(ticket)) {
      clearData();
      message = "saved";
      draw();
      notify(t("saved"));
    }
  }
  function exportRow(file) {
    const row = el("details", "", "sync-file");
    const label = el("summary");
    const line = el("div", "", "sync-inline");
    const hint = el("small", "", "sync-tag");
    const info = el("div", "", "sync-file-info");
    info.append(el("strong", [file.modId, file.version].join(" · ")), el("small", file.path));
    function describe() {
      const link = draft.links.get(file.path)?.trim();
      const source = link ? "GitHub" : sourceLabel(file);
      hint.textContent = [t(file.role), t(file.side), size(file.size), source].join(" · ");
      hint.classList.toggle("sync-attention", !link && !file.sources.length && file.role === "required" && file.side !== "server");
    }
    describe();
    line.append(info, hint);
    label.append(line);
    row.append(label);
    // Materialize the editor only on demand, even in a 2,000-file manifest.
    row.ontoggle = () => {
      if (!draft || !row.open || row.childElementCount > 1 || !row.isConnected) return;
      const fields = el("div", "", "sync-options");
      const role = picker(["required", "optional", "forbidden"], file.role, t("role"), v => {
        file.role = v;
        describe();
      });
      const side = picker(["both", "client", "server", "unknown"], file.side, t("side"), v => {
        file.side = v;
        describe();
      });
      fields.append(named("role", role), named("side", side));
      const saved = proof(file);
      const urls = [...saved.children].slice(1);
      const toggleUrls = () => {
        for (const url of urls) url.hidden = !!draft.links.get(file.path)?.trim();
      };
      toggleUrls();
      row.append(fields, saved);
      const link = textField("", t("custom"), draft.links.get(file.path) || "", value => {
        draft.links.set(file.path, value);
        toggleUrls();
        describe();
      }, "https://github.com/…/releases/download/…");
      link.type = "url";
      row.append(named("custom", link));
    };
    return row;
  }
  function editManifest() {
    const {manifest} = draft;
    const page = setId("Preview", el("div"));
    const box = block();
    const head = el("div", "", "sync-inline");
    head.append(title(t("preview"), gameLabel(manifest.game)),
      button("Reset", "reset", "refresh", startOver, "linkbtn"));
    const rules = el("section", "", "sync-rules");
    const inputs = el("div", "", "sync-options");
    const strict = tick("Strict", "strict", manifest.policy.extraMods === "strict", v => {
      manifest.policy.extraMods = v ? "strict" : "warn-unless-client-only";
    });
    inputs.append(
      named("allow", textField("Allow", t("allow"), draft.allow, v => { draft.allow = v; }, t("comma"), 32000)),
      named("deny", textField("Deny", t("deny"), draft.deny, v => { draft.deny = v; }, t("bannedIds"), 260000)));
    rules.append(el("h3", t("policy")), strict, el("p", t("strictInfo")), inputs);
    box.append(head, rules);
    const tools = el("div", "", "sync-inline sync-tools");
    const rows = el("div", "", "sync-list");
    const files = manifest.files;
    const visible = files.map(file => exportRow(file));
    const empty = el("p", t("empty"));
    rows.append(...visible, empty);
    const filter = textField("Filter", t("filter"), draft.filter, v => {
      draft.filter = v;
      applyFilter();
    });
    function applyFilter() {
      const key = draft.filter.toLowerCase().trim();
      visible.forEach((row, i) => {
        row.hidden = ![files[i].modId, files[i].path].some(v => v.toLowerCase().includes(key));
      });
      empty.hidden = visible.some(row => !row.hidden);
    }
    applyFilter();
    tools.append(el("h3", t("files") + " · " + files.length), filter);
    const actions = el("div", "", "sync-inline sync-export");
    actions.append(el("p", t("exportInfo")), button("Save", "save", "download", save, "btn main"));
    box.append(actions);
    const list = block("sync-list-box");
    list.append(tools, rows);
    page.append(box, list);
    return page;
  }
  const {sourceLabel, proof, actionRow, groupRows} = createSyncRows({el, t, size, getView: () => reportView});
  function guestPlan() {
    const {manifest, plan, incompatible} = reportView;
    const result = setId("Results", el("div"));
    const box = block();
    const row = el("div", "", "sync-inline");
    const key = incompatible ? "incompatible" : !plan.allowed ? "blocked"
      : plan.items.some(i => i.status === "unknown") ? "ready" : "matched";
    const head = title(t(key), gameLabel(manifest.game));
    if (plan?.allowed) head.classList.add("sync-ok");
    row.append(head, button("Reset", "reset", "refresh", startOver, "linkbtn"));
    box.append(row);
    result.append(box);
    if (incompatible) {
      box.append(button("Create", "create", "plus", () => openEditor(null, manifest.game), "btn main"));
      return result;
    }
    if (plan.canFix && !plan.allowed && reportView.token) {
      const actions = el("div", "", "sync-inline sync-fix");
      const fix = button("Fix", "fix", "puzzle", () => ask(false), "btn main");
      fix.setAttribute("aria-haspopup", "dialog");
      actions.append(el("span", t("total") + " · " + size(plan.downloadBytes)), fix);
      box.append(actions);
    }
    if (plan.allowed && reportView.token && active()?.installed && !needsProfile()) {
      const match = /^1\.(\d+)(?:\.|-|$)/.exec(active().version);
      const legacy = !!match && Number(match[1]) < 20;
      const fields = el("div", "", "sync-inline sync-fix");
      const endpoint = textField("Address", t("address"), address, value => {
        address = value;
        join.disabled = !value.trim();
      }, "play.example.org:25565", 255);
      const join = button("Join", legacy ? "legacy" : "join", "play", () => {
        if (!isCurrent(generation) || !alive() || !address.trim() || busy()) return;
        start("launch", undefined, undefined, {address: address.trim(), token: reportView.token, legacy});
      }, "btn main");
      join.disabled = !address.trim();
      fields.append(endpoint, join);
      box.append(fields);
      if (legacy) box.append(el("p", t("legacyHelp")));
    }
    groupRows(plan.items, result);
    return result;
  }
  function ask(revert) {
    const ticket = generation;
    if (busy() || !isCurrent(ticket) || dialog.open || (!revert && !alive())) return;
    if (revert ? !undo : !reportView?.plan?.canFix) return;
    const token = revert ? undo : reportView.token;
    const main = setId("DialogTitle", el("h2", t(revert ? "undoTitle" : "fixTitle")));
    const dest = el("p", active().name, "mod-destination");
    const body = setId("Review", el("div"));
    const actions = el("div", "", "dialog-actions");
    const cancel = button("Cancel", "cancel", "", () => dialog.close());
    cancel.autofocus = true;
    const confirm = button("Confirm", revert ? "undo" : "apply", "", () => {
      if (confirm.disabled || !dialog.open || busy() || !isCurrent(ticket)) return;
      const large = !!$("#syncLarge")?.checked;
      dialog.close();
      if (revert || alive()) apply(revert, token, large);
    }, "btn main");
    if (revert) {
      body.append(el("p", t("undoInfo")));
    } else {
      const {items, downloadBytes} = reportView.plan;
      dest.append(" · " + t("total") + " · " + size(downloadBytes));
      body.append(el("p", t("safety")));
      const changes = items.filter(item => item.action !== "none");
      body.append(...changes.map(item => actionRow(item, true)));
      if (downloadBytes > 500 * 1024 * 1024) {
        confirm.disabled = true;
        body.append(tick("Large", "large", false, value => { confirm.disabled = !value; }));
      }
    }
    actions.append(cancel, confirm);
    dialog.replaceChildren(main, dest, body, actions);
    dialog.showModal();
    body.scrollTop = 0;
  }
  async function apply(revert, token, large) {
    const ticket = generation;
    const result = revert ? await run("syncUndo", {token}, t("undo"))
      : await run("syncFix", {token, large}, t("fix"));
    if (!isCurrent(ticket)) return;
    // Once submitted, a fix is consumed even if a download fails. Re-read
    // history after cancellation in case the atomic commit just completed.
    changed();
    if (!result) {
      const current = profile;
      reset();
      await open(current);
      return;
    }
    clearData();
    undo = result.undo;
    if (!revert) accept(result);
    else draw();
    notify(t(revert ? "undone" : "fixed"));
  }
  function connect() {
    panel.setAttribute("aria-label", t("title"));
    // Prevent WebView from navigating to a dropped file. Only a guest's
    // visible file target may import one, and only its text crosses IPC.
    const files = e => e.dataTransfer?.types.includes("Files");
    const dropZone = e => e.target.closest?.("#syncDrop");
    // Disabling Tauri native file handling must not let a URL dragged onto
    // an empty area navigate the launcher away from the trusted local UI.
    const blockLink = event => {
      if (event.dataTransfer?.types.includes("text/uri-list") && !event.target.closest?.("input,textarea")) {
        event.preventDefault();
      }
    };
    document.addEventListener("dragover", event => {
      if (!files(event)) return blockLink(event);
      event.preventDefault();
      const zone = dropZone(event);
      event.dataTransfer.dropEffect = zone && !busy() ? "copy" : "none";
      if (zone && !busy()) zone.classList.add("sync-over");
    });
    document.addEventListener("dragleave", event => {
      const zone = dropZone(event);
      if (zone && !zone.contains(event.relatedTarget)) zone.classList.remove("sync-over");
    });
    document.addEventListener("drop", async event => {
      if (!files(event)) return blockLink(event);
      event.preventDefault();
      const zone = dropZone(event);
      if (!zone) return;
      zone.classList.remove("sync-over");
      const ticket = generation;
      if (!isCurrent(ticket) || busy() || mode !== "guest") return;
      const list = event.dataTransfer.files;
      const file = list[0];
      if (list.length !== 1 || !file.name.toLowerCase().endsWith(".bhsync.json") ||
          !file.size || file.size > maxBytes) return report(t("invalidDrop"));
      let value;
      try {
        value = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
      } catch {
        if (isCurrent(ticket)) report(t("invalidDrop"));
        return;
      }
      if (isCurrent(ticket) && zone.isConnected && !busy()) load("text", value);
    });
  }
  // A global change keeps the current host/guest draft and consent state.
  window.addEventListener("bhSyncLanguage", ({detail}) => {
    if (!languages.includes(detail)) return;
    selection++;
    lang = detail;
    try { localStorage.setItem(preference, lang); } catch { /* Session only. */ }
    panel.setAttribute("aria-label", t("title"));
    if (profile && !panel.hidden) draw();
  });
  return {open, reset, connect};
}
