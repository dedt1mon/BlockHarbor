"use strict";

// An embedded route keeps search, categories, results and version choices together.
function createAddonCatalog(prefix, search, exit, current) {
  const part = name => document.getElementById(prefix + name);
  const dialog = part("Catalog"), field = part("Query");
  const detail = part("Versions");
  let trigger, primary, original, session = 0;
  // A background install may finish while another row's version picker is open.
  // Refresh its ordinary button, leaving the chosen version and its handler intact.
  function base(row) {
    return trigger?.closest("[data-project]") === row ? original : row.querySelector(".mod-options .btn");
  }
  // Clone a static, listener-free action group. Each result still owns
  // its own handlers, profile and destination after a filter change.
  const controls=document.createElement("div");
  controls.className="mod-options";
  const primaryTemplate=document.createElement("button"), arrow=document.createElement("button");
  primaryTemplate.className="btn main";
  arrow.className="linkbtn";
  arrow.dataset.versions="";
  arrow.setAttribute("aria-controls",detail.id);
  arrow.setAttribute("aria-expanded","false");
  arrow.append(Authors.glyph("down"));
  controls.append(primaryTemplate,arrow);
  function actions(title) {
    const group=controls.cloneNode(true), choose=group.lastElementChild;
    choose.setAttribute("aria-label","Выбрать версию · "+title);
    return {group,choose,install:group.firstElementChild};
  }
  function collapse(focus = false) {
    if (!trigger) return;
    const origin = trigger;
    primary.replaceWith(original);
    trigger = primary = original = null;
    detail.hidden = true;
    dialog.append(detail);
    origin.setAttribute("aria-expanded", "false");
    if (focus) origin.focus({preventScroll: true});
  }
  function expand(button) {
    const same = trigger === button;
    collapse();
    if (same) return false;
    // A single action applies the selected version, including for installed projects.
    original = base(button.closest("[data-project]"));
    primary = original.cloneNode(false);
    primary.classList.remove("mod-present");
    primary.removeAttribute("title");
    primary.textContent = "Установить";
    primary.disabled = true;
    original.replaceWith(primary);
    trigger = button;
    button.setAttribute("aria-expanded", "true");
    button.closest("[data-project]").append(detail);
    detail.hidden = false;
    // A local release list arrives before the next paint. Avoid forcing
    // layout of the old contents immediately before replacing the select.
    if (prefix==="mod") requestAnimationFrame(()=>{
      if (trigger===button) detail.scrollIntoView({block:"nearest"});
    });
    else detail.scrollIntoView({block:"nearest"});
    return true;
  }
  function open() {
    dialog.hidden = false;
    field.focus({preventScroll: true});
  }
  function close() {
    ++session;
    collapse();
    dialog.hidden = true;
  }
  async function review(run) {
    const stamp = ++session;
    const focus = trigger || document.activeElement;
    collapse();
    try {
      await run();
    } finally {
      if (session === stamp && current() && document.activeElement === document.body && !document.querySelector("dialog[open]")) {
        (focus?.isConnected && !focus.disabled ? focus : field).focus({preventScroll:true});
      }
    }
  }
  dialog.onkeydown = event => {
    if (event.key !== "Escape" || event.defaultPrevented || !current()) return;
    if (event.target.type === "search" && event.target.value) return;
    event.preventDefault();
    event.stopPropagation();
    if (trigger) collapse(true);
    else exit();
  };
  return {open, close, expand, collapse, review, base, actions, install: () => primary};
}


// Reserve the immutable destination and request until the native write
// completes. submitWork serializes writers, including both phases of an
// install. Do not send a second plan for a double-click on a running task.
const queueAddon = (() => {
  const submitted = new Set();
  return (id, fields, run, upload) => {
    const key = JSON.stringify([id,...fields]);
    if (submitted.has(key)) return Promise.resolve(null);
    submitted.add(key);
    // Work targeting a live JVM is validated when the last window exits.
    // A map install only creates a new save and can proceed immediately.
    return submitWork(id,key,()=>LocalTransfer.run(upload,run),fields[0] !== "worldMap").finally(() => {
      submitted.delete(key);
      // Visual packs and data packs can also have mod dependencies.
      if (["mods","visual","datapack"].includes(fields[0]) && page==="maps")
        Maps.refreshRequirements(id);
    });
  };
})();

// The Install button is the user's consent. Native validation still runs, and
// the only thing sent to confirm is its one-shot token for the original target.
async function applyAddon(id, plan, commit, discard) {
  if (!plan) return null;
  let applied = false;
  try {
    if (!model.profiles.some(p=>p.id === id)) return null;
    if (plan.blocked || !plan.token || (plan.changes && !plan.changes.length)) {
      const note=plan.warnings?.join("\n") || (plan.blocked ? "Обнаружен конфликт" : "Нет изменений");
      if (plan.blocked) LocalTransfer.issue(note); else notify(note);
      return null;
    }
    const result = await commit(plan.token);
    applied = !!result;
    if (applied && plan.warnings?.length) {
      const warnings = plan.warnings.filter(value => !value.startsWith("В сборке не найден активный Iris"));
      if (warnings.length) LocalTransfer.issue(warnings.join("\n"));
    }
    return result;
  } finally {
    if (plan.token && !applied) await discard(plan.token).catch(report);
  }
}

