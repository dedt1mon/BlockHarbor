"use strict";

const Worlds = (() => {
  const request = (id, action, fields = {}) => invoke("worlds", {id, op:{action,...fields}});
  const scope = () => ["datapacks", current, active().version];
  const defaults = () => ({query:"", sort:"relevance", category:"", offset:0});
  const here = id => id && current === id && page === "worlds" && active()?.id === id;
  function destination() {
    // A browser may select the first option on its own. Only onchange can
    // establish a destination, never the option index, title or list length.
    return here(current) && chosen && chosen.folder === $("#dataWorld").value ? chosen : undefined;
  }
  function writable() {
    const world=destination();
    return !!items && !!world && !world.locked && !!world.saveId && !interfaceLocked();
  }
  function dropProblem({id,world}) {
    if (!here(id) || (!worlds.length && !$("#dataWorld").options.length))
      return "Дождись загрузки списка миров.";
    if (!worlds.length) return "Добавь карту или создай мир в Minecraft. Затем выбери мир и перетащи сюда ZIP-архив датапака.";
    const target=destination();
    if (!target || target.folder!==world) return "Выбери мир для установки датапака.";
    if (!writable())
      return "Сейчас нельзя изменить этот мир. Закрой его в Minecraft и повтори попытку.";
    return "";
  }
  const picked = new Set();
  const editable = item => !!item.sha512 && !item.folder;
  // Only the empty option is localizable. languages.js protects nonempty save names.
  const noWorld = () => new Option("В этой сборке пока нет миров.", "");
  let current, picker, timer, chosen, watching, refresh = 0, catalog = false;
  const sameSave = (a,b) => !!a && !!b && a.folder === b.folder && a.saveId === b.saveId;
  let worlds = [], items, generation = 0, ticket = 0, offset = 0;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function badge() {
    const node = el("span", "", "mod-badge");
    node.setAttribute("aria-hidden", "true");
    node.replaceChildren(Authors.glyph("world"));
    return node;
  }
  function status(text) {
    $("#worldStatus p").textContent = text;
    $("#worldStatus").hidden = !text;
    if (catalog) destinationHint();
  }
  function selection() {
    const canEdit = writable();
    addonSelection("data", items, picked, {editable: item => canEdit && editable(item)});
  }
  function installed(item) {
    const row = el("div", "", "mod-row");
    const info = el("div", "", "mod-info");
    const file = el("strong", item.file);
    file.dataset.userText = "";
    info.append(file);
    if (item.description) {
      // Legacy pack.mcmeta text may contain in-game colour codes.
      const description = el("p", item.description.replace(/§[0-9a-fk-orx]/gi, "").trim());
      description.dataset.userText = "";
      CatalogCopy.installed(description,description.textContent);
      info.append(description);
    }
    const enabled = item.enabled !== false;
    row.classList.toggle("disabled", !enabled);
    const toggle = el("button", "", "mod-toggle");
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-label", "Доступен в игре " + item.file);
    toggle.setAttribute("aria-checked", String(enabled));
    toggle.onclick = () => edit(enabled ? "disable" : "enable", [item]);
    const remove = el("button", "", "tool trash");
    remove.replaceChildren(Authors.glyph("trash"));
    remove.setAttribute("aria-label", "Удалить " + item.file);
    toggle.disabled = remove.disabled = !writable() || !editable(item);
    remove.onclick = () => edit("remove", [item]);
    const icon = badge();
    InstalledIcons.mount(item,icon,current,"data",destination()?.folder);
    row.append(icon, info, toggle, remove);
    return row;
  }
  // This message is independent of the catalogue query and survives filters.
  // Reuse the translated inventory messages, including the locked-save case.
  function destinationHint() {
    $("#dataBrowse").disabled = $("#dataAdd").disabled = !writable();
    const hint = $("#dataRequirement");
    const target = destination();
    const message = writable() ? "" :
      !$("#dataWorld").options.length ? "Загружаем миры…" :
      !worlds.length ? (!items && $("#worldStatus p").textContent || "В этой сборке пока нет миров.") :
      !target ? "Выбери мир для установки датапака." :
      target.locked ? "Сейчас нельзя изменить этот мир. Закрой его в Minecraft и повтори попытку." :
      $("#worldStatus p").textContent || "Читаем список датапаков…";
    hint.textContent = message;
    hint.hidden = !message;
    $("#dataCount").textContent = target && items ? Authors.count.format(items.length) : "";
  }
  function renderItems() {
    if (!items) return;
    picked.clear();
    AddonInventory.display($("#dataRows"),items,installed);
    selection();
    if (items.length) status("");
    else if (!worlds.length) status("Добавь карту или создай мир в Minecraft. Затем выбери мир и перетащи сюда ZIP-архив датапака.");
    else if (!destination()) status("Выбери мир для установки датапака.");
    else if (!writable()) status("Сейчас нельзя изменить этот мир. Закрой его в Minecraft и повтори попытку.");
    else status("В этом мире пока нет датапаков. Перетащи сюда ZIP-архив датапака.");
    destinationHint();
    for (const row of $("#dataHits").children) mark(row);
  }
  async function loadItems(sameWorld = false) {
    const id = current, seq = ++generation, target = destination();
    // A committed edit only needs a fresh snapshot. Keep the previous rows
    // in place but non-interactive until their new checksums arrive.
    const keepRows = sameWorld && !!items;
    items = null;
    $("#dataBatch").inert = $("#dataRows").inert = keepRows;
    if (!keepRows) {
      $("#dataBatch").hidden = true;
      $("#dataRows").replaceChildren();
      status("");
    }
    clearTimeout(watching);
    $("#dataWorldInfo").textContent = target?.locked ? "Мир открыт в другом процессе." : "";
    $("#dataWorldInfo").hidden = !$("#dataWorldInfo").textContent;
    destinationHint();
    for (const row of $("#dataHits").children) mark(row);
    try {
      if (target) {
        const available = await inspectTarget(id, target);
        if (!here(id) || seq !== generation || !sameSelection(target)) return;
        if (!sameSave(available, target)) return invalidateTarget(id, target);
        chosen.locked = !!available.locked;
        $("#dataWorldInfo").textContent = chosen.locked ? "Мир открыт в другом процессе." : "";
        $("#dataWorldInfo").hidden = !chosen.locked;
      }
      const rows = target ? await readInventory(sameWorld ? request(id, "datapacks", {world:target.folder}) :
          AddonInventory.read(id,"data",false,chosen), () => {
        if (!keepRows && seq === generation && here(id)) status("Читаем список датапаков…");
      }) : [];
      if (seq !== generation || !here(id) || !sameSelection(target)) return;
      items = rows;
      renderItems();
    } catch (e) {
      if (seq !== generation || !here(id)) return;
      $("#dataBatch").hidden = true;
      $("#dataRows").replaceChildren();
      status(e?.message || String(e));
      report(e);
    } finally {
      if (seq === generation) {
        $("#dataBatch").inert = $("#dataRows").inert = false;
        if (destination()) watching = setTimeout(checkSelected, 4000);
      }
    }
  }
  function preload() {
    const id = current, args = defaults();
    if (here(id) && !interfaceLocked() && !catalog) {
      Authors.preload(scope(), args, () => request(id, "search", args));
    }
  }
  function sameSelection(target) {
    return target ? sameSave(target, destination()) : !destination();
  }
  function setTargets(next, previous) {
    worlds = next.map(world=>({...world}));
    window.Classic?.inventoryCount(current, "maps", worlds.length);
    const field = $("#dataWorld");
    field.replaceChildren(...worlds.map(w => new Option(
      w.name && w.name !== w.folder ? w.name + " · " + w.folder : w.folder, w.folder)));
    chosen = worlds.find(w => sameSave(previous, w));
    if (!worlds.length) field.replaceChildren(noWorld());
    else {
      field.prepend(new Option("Выбери мир", ""));
      field.value = chosen?.folder || "";
    }
    field.disabled = !worlds.length;
  }
  // Do not let late inventory reads resurrect a disappeared save or a
  // previous profile. An unchanged explicit choice survives list reordering.
  AddonInventory.listen((id,changes)=>{
    if (!here(id)) return;
    if (changes.has("worlds")) reloadTargets(id,true);
    else if (changes.has("data") && destination()) loadItems(true);
  });
  async function reloadTargets(id,refreshItems=false) {
    if (!here(id)) return;
    const seq = ++refresh;
    try {
      const data = await request(id, "installedWorlds");
      if (!here(id) || seq !== refresh) return;
      const previous = destination();
      setTargets(data.worlds, previous);
      window.Classic?.refreshDatapacks(id);
      if (catalog && (!chosen || chosen.locked)) closeCatalog();
      if (!chosen || !items || previous.locked !== chosen.locked) await loadItems();
      else if (refreshItems) await loadItems(true);
    } catch (error) {
      if (!here(id) || seq !== refresh) return;
      if (catalog) closeCatalog();
      setTargets([]);
      await loadItems();
      report(error);
    }
  }
  async function inspectTarget(id, target) {
    if (!target.saveId) return undefined;
    return request(id, "datapackTarget", {world:target.folder});
  }
  async function invalidateTarget(id, target) {
    if (!here(id) || !sameSelection(target)) return;
    chosen = undefined;
    $("#dataWorld").value = "";
    if (catalog) closeCatalog();
    await loadItems();
    await reloadTargets(id);
  }
  async function checkSelected() {
    clearTimeout(watching);
    const target = destination(), id = current, seq = generation;
    if (!target) return;
    if (!document.hidden && !interfaceLocked()) {
      let valid = false;
      try {
        const w = await inspectTarget(id, target);
        valid = sameSave(w,target) && !!target.locked === !!w.locked;
      } catch { /* A failed check triggers a fresh inventory or a blocked selection. */ }
      if (!here(id) || seq !== generation || !sameSelection(target)) return;
      if (!valid) return invalidateTarget(id, target);
    }
    clearTimeout(watching);
    watching = setTimeout(checkSelected, 4000);
  }
  async function load(id) {
    current = id;
    clearTimeout(watching);
    const seq = ++generation;
    worlds = [];
    items = null;
    $("#dataBatch").hidden = true;
    $("#dataRows").replaceChildren();
    $("#dataWorld").replaceChildren();
    // Keep prefetch independent of selection. Neither install entry point
    // may run until an explicit save's inventory has been validated.
    chosen = undefined;
    ++refresh;
    $("#dataCount").textContent = "";
    $("#dataTarget").hidden = $("#dataWorld").hidden = $("#dataTarget label").hidden = false;
    $("#dataWorldInfo").hidden = true;
    $("#dataWorld").disabled = true;
    $("#dataQuery").value = $("#dataCategory").value = "";
    $("#dataOrder").value = "relevance";
    $("#dataAdd").disabled = true;
    $("#dataBrowse").disabled = true;
    status("");
    preload();
    try {
      const data = await readInventory(AddonInventory.read(id,"worlds"), () => {
        if (seq === generation && here(id)) status("Загружаем миры…");
      });
      if (seq !== generation || !here(id)) return;
      setTargets(data.worlds);
      await loadItems();
    } catch (e) {
      if (seq !== generation || !here(id)) return;
      $("#dataWorld").replaceChildren(noWorld());
      status(e?.message || String(e));
      report(e);
    }
  }
  function sync() {
    const id = page === "worlds" ? active()?.id : null;
    if (!id || interfaceLocked()) {
      if (current) { ++generation; ++refresh; clearTimeout(watching); chosen = undefined; leave(); }
      current = null;
      if (page === "worlds") {
        worlds = [];
        items = null;
        $("#dataRows").replaceChildren();
        $("#dataTarget").hidden = $("#dataTools").hidden = $("#dataTarget label").hidden = false;
        $("#dataWorld").replaceChildren(noWorld());
        $("#dataBatch").hidden = $("#dataWorldInfo").hidden = true;
        $("#dataWorld").disabled = $("#dataBrowse").disabled = $("#dataAdd").disabled = true;
        status(!id ? "Создай сборку, затем добавь карту или создай мир в Minecraft." : job?.playing ?
          "Выйди из игры, чтобы установить датапак." : "Дождись завершения текущей операции.");
      }
    } else if (current !== id) {
      leave();
      $("#dataTools").hidden = false;
      load(id);
    }
  }
  function install(choice,upload) {
    const target = destination(), id = current, world = target?.folder;
    if (!world || !writable() || (upload && (upload.id !== id || upload.world !== world))) return;
    picker.collapse();
    return queueAddon(id, ["datapack", world, choice, upload?.serial], async () => {
      // Bind to the original profile and directory even when a queued task
      // starts after navigation. No fallback to a neighbouring or global save.
      const verified = await inspectTarget(id, target).catch(() => undefined);
      if (!sameSave(target, verified) || verified.locked) {
        await invalidateTarget(id, target);
        throw Error("Выбери мир для установки датапака.");
      }
      const discard = token => request(id, "discard", {token});
      const plan = await foreground("worlds", id, choice ? "Скачиваем датапак…" : "Проверяем датапак…",
        () => upload ? LocalTransfer.consume(upload) : choice ? request(id, "remote", {world,saveId:target.saveId,...choice}) : request(id, "local", {world}), discard);
      if (plan?.token && plan.saveId !== target.saveId) {
        await discard(plan.token);
        await invalidateTarget(id, target);
        throw Error("Выбери мир для установки датапака.");
      }
      const result = await applyAddon(id, plan, token => foreground("worlds", id, "Устанавливаем датапак…",
        () => request(id, "confirm", {token, backup:false})), discard);
      if (result) {
        notify("Датапак установлен · " + world);
        window.Classic?.refreshDatapacks(id);
        if (here(id) && destination()?.folder === world) await loadItems(true);
      }
    },upload);
  }
  function edit(mode, group) {
    const id = current, world = destination()?.folder;
    if (!here(id) || !writable()) return;
    const files = (group || items.filter(item => picked.has(item.file)))
      .filter(item => editable(item) && (mode === "remove" || (item.enabled !== false) === (mode === "disable")))
      .map(({file, sha512}) => ({file, sha512}));
    if (!files.length) return;
    return queueAddon(id, ["editPacks", world, mode, files], async () => {
      const ok = await foreground("worlds", id, "Применяем изменения",
        () => request(id, "editPacks", {world, mode, files}));
      if (ok) {
        notify("Изменения сохранены");
        if (mode==="remove") window.Classic?.refreshDatapacks(id);
        if (here(id) && destination()?.folder === world) await loadItems(true);
      }
    });
  }

  function mark(row, button=picker.base(row), choose=row.querySelector("[data-versions]")) {
    if (!writable()) button.setAttribute("aria-describedby","dataRequirement");
    else button.removeAttribute("aria-describedby");
    InlineVersions.status(row,button,items,!writable());
    button.onclick=()=>{
      const target = destination(), id = current;
      if (!writable()) return;
      return InlineVersions.install(row,button,v=>{
        if (row.isConnected && catalog && here(id) && sameSelection(target))
          return install({project:row.dataset.project,version:v.id});
      },mark);
    };
    choose.disabled = false;
  }
  function hitRow(hit, index) {
    const row = el("article", "", "mod-hit panel");
    row.dataset.project = hit.id;
    const id = current;
    const {root:info} = Authors.caption(row,hit);
    const load = Authors.bind(row, index, hit, scope(), () => request(id, "versions", {project:hit.id}),null,()=>{
      InlineVersions.close(false,row);
      row.remove();
      if (!$("#dataHits").childElementCount)
        $("#dataResult").textContent="Для этой версии игры и выбранных фильтров ничего не найдено.";
    });
    const {group,choose,install:button}=picker.actions(hit.title);
    const icon=el("span","","mod-badge");
    icon.setAttribute("aria-hidden","true");
    row.append(Authors.cover(hit,icon,false,"world"), info, group);
    const game=active().version;
    InlineVersions.bind(row,choose,load,{kind:"datapack",game},{
      valid:()=>catalog && here(id) && active().version===game,
      installed:v=>Authors.installedFile(items,v,row.dataset.project),
      onPick:()=>mark(row)
    });
    mark(row,button,choose);
    return row;
  }
  let retryOffset=0;
  function search(next = 0, delay = 0) {
    Authors.leave("datapacks");
    picker.collapse();
    clearTimeout(timer);
    const id = current, seq = ++ticket;
    retryOffset = offset = next;
    const args = {query:$("#dataQuery").value.trim(),sort:$("#dataOrder").value,
      category:$("#dataCategory").value,offset};
    $("#dataTryAgain").hidden = true;
    const game=active().version;
    const transition = Authors.beginPage("data",JSON.stringify([current,game]),args);
    if (!transition.keep) $("#dataResult").textContent = "Ищем датапаки…";
    const run = async () => {
      try {
        const paint = result => {
          if (seq !== ticket || !here(id) || !catalog || active().version!==game) return;
          picker.collapse();
          transition.commit();
          $("#dataHits").replaceChildren(...result.hits.map(hitRow));
          $("#dataResult").textContent = Authors.summary(result, "Для этой версии игры и выбранных фильтров ничего не найдено.");
          const hasNext=result.more ?? offset+20 < result.total;
          $("#dataPages").hidden = !offset && !hasNext;
          $("#dataPrev").disabled = !offset;
          $("#dataNext").disabled = !hasNext;
          $("#dataPage").textContent = String(1 + offset / 20);
        };
        const result = await Authors.page(scope(),args,() => request(id, "search", args));
        paint(result);
      } catch (e) {
        if (seq !== ticket || !here(id)) return;
        offset = transition.fail() ?? next;
        $("#dataResult").textContent = e?.message || String(e);
        $("#dataTryAgain").hidden = false;
      }
    };
    if (delay) timer = setTimeout(run, delay);
    else run();
  }
  function leave() {
    Authors.leave("datapacks");
    catalog = false;
    ++ticket;
    clearTimeout(timer);
    picker.close();
    Authors.clearHits($("#dataHits"));
    $("#dataTarget").hidden = $("#dataTools").hidden = $("#dataInstalled").hidden = false;
  }
  function closeCatalog() {
    if (page !== "worlds" || !catalog) return false;
    leave();
    $("#dataBrowse").focus({preventScroll:true});
    return true;
  }
  function connect() {
    picker = createAddonCatalog("data", search, closeCatalog, () => catalog && here(current));
    window.addEventListener("focus", checkSelected);
    $("#dataWorld").onchange = () => {
      chosen = worlds.find(w => w.folder && w.folder === $("#dataWorld").value);
      if (catalog) closeCatalog();
      $("#dataRows").scrollTop = 0;
      picker.collapse();
      loadItems();
    };
    $("#dataAdd").onclick = () => install();
    $("#dataEnable").onclick = () => edit("enable");
    $("#dataDisable").onclick = () => edit("disable");
    $("#dataRemove").onclick = () => edit("remove");
    $("#dataBrowse").onclick = () => {
      if (!writable()) return;
      destinationHint();
      catalog = true;
      $("#dataTarget").hidden = $("#dataTools").hidden = $("#dataInstalled").hidden = true;
      picker.open();
      search();
    };
    $("#dataManage").onclick = closeCatalog;
    $("#dataQuery").oninput = () => search(0);
    $("#dataCategory").onchange = $("#dataOrder").onchange = () => search();
    $("#dataNext").onclick = () => search(offset + 20);
    $("#dataPrev").onclick = () => search(Math.max(0,offset - 20));
    $("#dataTryAgain").onclick = () => search(retryOffset);
  }
  return {drop:upload=>install(null,upload), dropProblem, connect, sync, closeCatalog, reloadTargets};
})();
