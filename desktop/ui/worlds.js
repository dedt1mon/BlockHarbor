"use strict";

const Worlds = (() => {
  const request = (id, action, fields = {}) => invoke("worlds", {id, op:{action,...fields}});
  const scope = () => ["datapacks", current, active().version];
  const defaults = () => ({query:"", sort:"relevance", category:"", offset:0});
  const here = id => id && current === id && page === "worlds" && active()?.id === id;
  function destination() {
    const field=$("#dataWorld"), selected=worlds[field.selectedIndex];
    return selected && selected.folder===field.value ? selected : undefined;
  }
  function writable() {
    const world=destination();
    return !!items && !!world && (!world.locked || !!gameFor(current));
  }
  function dropProblem({id,world}) {
    if (!here(id) || (!worlds.length && !$("#dataWorld").options.length))
      return "Дождись загрузки списка миров.";
    if (!worlds.length) return "Добавь карту или создай мир в Minecraft. Затем выбери мир и перетащи сюда ZIP-архив датапака.";
    const target=destination();
    if (!target || target.folder!==world) return "Выбери мир для установки датапака.";
    if (target.locked && !gameFor(id))
      return "Сейчас нельзя изменить этот мир. Закрой его в Minecraft и повтори попытку.";
    return "";
  }
  const picked = new Set();
  const editable = item => !!item.sha512 && !item.folder;
  // Only the empty option is localizable. languages.js protects nonempty save names.
  const noWorld = () => new Option("В этой сборке пока нет миров.", "");
  let current, picker, timer, catalog = false;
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
      info.append(description);
    }
    if (item.warning) info.append(el("small", item.warning, "mod-issue"));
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
  function renderItems() {
    if (!items) return;
    picked.clear();
    $("#dataRows").replaceChildren(...items.map(installed));
    selection();
    if (items.length) status("");
    else if (!worlds.length) status("Добавь карту или создай мир в Minecraft. Затем выбери мир и перетащи сюда ZIP-архив датапака.");
    else if (!destination()) status("Выбери мир для установки датапака.");
    else if (!writable()) status("Сейчас нельзя изменить этот мир. Закрой его в Minecraft и повтори попытку.");
    else status("В этом мире пока нет датапаков. Перетащи сюда ZIP-архив датапака.");
    $("#dataAdd").disabled = !writable();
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
    $("#dataAdd").disabled = true;
    $("#dataWorldInfo").textContent = target ?
      [target.warning,
        target.locked ? (!!gameFor(current) ? "Изменения применятся после выхода из игры." :
          "Мир открыт в другом процессе.") : ""].filter(Boolean).join(" · ") :
      "";
    $("#dataWorldInfo").hidden = !$("#dataWorldInfo").textContent;
    for (const row of $("#dataHits").children) mark(row);
    try {
      const rows = target ? await readInventory(request(id, "datapacks", {world:target.folder}), () => {
        if (!keepRows && seq === generation && here(id)) status("Читаем список датапаков…");
      }) : [];
      if (seq !== generation || !here(id)) return;
      items = rows;
      renderItems();
    } catch (e) {
      if (seq !== generation || !here(id)) return;
      $("#dataBatch").hidden = true;
      $("#dataRows").replaceChildren();
      status(e?.message || String(e));
      report(e);
    } finally {
      if (seq === generation) $("#dataBatch").inert = $("#dataRows").inert = false;
    }
  }
  function preload() {
    const id = current, args = defaults();
    if (here(id) && !interfaceLocked() && !catalog) {
      Authors.preload(scope(), args, () => request(id, "search", args));
    }
  }
  function setTargets(next, previous) {
    worlds = next;
    window.Classic?.inventoryCount(current, "maps", worlds.length);
    const field = $("#dataWorld");
    field.replaceChildren(...worlds.map(w => new Option(
      w.name && w.name !== w.folder ? w.name + " · " + w.folder : w.folder, w.folder)));
    // Preserve an explicit choice by folder, never by label or list index.
    // If the selected save disappeared, do not redirect an install to its neighbour.
    const candidates = worlds.filter(w => !w.locked || gameFor(current));
    const target = previous !== undefined ? worlds.find(w => w.folder === previous)
      : worlds.length === 1 ? worlds[0] : candidates.length === 1 ? candidates[0] : null;
    if (!worlds.length) field.replaceChildren(noWorld());
    else if (target) field.value = target.folder;
    else {
      const placeholder = new Option("Выбери мир", "");
      placeholder.disabled = placeholder.hidden = true;
      field.append(placeholder);
      field.value = "";
    }
    field.disabled = !worlds.length;
  }
  // A background install can finish while the player is searching for a
  // datapack. Keep the selected save, query and filters when it still exists.
  async function reloadTargets(id) {
    if (!here(id)) return;
    try {
      const data = await request(id, "installedWorlds");
      if (!here(id)) return;
      const previous = destination();
      setTargets(data.worlds, previous?.folder ?? (worlds.length ? "" : undefined));
      window.Classic?.refreshDatapacks(id);
      // The picker is hidden in the catalog. If a background change removes
      // its destination, expose the new selection before another install.
      if (catalog && previous?.folder !== destination()?.folder) closeCatalog();
      if (!previous || previous.folder !== destination()?.folder || previous.locked !== destination()?.locked)
        await loadItems();
    } catch (error) { if (here(id)) report(error); }
  }
  async function load(id) {
    current = id;
    const seq = ++generation;
    worlds = [];
    items = null;
    $("#dataBatch").hidden = true;
    $("#dataRows").replaceChildren();
    $("#dataWorld").replaceChildren();
    // Browsing targets a Minecraft release, not a save. Only installation
    // needs to wait for the local world scan and a writable destination.
    $("#dataTarget").hidden = $("#dataWorld").hidden = $("#dataTarget label").hidden = false;
    $("#dataWorldInfo").hidden = true;
    $("#dataWorld").disabled = true;
    $("#dataQuery").value = $("#dataCategory").value = "";
    $("#dataOrder").value = "relevance";
    $("#dataAdd").disabled = true;
    $("#dataBrowse").disabled = false;
    status("");
    preload();
    try {
      const data = await readInventory(request(id, "installedWorlds"), () => {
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
      if (current) { ++generation; leave(); }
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
    const id = upload?.id ?? current, world = upload?.world ?? destination()?.folder;
    // A second drop may arrive while the destination is already selected
    // but the inventory is refreshing. Only edits need that inventory.
    if (!world || (!upload && (!here(id) || !writable()))) return;
    picker.collapse();
    return queueAddon(id, ["datapack", world, choice, upload?.serial], async () => {
      const discard = token => request(id, "discard", {token});
      const plan = await foreground("worlds", id, choice ? "Скачиваем датапак…" : "Проверяем датапак…",
        () => upload ? LocalTransfer.consume(upload) : choice ? request(id, "remote", {world,...choice}) : request(id, "local", {world}), discard);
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
    const local = Authors.installedProject(items, row.dataset.project);
    const inactive=local?.enabled===false;
    button.disabled = !writable() || (!!local && (!inactive || !editable(local)));
    button.classList.toggle("mod-present", !!local && !inactive);
    button.textContent = inactive ? "Включить" : local ? "Установлен" : "Установить";
    button.onclick=()=>local ? picker.review(()=>edit("enable",[local]))
      : install({project:row.dataset.project,version:""});
    choose.disabled = !!local;
    if (choose.getAttribute("aria-expanded")==="true") {
      picker.install().disabled = button.disabled || $("#dataVersion").disabled;
    }
  }
  function hitRow(hit, index) {
    const row = el("article", "", "mod-hit panel");
    row.dataset.project = hit.id;
    const id = current;
    const load = Authors.bind(row, index, hit, scope(), () => request(id, "versions", {project:hit.id}),null,()=>{
      if (row.contains($("#dataVersions"))) picker.collapse();
      row.remove();
      if (!$("#dataHits").childElementCount)
        $("#dataResult").textContent="Для этой версии игры и выбранных фильтров ничего не найдено.";
    });
    const {root:info} = Authors.caption(row,hit);
    const {group,choose,install:button}=picker.actions(hit.title);
    choose.onclick = () => versions(hit, choose, load);
    const icon=el("span","","mod-badge");
    icon.setAttribute("aria-hidden","true");
    row.append(Authors.cover(hit,icon,false,"world"), info, group);
    mark(row,button,choose);
    return row;
  }
  async function versions(hit, button, load) {
    if (!picker.expand(button)) return;
    const field = $("#dataVersion"), save = picker.install(), note = $("#dataChannelHint");
    const valid = () => button.isConnected && button.getAttribute("aria-expanded") === "true";
    field.replaceChildren();
    save.disabled = field.disabled = true;
    note.textContent = "Загружаем версии…";
    try {
      const result = await load();
      if (!valid()) return;
      if (!result.versions.length) {
        note.textContent = "Для этой версии Minecraft нет подходящего ZIP.";
        return;
      }
      const options = result.versions.map(v => new Option((v.name || v.number) + (v.kind === "release" ? "" : " · " + v.kind), v.id));
      Authors.options(field, options, result.versions.every(v => v.kind === "alpha"), "Автоматически");
      note.textContent = result.offline ? "Сохранённые результаты" : "";
      save.disabled = !writable();
      field.disabled = false;
      save.onclick = () => { if (valid()) install({project:hit.id,version:field.value}); };
    } catch (e) { if (valid()) note.textContent = e?.message || String(e); }
  }
  function search(next = 0, delay = 0) {
    Authors.leave("datapacks");
    picker.collapse();
    clearTimeout(timer);
    const id = current, seq = ++ticket;
    offset = next;
    const args = {query:$("#dataQuery").value.trim(),sort:$("#dataOrder").value,
      category:$("#dataCategory").value,offset};
    $("#dataTryAgain").hidden = true;
    const transition = Authors.beginPage("data",current);
    if (!transition.keep) $("#dataResult").textContent = "Ищем датапаки…";
    const run = async () => {
      try {
        const paint = result => {
          if (seq !== ticket || !here(id)) return;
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
        const result = await Authors.page(scope(),args,() => request(id, "search", args),paint);
        paint(result);
      } catch (e) {
        if (seq !== ticket || !here(id)) return;
        transition.fail();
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
    $("#dataWorld").onchange = () => {
      $("#dataRows").scrollTop = 0;
      picker.collapse();
      loadItems();
    };
    $("#dataAdd").onclick = () => install();
    $("#dataEnable").onclick = () => edit("enable");
    $("#dataDisable").onclick = () => edit("disable");
    $("#dataRemove").onclick = () => edit("remove");
    $("#dataBrowse").onclick = () => {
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
    $("#dataTryAgain").onclick = () => search(offset);
  }
  return {drop:upload=>install(null,upload), dropProblem, connect, sync, closeCatalog, reloadTargets};
})();