// The selected set must never include a file hidden by a filter or a
// read-only item. Batch actions receive the same filenames as row gestures.
function addonSelection(prefix, items, selected, options = {}) {
  const part = name => document.getElementById(prefix+name);
  const root = part("Rows"), rows = [...root.children];
  const entries = options.editable ? items.filter(options.editable) : items;
  const ids = new Set(entries.map(item => item.file));
  const eligible = new Map(rows.map((row,i)=>[row,items[i]?.file]));
  const all = part("All"), label = part("Selection");
  const enable = part("Enable"), disable = part("Disable");
  part("Batch").hidden = !items.length;
  all.disabled = !entries.length;
  for (const id of selected) if (!ids.has(id)) selected.delete(id);
  function refresh() {
    const group = entries.filter(item => selected.has(item.file));
    for (const [row,id] of eligible) PickRows.mark(row,selected.has(id),ids.has(id));
    PickRows.all(all,group.length>0 && group.length===entries.length,group.length);
    const title=group.length ? "Выбрано " + Authors.count.format(group.length) : "Выбрать все";
    if (label.dataset.selection!==title) {
      label.dataset.selection=title;
      label.textContent=title;
    }
    if (enable && disable) {
      // In a mixed selection disable only the active files. Once all are
      // off, the same slot offers Enable.
      const target = group.length ? group : entries;
      const allOff = target.length > 0 && target.every(item => item.enabled === false);
      enable.hidden = !allOff;
      disable.hidden = allOff;
      enable.disabled = !group.length || !allOff;
      disable.disabled = !group.length || allOff;
    }
    part("Remove").disabled = !group.length;
  }
  PickRows.bind(root,{
    items:()=>rows,
    enabled:row=>ids.has(eligible.get(row)),
    selected:row=>selected.has(eligible.get(row)),
    set(row,value) {
      const id=eligible.get(row);
      if(value) selected.add(id);
      else selected.delete(id);
    },
    sync:refresh
  });
  all.onclick = () => {
    const checked = selected.size===ids.size;
    selected.clear();
    if (!checked) for (const id of ids) selected.add(id);
    refresh();
  };
  refresh();
}

// The native inventory includes a lightweight preview. Fetch independent
// physical-pixel variants only for visible rows in the current profile.
// The backend caches by file identity, not just by archive name.
const InstalledIcons = (() => {
  const queue = new Map(), watches = new WeakMap();
  let activeJobs = 0;
  const prefix = "data:image/png;base64,";
  const lists = ["#modRows", "#visualRows", "#dataRows"];
  const removed = new MutationObserver(changes => {
    for (const change of changes) for (const row of change.removedNodes) {
      if (row.isConnected || !row.querySelector) continue;
      const node = row.querySelector(".visual-icon,.mod-badge");
      if (node) {
        watches.get(node)?.();
        queue.delete(node);
      }
    }
  });
  for (const selector of lists) removed.observe(document.querySelector(selector),{childList:true});

  function pump() {
    while (activeJobs < 3 && queue.size) {
      const [node, task] = queue.entries().next().value;
      queue.delete(node);
      if (!HarborImages.isVisible(node)) continue;
      activeJobs++;
      task().catch(()=>{}).finally(()=>{ activeJobs--; pump(); });
    }
  }

  function mount(item, node, id, kind, world) {
    Authors.installed(item,node);
    if (!id || !item.file || !window.HarborImages) return node;
    let wanted = 0, loaded = 0;
    const watch = HarborImages.watch(node, tier => {
      const edge = Math.min(tier,512);
      if (loaded >= edge) return;
      wanted = edge;
      queue.set(node,async () => {
        const src = await invoke("mods",{id, op:{action:"localIcon",kind,file:item.file,world,edge}});
        if (!HarborImages.isVisible(node) || edge !== wanted) return;
        if (src===null) return Authors.remoteFallback(node,item.project);
        if (typeof src !== "string" || !src.startsWith(prefix) || src.length > 2*1024*1024) return;
        const image = await HarborImages.swap(node,src,null,img=>{
          // Minecraft's original small textures are intentionally pixel art.
          img.style.imageRendering = Math.max(img.naturalWidth,img.naturalHeight)<=64 ? "pixelated" : "auto";
        });
        if (!image) return;
        loaded = edge;
        node.dataset.localIconReady = "1";
        node.classList.add("catalog-cover");
      });
      pump();
    });
    watches.set(node,watch);
    return node;
  }
  return {mount};
})();

// Only IDs, opaque plan tokens and file names cross IPC. Rust owns every path,
// validates the chosen JARs and calculates dependency and compatibility results.
const Mods = (() => {
  const {count, short} = Authors;
  const channels = {release: "Релиз", beta: "Бета", alpha: "Альфа"};
  const request = (id, action, fields = {}) => invoke("mods", {id, op: {action, ...fields}});
  const target = p => [p.name, loaders[p.loader], "Minecraft " + p.version].join(" · ");
  let current, catalog = false, offset = 0, ticket = 0, inventorySeq = 0, timer;
  let items = [], visible = [], pending, intent, rollback;
  const picked = new Set();
  let picker, shownVersions, shownLanguage, shownDirect;
  // Rust keeps one authenticated update offer. Share its one check between
  // the inventory badge and the panel. Never keep a token in browser storage.
  let area = "installed", scanTimer, reportCache, signature;
  const expiresIn = 14 * 60 * 1000;
  // Background checks remain shared with the update workflow, without
  // exposing a second action in the installed mods toolbar.
  function badge(n = 0, checking = false) {
    const view = $("#modUpdateView");
    view.dataset.available = String(n);
    view.setAttribute("aria-busy",String(checking));
  }
  function invalidateUpdates() {
    clearTimeout(scanTimer);
    reportCache = null;
    badge();
  }
  function scanUpdates(id, fields, force = false) {
    clearTimeout(scanTimer);
    if (!current || id !== current || active()?.id !== id) return Promise.resolve(null);
    const channel = fields.alpha ? "alpha" : fields.beta ? "beta" : "release";
    const cached = reportCache;
    if (!force && cached?.id === id && cached.channel === channel &&
        (cached.pending || cached.expires > Date.now())) return cached.promise;
    const state = reportCache = {id, channel, pending:true};
    badge(0, true);
    state.promise = request(id, "updates", fields).then(report => {
      if (state !== reportCache) return null;
      if (!report || !Array.isArray(report.items)) throw Error("Не удалось проверить обновления");
      state.pending = false;
      state.expires = Date.now() + expiresIn;
      state.available = report.items.length;
      if (id === current) {
        badge(state.available);
        if (area === "installed") scheduleUpdates();
      }
      return {...report, expires:state.expires};
    }).catch(error => {
      if (state === reportCache) invalidateUpdates();
      throw error;
    });
    return state.promise;
  }
  function scheduleUpdates() {
    clearTimeout(scanTimer);
    const id = current;
    if (!id || area !== "installed") return;
    if (!items.some(m => m.enabled)) return badge();
    if (reportCache?.id === id) {
      if (reportCache.pending) return badge(0,true);
      if (reportCache.expires > Date.now()) {
        badge(reportCache.available);
        scanTimer = setTimeout(scheduleUpdates, reportCache.expires - Date.now() + 10);
        return;
      }
    }
    badge();
    scanTimer = setTimeout(() => {
      if (id !== current || area !== "installed" || page !== "mods" || document.hidden) return;
      // No foreground job, transient message or install when opening the tab.
      const level = $("#modUpdateChannel").value;
      scanUpdates(id, {beta:level!=="release", alpha:level==="alpha"}).catch(()=>{});
    }, 450);
  }

  const updates = createModUpdates({
    el, prepare, bytes, count, scanUpdates, manage:()=>tab(false), openBackups
  });
  const modSync = createModSync({
    el, btn, run,
    status: () => localRequest(current, "syncStatus", {}, "Читаем журнал модов"),
    changed: () => {
      $("#modCount").textContent = "";
      $("#modUndo").hidden = true;
      items = [];
      rollback = null;
      invalidateUpdates();
      updates.receipt(null);
    }
  });

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }
  function btn(label, cls, click, icon) {
    const button = el("button", "", cls);
    if (icon) button.replaceChildren(Authors.glyph(icon));
    if (label) button.append(label);
    button.onclick = click;
    return button;
  }
  function sync() {
    if (page !== "mods") {
      Authors.leave("mods");
      if (current) {
        picker.close();
        invalidate();
        updates.reset();
        modSync.reset();
      }
      current = null;
      return;
    }
    const p = active();
    // Joining from this tab runs a diagnostic preflight. Keep its preview
    // intact, or the inventory reload would acquire the job before launch.
    if (job?.kind === "diagnostics" && current && p?.id === current) return;
    const waiting = interfaceLocked();
    const ready = p && p.loader !== "vanilla" && !waiting;
    $("#modWorkspace").hidden = !ready;
    $("#modTools").hidden = !ready || area !== "installed";
    $("#modIntro").hidden = !!ready;
    if (!ready) {
      Authors.leave("mods");
      if (current) { updates.reset(); modSync.reset(); }
      current = null;
      invalidate();
      $("#modIntro p").textContent = waiting
        ? (job?.playing ? "Выйди из игры, чтобы изменить моды." : "Дождись завершения текущей операции.")
        : !p ? "Для установки модов создай сборку с загрузчиком."
        : "Для модов выбери сборку с Forge, NeoForge или Fabric.";
      $("#modIntro [data-create]").hidden = waiting;
      return;
    }
    if (current !== p.id) {
      current = p.id;
      $("#modCount").textContent = "";
      $("#modUndo").hidden = true;
      $("#modFilter").value = "";
      $("#modQuery").value = "";
      $("#modCategory").value = "";
      $("#modOrder").value = "relevance";
      if (reportCache?.id !== current) {
        invalidateUpdates();
        signature = undefined;
        $("#modUpdateChannel").value = "release";
      }
      updates.receipt(null);
      tab(false);
    }
  }

  function invalidate() {
    clearTimeout(timer);
    return ++ticket;
  }
  const localRequest = request;
  function tab(browse, updating = false, syncing = false) {
    invalidate();
    catalog = browse;
    clearTimeout(scanTimer);
    area = browse ? "catalog" : updating ? "updates" : syncing ? "sync" : "installed";
    $("#modManage").setAttribute("aria-pressed", String(!browse && !updating && !syncing));
    $("#modBrowse").setAttribute("aria-pressed", String(browse));
    $("#modTools").hidden = browse || updating || syncing;
    $("#modSyncView").hidden = !syncing;
    $("#modImport").hidden = $("#modBrowse").hidden = updating || syncing;
    $("#modUpdateView").hidden = !updating;
    if (!browse) { Authors.leave("mods"); picker.close(); }
    $("#modLocal").hidden = browse || updating || syncing;
    modSync.reset();
    if (updating) return updates.open(current);
    updates.reset();
    if (syncing) return modSync.open(current);
    if (browse) {
      picker.open();
      search(0);
      $("#modQuery").focus({preventScroll: true});
    } else list();
  }
  function empty(message, retry = false) {
    $("#modEmpty").hidden = !message;
    $("#modEmpty p").textContent = message;
    $("#modRetry").hidden = !retry;
  }
  let inventoryOwner, loadingInventory=false;
  function readingInventory(value) {
    loadingInventory=value;
    const rows=$("#modRows");
    rows.inert=$("#modBatch").inert=value;
    if (value) rows.setAttribute("aria-busy","true");
    else rows.removeAttribute("aria-busy");
  }
  async function list() {
    const next = intent;
    intent = null;
    const seq = ++inventorySeq;
    const id = current;
    readingInventory(true);
    if (id!==inventoryOwner || !$("#modRows").firstElementChild) {
      items = [];
      visible = [];
      rollback = null;
      $("#modCount").textContent = "";
      $("#modRows").replaceChildren();
      $("#modBatch").hidden = true;
      $("#modUndo").hidden = true;
      empty("");
    }
    try {
      const read = localRequest(id, "list", {}, "Читаем файлы модов");
      if (!next?.repair && !next?.skinLoader && id && !catalog) {
        const args = {query:"",sort:"relevance",category:"",offset:0};
        Authors.preload(["mods",id,active().loader,active().version],args,()=>request(id,"search",args));
      }
      const result = await readInventory(read, () => {
        if (seq === inventorySeq && id === current && !$("#modRows").firstElementChild)
          empty("Читаем файлы модов…");
      });
      if (id !== current || seq !== inventorySeq) return;
      if (next?.query && result.items.some(item => item.file === next.query || item.ids.includes(next.query))) {
        $("#modFilter").value = next.query;
      }
      installed(result);
      if (next?.repair) prepare("repair");
      if (next?.skinLoader === current && current) {
        prepare("plan", {project: "idMHQ4n2", version: "MIqTJrm5"});
      }
    } catch (error) {
      if (id === current && seq === inventorySeq) {
        readingInventory(false);
        inventoryOwner=null;
        items=visible=[];
        $("#modRows").replaceChildren();
        $("#modBatch").hidden=true;
        $("#modCount").textContent="";
        empty(error?.message || String(error), true);
      }
    }
  }
  // Visual packs may install mods while the user is browsing this tab.
  // Keep the current filter/catalog and never overwrite a newer inventory.
  async function filesChanged(id) {
    if (reportCache?.id === id) invalidateUpdates();
    if (active()?.id !== id) return;
    const seq = inventorySeq;
    const result = await request(id, "list");
    if (active()?.id !== id || seq !== inventorySeq) return;
    if (current === id) {
      installed(result);
      if (area === "updates") updates.open(id);
    }
    else window.Classic?.inventoryCount(id, "mods", result.items.length);
  }
  function installed(result) {
    readingInventory(false);
    inventoryOwner=current;
    ++inventorySeq;
    items = result.items;
    const next = JSON.stringify(items.map(m => [m.file, m.version, m.size, m.enabled]));
    if (signature !== undefined && next !== signature) invalidateUpdates();
    signature = next;
    rollback = result.rollback;
    updates.receipt(rollback);
    scheduleUpdates();
    $("#modCount").textContent = count.format(items.length);
    window.Classic?.inventoryCount(current, "mods", items.length);
    $("#modUndo").hidden = !rollback;
    renderLocal();
    if (catalog) {
      for (const row of $("#modHits").children) markInstalled(row);
    }
  }
  function renderLocal() {
    if (loadingInventory) return;
    picked.clear();
    const filter = $("#modFilter").value.toLowerCase().trim();
    visible = items.filter(m =>
      !filter || [m.name, m.file, m.version, ...m.ids].some(s => s.toLowerCase().includes(filter)));
    $("#modRows").replaceChildren(...visible.map(modRow));
    selection();
    if (visible.length) empty("");
    else if (items.length || filter) empty("Модов с такими параметрами нет.");
    else empty("В сборке пока нет модов. Выбери мод в каталоге или перетащи сюда файл .jar либо ZIP-архив с модами.");
  }
  function selection() {
    addonSelection("mod", visible, picked);
  }
  function bytes(size) {
    return size >= 1048576 ? short.format(size / 1048576) + " МиБ" : count.format(Math.ceil(size / 1024)) + " КиБ";
  }
  function edit(mode) {
    const files = items.filter(m => picked.has(m.file) &&
      (mode === "remove" || m.enabled === (mode === "disable"))).map(m => m.file);
    if (files.length) prepare("edit", {files, mode});
  }
  function modRow(m) {
    const row = el("div", "", "mod-row");
    row.classList.toggle("disabled", !m.enabled);
    const info = el("div", "", "mod-info");
    const heading = el("div", "", "mod-label");
    heading.append(el("strong", m.name || m.file));
    if (m.version) heading.title = m.version;
    info.append(heading);
    const file = el("small", m.file, "mod-file");
    file.title = m.file;
    info.append(file);
    for (const issue of m.issues) info.append(el("p", issue, "mod-issue"));
    const editOne = mode => prepare("edit", {files: [m.file], mode});
    const toggle = btn(m.enabled ? "Включён" : "Выключен", "mod-toggle",
      () => editOne(m.enabled ? "disable" : "enable"));
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-checked", String(m.enabled));
    toggle.setAttribute("aria-label", "Включить мод " + (m.name || m.file));
    toggle.title = m.enabled ? "Выключить" : "Включить";
    const remove = btn("", "tool trash", () => editOne("remove"), "trash");
    remove.title = "Удалить мод";
    remove.setAttribute("aria-label", "Удалить " + m.file);
    const icon = el("span", "", "visual-icon");
    icon.replaceChildren(Authors.glyph("puzzle"));
    icon.setAttribute("aria-hidden", "true");
    row.append(InstalledIcons.mount(m,icon,current,"mod"));
    const version = el("small", m.version || "Локальный файл", "addon-version");
    if (m.source) version.append(el("small", m.source));
    row.append(info, version, el("small", bytes(m.size), "addon-size"), toggle, remove);
    return row;
  }

  function search(next, wait = 0) {
    Authors.leave("mods");
    picker.collapse();
    const seq = invalidate();
    offset = next;
    const transition = Authors.beginPage("mod",current);
    if (!transition.keep) $("#modResult").textContent = "Ищем совместимые моды…";
    $("#modTryAgain").hidden = true;
    const run = async () => {
      const args = {query: $("#modQuery").value.trim(), sort: $("#modOrder").value,
        category: $("#modCategory").value, offset};
      try {
        const id = current;
        const paint = pageResult => {
          const {hits, total, more} = pageResult;
          if (seq !== ticket) return;
          $("#modResult").textContent = Authors.summary(pageResult,
            "По этому запросу нет совместимых модов.");
          transition.commit();
          $("#modHits").replaceChildren(...hits.map(hitRow));
          const hasNext=more ?? offset + 20 < total;
          $("#modPages").hidden = !offset && !hasNext;
          $("#modPrev").disabled = offset === 0;
          $("#modNext").disabled = !hasNext;
          $("#modPage").textContent = "Страница " + (offset / 20 + 1);
        };
        paint(await Authors.page(["mods",id,active().loader,active().version], args,
          () => request(id, "search", args),paint));
      } catch (error) {
        if (seq !== ticket) return;
        transition.fail();
        $("#modResult").textContent = error?.message || error;
        $("#modTryAgain").hidden = false;
      }
    };
    if (wait) timer = setTimeout(run, wait);
    else run();
  }
  function hitRow(hit, index) {
    const row = el("div", "", "mod-hit panel");
    row.dataset.project = hit.id;
    const badge = el("span", Array.from(hit.title.trim())[0]?.toUpperCase() || "•", "mod-badge");
    badge.setAttribute("aria-hidden", "true");
    const {root:info} = Authors.caption(row,hit);
    // Only a publisher-only card pins its default. A merged card and the
    // automatic menu choice use the same native release resolver.
    if (hit.githubOnly) {
      const versions = hit.publisher.versions;
      const recommended = versions.find(v => v.kind === "release") || versions.find(v => v.kind === "beta");
      row.dataset.authorVersion = recommended?.id || "";
    }

    const {group,choose:versions,install}=picker.actions(hit.title);
    const id = current;
    const load = Authors.bind(row, index, hit, ["mods",id,active().loader,active().version],
      () => request(id, "versions", {project:hit.id}),
      () => request(id, "versions", {project:hit.id,preview:true}), () => {
        // The shared picker lives inside the expanded row. Return it to
        // the catalog before removing a project invalidated by live data.
        if (row.contains($("#modVersions"))) picker.collapse();
        if (hit.publisher?.versions?.length && current===id && catalog) {
          row.replaceWith(hitRow({...hit,githubOnly:true},index));
        } else {
          row.remove();
          if (!$("#modHits").childElementCount)
            $("#modResult").textContent = "По этому запросу нет совместимых модов.";
        }
      });
    versions.onclick=()=>choose(hit,versions,load);
    row.append(Authors.cover(hit,badge), info, group);
    markInstalled(row,install);
    return row;
  }
  function markInstalled(row,install=picker.base(row)) {
    const local = Authors.installedProject(items, row.dataset.project);
    install.disabled = !!local?.enabled;
    install.classList.toggle("mod-present", !!local?.enabled);
    if (local) {
      install.innerHTML = local.enabled ? ic("check") + "Установлен" : "Включить";
      install.onclick = local.enabled ? null : () => picker.review(() => prepare("edit", {files: [local.file], mode: "enable"}));
    } else {
      install.textContent = "Установить";
      install.onclick = row.dataset.authorVersion === "" ? () => row.querySelector(".linkbtn").click()
        : () => picker.review(() => prepare("plan", {project: row.dataset.project, version: row.dataset.authorVersion || ""}));
    }
  }
  function destination(dialog, profile) {
    const box = dialog.querySelector(".mod-destination");
    box.textContent = box.title = target(profile);
  }
  async function choose(hit, button, load) {
    if (!picker.expand(button)) return;
    const dialog = $("#modVersions"), select = $("#modVersion"), hint = $("#modChannelHint");
    const seq = invalidate();
    const apply = picker.install();
    $("#modVersionLabel").hidden = true;
    hint.textContent = "Получаем список версий…";
    try {
      const result = await load();
      const versions = result.versions;
      if (seq !== ticket || dialog.hidden) return;
      if (!versions.length) {
        hint.textContent = "Совместимых версий нет.";
        return;
      }
      // The shared select survives a collapse. Keep its native option
      // nodes only for the exact immutable version list and locale.
      if (shownVersions===versions && shownDirect===result.direct && shownLanguage===document.documentElement.lang) {
        select.selectedIndex=0;
      } else {
        const options = versions.map(v => {
          const label = [v.number || v.name, channels[v.kind], Authors.date(v.date)];
          return new Option(label.filter(Boolean).join(" · "), v.id);
        });
        Authors.options(select, options, result.direct, "Подобрать автоматически");
        shownVersions=versions;
        shownDirect=result.direct;
        shownLanguage=document.documentElement.lang;
      }
      $("#modVersionLabel").hidden = false;
      apply.disabled = false;
      select.onchange = () => {
        const chosen = versions.find(v => v.id === select.value);
        hint.textContent = !chosen ? ""
          : chosen.kind === "alpha" ? "Это ранняя альфа-версия. Возможны сбои и потеря данных мира."
          : chosen.kind === "beta" ? "Это бета-версия. Возможны ошибки." : chosen.name;
      };
      select.onchange();
      select.focus();
      apply.onclick = async () => {
        const chosen=select.value;
        if (seq!==ticket || dialog.hidden) return;
        if (chosen && (result.preview || result.offline) && !result.direct) {
          // Preserve a user's explicit pin. If it was withdrawn, refresh
          // the choices instead of installing an unrelated "latest" file.
          apply.disabled=true;
          try {
            const fresh=await load(true);
            if (seq!==ticket || dialog.hidden || !button.isConnected) return;
            if (!fresh.partial && !fresh.offline && !fresh.versions.some(v=>v.id===chosen)) {
              picker.collapse();
              return choose(hit,button,load);
            }
          } catch (error) {
            if (seq===ticket && !dialog.hidden) hint.textContent=error?.message || error;
            return;
          } finally {
            if (seq===ticket && !dialog.hidden) apply.disabled=false;
          }
        }
        if (seq===ticket && !dialog.hidden && select.value===chosen)
          picker.review(() => prepare("plan", {project: hit.id, version: chosen}));
      };
    } catch (error) {
      if (seq === ticket && !dialog.hidden) hint.textContent = error?.message || error;
    }
  }

  function run(action, fields, stage, id = current) {
    return foreground("mods", id, stage, () => fields?.upload ? LocalTransfer.consume(fields.upload) : request(id, action, fields), token => request(id, "discard", {token}));
  }
  function discard(plan) {
    if (!plan?.token) return;
    request(plan.id, "discard", {token: plan.token}).catch(report);
  }
  function prepare(action, fields = {}) {
    const id = fields.upload?.id ?? current, previous = rollback, selected = items;
    if (!id || pending) return;
    return queueAddon(id, ["mods",action,fields], () =>
      prepareFor(id, action, fields, previous, selected),fields.upload);
  }
  async function prepareFor(id, action, fields, previous, selected) {
    // Bulk updates and their explicit rollback retain the revision review.
    const reverting = action === "undo" && previous;
    const updating = action === "planUpdates";
    if (action === "undo" && !reverting) return;
    const stage = updating ? "Готовим обновление модов" : action === "edit" ? "Проверяем связи модов"
      : fields.upload ? "Проверяем файлы сборки" : action === "local" ? "Выбираем файл мода" : "Подбираем зависимости";
    const result = reverting ? updates.undo(previous, selected) : await run(action, fields, stage, id);
    if (!result) return;
    if (!reverting && !updating) {
      const list = await applyAddon(id, result,
        token => run("confirm", {token}, "Применяем изменения", id),
        token => request(id,"discard",{token}));
      if (!list) return;
      if (id === current) {
        invalidateUpdates();
        installed(list);
        if (area === "updates") updates.open(id);
        else updates.reset();
      } else window.Classic?.inventoryCount(id,"mods",list.items.length);
      notify("Моды сборки обновлены" + (id === current ? "" : " · " + (model.profiles.find(p=>p.id===id)?.name || id)));
      return;
    }
    await waitForDialogs();
    const profile = model.profiles.find(p => p.id === id);
    if (!profile || id !== current || id !== active()?.id || page !== "mods") {
      if (!reverting) discard({id,token:result.token});
      return;
    }
    const blocked = result.blocked || (updating && (!result.token || !result.changes.length));
    const dialog = $("#modPlan");
    destination(dialog, profile);
    $("#modPlanTitle").textContent = reverting ? "Откатить обновление?" :
      result.blocked ? "Обнаружен конфликт" : blocked ? "Нет изменений" : "План обновления";
    const changes = updating ? updates.changes(result) : result.changes;
    $("#modChanges").replaceChildren(...changes.map(change => {
      const row = el("div", "", "mod-change");
      const summary = el("div");
      summary.append(el("strong", [change.name, change.version].filter(Boolean).join(" · ")));
      const pair = change.pair;
      if (pair) summary.append(updates.versions(pair.before, pair.after));
      const file = pair && pair.from !== pair.to ? pair.from + " → " + pair.to : change.file;
      if (file) summary.append(el("small", file));
      if (change.reason) summary.append(el("p", change.reason));
      row.append(el("span", change.action), summary);
      return row;
    }));
    const summary = !result.blocked && !result.changes.length;
    $("#modWarnings h3").textContent = summary ? "Результат проверки" : "Обрати внимание";
    $("#modWarnings").classList.toggle("summary", summary);
    for (const [section, list] of [["#modWarnings", result.warnings], ["#modOptional", result.optional]]) {
      $(section).hidden = !list.length;
      $(section + " ul").replaceChildren(...list.map(s => el("li", s)));
    }
    $("#modAdvice").textContent = reverting ? "Вернём прежние моды и зависимости. Миры и настройки останутся без изменений."
      : blocked ? "Файлы сборки останутся без изменений."
      : "Перед обновлением лаунчер сохранит копии миров. Моды и зависимости можно откатить вместе.";
    $("#modConfirm").hidden = blocked;
    $("#modConfirm").textContent = reverting ? "Откатить обновление" : "Обновить";
    $("#modDismiss").textContent = blocked ? "Закрыть" : "Отмена";
    pending = {id, token: result.token, rollback: reverting?.token, updating, blocked};
    dialog.showModal();
    $("#modReview").scrollTop = 0;
  }
  async function confirm() {
    const plan = pending;
    if (!plan || plan.blocked || busy()) return;
    pending = null;
    $("#modPlan").close();
    const result = plan.rollback ? await run("rollback", {token: plan.rollback}, "Откатываем обновление модов", plan.id)
      : await run("confirm", {token: plan.token}, "Применяем изменения", plan.id);
    invalidateUpdates();
    if (current !== plan.id) {
      if (result) notify("Моды изменены · " + (model.profiles.find(p => p.id === plan.id)?.name || plan.id));
      return;
    }
    if (!result) {
      if (plan.updating || plan.rollback) {
        updates.reset();
        await list();
      }
      return;
    }
    installed(result);
    if (plan.updating || plan.rollback) updates.completed(plan.rollback);
    else updates.reset();
    notify(plan.rollback ? "Обновление отменено" : "Моды сборки обновлены");
  }
  // Only native backup IDs reach restore. A rollback of the mod transaction
  // never rolls a world back, and undo is tied to the exact restore token.
  let backupEpoch = 0;
  const restored = new Map();
  async function openBackups() {
    const id = current, dialog = $("#modBackups");
    if (!id || id !== active()?.id || dialog.open) return;
    const epoch = ++backupEpoch;
    const rows = $("#backupRows"), state = $("#backupState");
    const close = $("#backupClose"), folder = $("#backupFolder");
    const accept = $("#backupApply"), back = $("#backupBack");
    let operation, writing = false;
    const live = () => epoch === backupEpoch && dialog.open;
    const call = op => invoke("worlds", {id, op});
    const status = text => {
      state.textContent = text || "";
      state.hidden = !text;
    };
    const fail = error => {
      if (live()) status(error?.message || String(error || "Не удалось открыть копии миров"));
    };
    const review = op => {
      operation = op;
      const undo = op?.action === "rollback";
      rows.hidden = folder.hidden = $("#backupHint").hidden = !!op;
      back.hidden = accept.hidden = $("#backupReview").hidden = !op;
      $("#backupTitle").textContent = !op ? "Копии миров" :
        undo ? "Вернуть предыдущий мир?" : "Восстановить мир?";
      $("#backupWorld").textContent = op?.name || "";
      $("#backupAdvice").textContent = undo ? "Текущая и предыдущая версии мира поменяются местами." :
        "Текущий мир будет заменён выбранной копией. Моды останутся без изменений.";
      accept.textContent = undo ? "Вернуть" : "Восстановить";
      status("");
      if (op) back.focus();
    };
    async function load(changed) {
      review(null);
      rows.replaceChildren();
      status("Читаем копии миров…");
      const list = await call({action:"list"});
      if (!live()) return;
      const snapshots = list.backups.filter(s => s.kind === "mods").sort((a,b)=>b.created-a.created);
      const dates = new Intl.DateTimeFormat(document.documentElement.lang || "ru",
        {dateStyle:"medium",timeStyle:"short"});
      const seen = new Set();
      for (const copy of snapshots) {
        const {world} = copy;
        const time = dates.format(copy.created);
        const row = el("div", "", "backup-item"), info = el("div"), tools = el("div");
        const name = el("strong", world);
        name.dataset.userText = "";
        name.dir = "auto";
        info.append(name, el("small", time+" · "+bytes(copy.bytes)));
        const key = JSON.stringify([id,world]);
        const prior = list.previous?.find(p=>p.world===world);
        if (!seen.has(world) && changed?.world === world) {
          if (changed.action==="restore" && prior && prior.token !== changed.before) restored.set(key,prior.token);
          else restored.delete(key);
        }
        if (!seen.has(world) && prior?.token && restored.get(key) === prior.token) {
          tools.append(btn("Отменить восстановление","btn",()=>
            review({action:"rollback",world,token:prior.token,name:world})));
        }
        seen.add(world);
        tools.append(btn("Восстановить","btn",()=>review({action:"restore",backup:copy.id,
          name:world+" · "+time,world,before:prior?.token})));
        row.append(info,tools);
        rows.append(row);
      }
      status(changed ? "Мир восстановлен" : snapshots.length ? "" : "Копий пока нет.");
    }
    dialog.oncancel = event => { if (writing) event.preventDefault(); };
    close.onclick = () => { if (!writing) dialog.close(); };
    back.onclick = () => review(null);
    folder.onclick = () => call({action:"folder",world:null,backups:true}).catch(fail);
    accept.onclick = async () => {
      if (writing || !live() || !operation || current !== id || active()?.id !== id) return;
      if (busy()) return status("Дождись завершения текущей операции.");
      const op = operation;
      writing = close.disabled = accept.disabled = back.disabled = true;
      status("");
      try {
        await call(op.action === "restore" ? {action:"restore",backup:op.backup} :
          {action:"rollback",world:op.world,token:op.token});
        if (live()) await load(op);
      } catch (error) { fail(error); }
      finally { writing = close.disabled = accept.disabled = back.disabled = false; }
    };
    dialog.showModal();
    try { await load(); } catch(error) { fail(error); }
  }

  // Read the live inventory before requesting the pinned skin mod.
  function openSkinLoader(id) {
    const p = active();
    if (busy() || !p || p.id !== id || p.loader !== "fabric" ||
        !["1.20.1", "1.21.1"].includes(p.version)) return;
    intent = {skinLoader: id};
    show("mods");
  }
  function openFromDiagnostics(query, repair = false) {
    if (busy() || !active() || active().loader === "vanilla") return;
    intent = {query, repair};
    show("mods");
  }
  function connect() {
    picker = createAddonCatalog("mod", search, () => tab(false), () => catalog && page === "mods" && current === active()?.id);
    updates.connect();
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && page === "mods") scheduleUpdates();
    });
    modSync.connect();
    $("#modManage").onclick = () => tab(false);
    $("#modBrowse").onclick = () => tab(true);
    $("#modRetry").onclick = list;
    $("#modImport").onclick = () => prepare("local");
    $("#modUndo").onclick = () => prepare("undo");
    $("#modFilter").oninput = () => { $("#modRows").scrollTop = 0; renderLocal(); };
    $("#modEnable").onclick = () => edit("enable");
    $("#modDisable").onclick = () => edit("disable");
    $("#modRemove").onclick = () => edit("remove");
    $("#modQuery").placeholder = "Найти мод";
    $("#modQuery").oninput = () => search(0);
    $("#modQuery").onkeydown = event => { if (event.key === "Enter") search(0); };
    $("#modOrder").onchange = $("#modCategory").onchange = () => search(0);
    $("#modTryAgain").onclick = () => search(offset);
    $("#modPrev").onclick = $("#modNext").onclick = event => {
      // Move focus before invalidating the list to avoid laying out an empty page.
      $("#modQuery").focus({preventScroll: true});
      search(offset + (event.currentTarget.id === "modPrev" ? -20 : 20));
    };
    for (const button of document.querySelectorAll("#modPlan [data-mod-dismiss]")) {
      button.onclick = () => button.closest("dialog").close();
    }
    $("#modPlan").onclose = () => {
      if ($("#modPlan").open) return;
      const plan = pending;
      pending = null;
      discard(plan);
    };
    $("#modConfirm").onclick = confirm;
  }
  function closeCatalog() {
    if (page !== "mods" || (!catalog && area !== "updates")) return false;
    tab(false);
    return true;
  }
  return {drop:upload=>prepare("local",{upload}),connect, sync, openFromDiagnostics, openSkinLoader, closeCatalog, filesChanged,
    // The sync tool remains accessible to diagnostics and migration tests.
    manage: () => tab(false), updates: () => tab(false,true), syncTools: () => tab(false,false,true)};
})();
