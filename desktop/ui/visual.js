"use strict";

// Resource packs and shaders share a profile, never a request or selection.
// File paths and download URLs stay in Rust.
const Visual = (() => {
  const {count, short} = Authors;
  const channels = {release: "Релиз", beta: "Бета", alpha: "Альфа"};
  const labels = {resource: "Ресурс-паки", shader: "Шейдеры"};
  const modes = {enable: "Включить", disable: "Выключить", remove: "Удалить"};
  const categories = {
    resource: {
      "vanilla-like": "В стиле Vanilla", realistic: "Реалистичные", simplistic: "Простые", themed: "Тематические",
      blocks: "Блоки", items: "Предметы", entities: "Существа", equipment: "Снаряжение", models: "Модели",
      gui: "Интерфейс", fonts: "Шрифты", locale: "Перевод", audio: "Звуки", environment: "Окружение",
      decoration: "Декор", combat: "Бой", modded: "Для модов", utility: "Утилиты", tweaks: "Улучшения",
      "core-shaders": "Встроенные шейдеры", cursed: "Необычные",
      "8x-": "До 8×", "16x": "16×", "32x": "32×", "48x": "48×", "64x": "64×", "128x": "128×",
      "256x": "256×", "512x+": "От 512×"
    },
    shader: {
      iris: "Iris", optifine: "OptiFine", potato: "Для слабых ПК", low: "Низкая нагрузка",
      medium: "Средняя нагрузка", high: "Высокая нагрузка", "vanilla-like": "В стиле Vanilla",
      realistic: "Реалистичные", "semi-realistic": "Полуреализм", cartoon: "Мультяшные", fantasy: "Фэнтези",
      cursed: "Необычные", atmosphere: "Атмосфера", bloom: "Свечение", "colored-lighting": "Цветной свет",
      foliage: "Листва", reflections: "Отражения", shadows: "Тени", "path-tracing": "Трассировка путей",
      pbr: "PBR", screenshot: "Для скриншотов"
    }
  };
  let intended, owner, kind = "resource", catalog = false, offset = 0, timer, ticket = 0, inventory, inventorySeq = 0;
  let visible = [];
  const picked = new Set();
  let picker, shaderButton, preparing;
  const shaderErrors = new Map();
  const here = id => owner === id && active()?.id === id && page === "visual";
  const request = (id, type, action, fields) => invoke("visual", {id, op: {kind: type, action, ...fields}});
  const editable = item => !item.folder && !!item.sha512;
  const bytes = size => size < 1024 ? count.format(size) + " Б" : size < 1048576
    ? short.format(size / 1024) + " КиБ" : short.format(size / 1048576) + " МиБ";
  const format = value => value ? "Формат " + value : "";
  const selectionHint = (type = kind) => type === "resource"
    ? "Выбери ресурс-пак в игре в разделе «Настройки» → «Наборы ресурсов»."
    : inventory?.shaderMod ? "Выбери шейдер в настройках графики в игре."
    : "После установки совместимого мода выбери шейдер в игре.";
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(text, cls, click, icon) {
    const node = el("button", "", cls);
    if (icon) node.replaceChildren(Authors.glyph(icon));
    if (text) node.append(text);
    node.onclick = click;
    return node;
  }
  function badge(thumb, folder = false) {
    const symbol = folder ? "folder" : kind === "resource" ? "texture" : "sun";
    const node = el("span", "", "visual-icon " + symbol);
    node.setAttribute("aria-hidden", "true");
    if (typeof thumb === "string" && thumb.length <= 512 * 1024 &&
        /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(thumb)) {
      const img = el("img");
      img.alt = "";
      img.decoding = "async";
      img.loading = "lazy";
      img.onerror = () => { node.replaceChildren(Authors.glyph(symbol)); };
      img.src = thumb;
      node.append(img);
    } else node.replaceChildren(Authors.glyph(symbol));
    return node;
  }
  function invalidate() {
    clearTimeout(timer);
    return ++ticket;
  }
  // Choose the category before reading files, including on first entry
  // from a home tile. A blocked page remembers the choice until it unlocks.
  function openInstalled(type) {
    if (active()?.loader==="vanilla") type="resource";
    if (page !== "visual" || !owner) {
      intended = type;
      show("visual");
    } else if (kind !== type) {
      catalog = false;
      category(type);
    } else if (catalog) tab(false);
  }
  function sync() {
    if (page !== "visual") intended = undefined;
    const p = active();
    if (p?.loader==="vanilla" && page==="visual") kind = intended = "resource";
    if (page !== "visual" || !p || interfaceLocked()) {
      Authors.leave("visual");
      if (page === "visual") {
        $("#visualIntro").hidden = false;
        $("#visualWorkspace").hidden = $("#visualTools").hidden = true;
        $("#visualIntro [data-create]").hidden = !!p || interfaceLocked();
        $("#visualIntro p").textContent = interfaceLocked() ? (job?.playing ? "Выйди из игры, чтобы изменить графику." :
          "Дождись завершения текущей операции.") : "Для установки ресурс-паков и шейдеров создай сборку.";
      }
      if (owner) {
        owner = inventory = null;
        invalidate();
        picker.close();
        ++inventorySeq;
      }
      return;
    }
    $("#visualIntro").hidden = true;
    $("#visualWorkspace").hidden = false;
    $("#visualTools").hidden = catalog;
    if (owner !== p.id) {
      if (!owner) {
        kind = intended || "resource";
        intended = undefined;
        catalog = false;
      }
      owner = p.id;
      category(kind);
    }
  }
  function category(type) {
    $("#visualRows").scrollTop = 0;
    Authors.leave("visual");
    kind = type;
    $("#visualCatalogTitle").textContent = kind === "resource" ? "Каталог ресурс-паков" : "Каталог шейдеров";
    $("#visualAdd").title = kind === "resource" ? "Добавить ZIP с ресурс-паком" : "Добавить ZIP с шейдером";
    $("#visualQuery").placeholder = kind === "resource" ? "Найти ресурс-пак" : "Найти шейдер";
    $("#visualQuery").setAttribute("aria-label", $("#visualQuery").placeholder);
    $("#visualCategory").replaceChildren(new Option("Все категории",""),
      ...Object.entries(categories[kind]).map(([key,title]) => new Option(title,key)));
    $("#visualFilter").value = $("#visualQuery").value = "";
    $("#visualOrder").value = "relevance";
    $("#visualWarning").textContent = "";
    shaderButton.hidden = true;
    inventory = null;
    visible = [];
    picked.clear();
    // Close the previous catalogue before waiting for this category's files.
    // tab(false) starts the read itself when inventory is empty.
    if (catalog) refresh();
    else tab(false);
  }
  function tab(browse) {
    if (!browse) Authors.leave("visual");
    catalog = browse;
    $("#visualMine").setAttribute("aria-pressed", String(!browse));
    $("#visualBrowse").setAttribute("aria-pressed", String(browse));
    if (!browse) picker.close();
    $("#visualInstalled").hidden = $("#visualTools").hidden = $("#visualInfo").hidden = browse;
    if (browse) {
      picker.open();
      search(0);
      $("#visualQuery").focus({preventScroll: true});
    } else {
      invalidate();
      if (!inventory) refresh();
      else renderLocal();
    }
  }
  const local = request;
  function empty(message, control = "") {
    $("#visualEmpty").hidden = !message;
    $("#visualEmpty p").textContent = message;
    for (const id of ["visualReset", "visualRetry"]) $("#" + id).hidden = control !== id;
  }
  async function refresh(preserveHits = false, snapshot) {
    const seq = ++inventorySeq, id = owner;
    if (!preserveHits) {
      invalidate();
      $("#visualRows").replaceChildren();
      Authors.clearHits($("#visualHits"));
      $("#visualBatch").hidden = $("#visualPages").hidden = true;
      empty("");
      $("#visualResult").textContent = "";
    }
    const when = ticket;
    try {
      const read = snapshot || local(id, kind, "list");
      if (!catalog) {
        const type = kind, args = {query:"",sort:"relevance",category:"",offset:0};
        Authors.preload(["visual",type,id,active().version],args,()=>request(id,type,"search",args));
      }
      const list = await readInventory(read, () => {
        if (preserveHits || seq !== inventorySeq || !here(id)) return;
        if (!catalog) empty("Читаем файлы сборки…");
        else if (when === ticket) $("#visualResult").textContent = "Читаем файлы сборки…";
      });
      if (!list || seq !== inventorySeq || !here(id)) return;
      inventory = list;
      const shader = kind === "shader";
      window.Classic?.inventoryCount(id, shader ? "shaderpacks" : "resourcepacks", list.items.length);
      if (shader) shaderHint(id);
      else $("#visualWarning").textContent = list.warnings.join("\n");
      if (!catalog) tab(false);
      else if (!preserveHits && when === ticket) tab(true);
      else for (const row of $("#visualHits").children) markInstalled(row);
    } catch (error) {
      if (seq !== inventorySeq || !here(id)) return;
      inventory = null;
      shaderButton.hidden = true;
      $("#visualWarning").textContent = "";
      $("#visualMine").setAttribute("aria-pressed", "true");
      $("#visualBrowse").setAttribute("aria-pressed", "false");
      picker.close();
      $("#visualBatch").hidden = true;
      $("#visualInstalled").hidden = $("#visualTools").hidden = false;
      catalog = false;
      $("#visualRows").replaceChildren();
      empty(error?.message || String(error), "visualRetry");
    }
  }
  function renderLocal() {
    if (!inventory) return;
    picked.clear();
    const q = $("#visualFilter").value.trim().toLocaleLowerCase();
    visible = inventory.items.filter(item => !q ||
      [item.file, item.name, item.description].some(s => s?.toLocaleLowerCase().includes(q)));
    $("#visualRows").replaceChildren(...visible.map(localRow));
    selection();
    if (visible.length) empty("");
    else if (inventory.items.length || q) empty("Ничего не найдено.", "visualReset");
    else empty(kind === "resource" ?
      "В сборке пока нет ресурс-паков. Выбери ресурс-пак в каталоге или перетащи сюда его ZIP-архив." :
      "В сборке пока нет шейдеров. Выбери шейдер в каталоге или перетащи сюда его ZIP-архив.");
  }
  function selection() {
    addonSelection("visual", visible, picked, {editable});
  }
  function edit(mode, group) {
    const files = (group || inventory.items.filter(item => picked.has(item.file)))
      .filter(item => editable(item) && (mode === "remove" || item.enabled === (mode === "disable")))
      .map(({file, sha512}) => ({file, sha512}));
    if (files.length) return prepare("edit", {mode, files});
  }
  function localRow(item) {
    const row = el("article", "", "mod-row");
    row.classList.toggle("disabled", !item.enabled);
    const info = el("div", "", "mod-info");
    const header = el("div", "", "mod-label");
    header.append(el("strong", item.name || item.file));
    if (item.selected && item.enabled) header.append(el("span", "Выбран в игре", "visual-selected"));
    info.append(header);
    if (item.name && item.file !== item.name) {
      const file = el("small", item.file, "mod-file");
      file.title = item.file;
      info.append(file);
    }
    if (item.description && item.description !== item.name) {
      const preview = el("p", item.description);
      preview.title = item.description;
      info.append(preview);
    }
    for (const line of item.warnings) info.append(el("p", line, "mod-issue"));
    const version = el("small", [item.folder && "Папка", item.project && (item.github ? "GitHub" : "Modrinth"),
      item.version].filter(Boolean).join(" · ") || "Локальный файл", "addon-version");
    if (item.format) version.append(el("small", format(item.format)));
    row.append(InstalledIcons.mount(item,badge(null,item.folder),owner,kind), info, version, el("small", bytes(item.size), "addon-size"));
    if (editable(item)) {
      const toggle = button(item.enabled ? "Доступен" : "Выключен", "mod-toggle",
        () => edit(item.enabled ? "disable" : "enable", [item]));
      toggle.title = item.enabled ? "Выключить" : "Включить";
      toggle.setAttribute("role", "switch");
      toggle.setAttribute("aria-checked", String(item.enabled));
      toggle.setAttribute("aria-label", "Доступен в игре " + item.file);
      const remove = button("", "tool trash", () => edit("remove", [item]), "trash");
      remove.title = "Удалить";
      remove.setAttribute("aria-label", "Удалить " + item.file);
      row.append(toggle, remove);
    } else info.append(el("small", "Только просмотр"));
    return row;
  }

  function search(next, wait = 0) {
    Authors.leave("visual");
    picker.collapse();
    const seq = invalidate(), id = owner;
    offset = next;
    const args = {query: $("#visualQuery").value.trim(), sort: $("#visualOrder").value,
      category: $("#visualCategory").value, offset};
    $("#visualTryAgain").hidden = true;
    $("#visualClear").hidden = !args.query && !args.category && args.sort === "relevance";
    const transition = Authors.beginPage("visual",JSON.stringify([id,kind]));
    if (!transition.keep) $("#visualResult").textContent = "Ищем проекты для Minecraft " + active().version + "…";
    const run = async () => {
      try {
        const type = kind;
        const paint = pageResult => {
          const {hits, total, more} = pageResult;
          if (seq !== ticket || !here(id)) return;
          $("#visualResult").textContent = Authors.summary(pageResult,
            "Для этой версии игры и выбранных фильтров ничего не найдено.");
          transition.commit();
          $("#visualHits").replaceChildren(...hits.map(hitRow));
          const hasNext=more ?? offset+20 < total;
          $("#visualPages").hidden = !offset && !hasNext;
          $("#visualPrev").disabled = offset === 0;
          $("#visualNext").disabled = !hasNext;
          $("#visualPage").textContent = "Страница " + (offset / 20 + 1);
        };
        paint(await Authors.page(["visual",type,id,active().version],args,
          () => request(id, type, "search", args),paint));
      } catch (e) {
        if (seq !== ticket || !here(id)) return;
        transition.fail();
        $("#visualResult").textContent = e?.message || String(e);
        $("#visualTryAgain").hidden = false;
      }
    };
    if (wait) timer = setTimeout(run, wait);
    else run();
  }
  function hitRow(hit, index) {
    const row = el("article", "", "panel pack-hit");
    row.dataset.project = hit.id;
    const head = el("div", "", "pack-head");
    const {root:title} = Authors.caption(row,hit,"visual");
    const symbol=kind==="resource" ? "texture" : "sun";
    const icon=el("span","","visual-icon "+symbol);
    icon.setAttribute("aria-hidden","true");
    head.append(Authors.cover(hit,icon,false,symbol), title);
    const type = kind, id = owner;
    const load = Authors.bind(row, index, hit, ["visual",type,id,active().version],
      () => request(id, type, "versions", {project:hit.id}),null,()=>{
        if (row.contains($("#visualVersions"))) picker.collapse();
        if (hit.publisher?.versions?.length && here(id) && type===kind)
          row.replaceWith(hitRow({...hit,githubOnly:true},index));
        else {
          row.remove();
          if (!$("#visualHits").childElementCount)
            $("#visualResult").textContent="Для этой версии игры и выбранных фильтров ничего не найдено.";
        }
      });
    const {group,choose,install}=picker.actions(hit.title);
    choose.onclick=()=>versions(hit,choose,load);
    if (hit.githubOnly) row.dataset.authorVersion=hit.publisher.versions.find(v=>v.kind==="release")?.id
      || hit.publisher.versions.find(v=>v.kind==="beta")?.id || "";
    row.append(head, group);
    markInstalled(row,install);
    return row;
  }
  function markInstalled(row,control=picker.base(row)) {
    const installed = Authors.installedProject(inventory?.items, row.dataset.project);
    const inactive=installed && !installed.enabled;
    control.disabled = !!installed && (!inactive || !editable(installed));
    control.classList.toggle("mod-present", !!installed?.enabled);
    control.textContent = inactive ? "Включить" : installed ? "Установлен" : "Установить";
    control.onclick=()=>{
      if (installed) return picker.review(()=>edit("enable",[installed]));
      if (row.dataset.authorVersion==="") return row.querySelector("[data-versions]").click();
      return picker.review(()=>prepare("plan",{project:row.dataset.project,version:row.dataset.authorVersion || ""}));
    };
    row.querySelector("b").textContent = installed && !installed.enabled ? "Выключен" : "";
  }
  async function versions(hit, button, load) {
    if (!picker.expand(button)) return;
    const seq = invalidate(), id = owner;
    const modal = $("#visualVersions"), select = $("#visualVersion"), hint = $("#visualChannel");
    const apply = picker.install();
    apply.disabled = $("#visualVersionLabel").hidden = true;
    hint.classList.remove("pack-warning");
    hint.textContent = "Получаем совместимые версии…";
    try {
      const result = await load();
      if (seq !== ticket || !here(id) || modal.hidden) return;
      if (!result.versions.length) {
        hint.textContent = "Для этой версии Minecraft нет подходящих файлов.";
        return;
      }
      const installed = new Set((inventory?.items || []).filter(item => item.project === hit.id).map(item => item.version));
      const options = result.versions.map(v => {
        const label = [v.number || v.name, channels[v.kind], Authors.date(v.date),
          installed.has(v.number) && "Установлен"];
        return new Option(label.filter(Boolean).join(" · "), v.id);
      });
      const auto = result.versions.some(v => v.kind === "release" || v.kind === "beta");
      Authors.options(select, options, result.direct, auto ? "Подобрать автоматически" : "Выбери альфа-версию");
      $("#visualVersionLabel").hidden = false;
      select.onchange = () => {
        const choice = result.versions.find(v => v.id === select.value);
        const alpha = choice?.kind === "alpha" || !auto;
        const note = alpha ? "Ранняя альфа-версия. Возможны сбои и ошибки отображения."
          : !choice ? ""
          : choice.kind === "beta" ? "В бета-версии возможны ошибки." : "";
        const loaders = kind === "shader" && choice?.loaders.length ? choice.loaders.join(", ") : "";
        const details = choice && [choice.name, loaders, bytes(choice.size)].filter(Boolean).join(" · ");
        hint.classList.toggle("pack-warning", alpha || choice?.kind === "beta");
        hint.textContent = [(result.partial || result.offline) && "Сохранённые результаты", details, note].filter(Boolean).join(" · ");
        apply.disabled = !auto && !choice;
      };
      select.onchange();
      select.focus();
      apply.onclick = () => {
        if (apply.disabled || seq !== ticket || !here(id)) return;
        picker.review(() => prepare("plan", {project: hit.id, version: select.value}));
      };
    } catch (e) {
      if (seq === ticket && !modal.hidden) hint.textContent = e?.message || String(e);
    }
  }

  function needsShaderMod(id, list) {
    return !list?.shaderMod && list?.items.some(item => item.enabled && (editable(item) || item.folder)) &&
      model.profiles.some(p => p.id === id && ["fabric", "forge", "neoforge"].includes(p.loader));
  }
  function shaderHint(id) {
    if (!here(id) || kind !== "shader" || !inventory) return;
    const needed = needsShaderMod(id, inventory);
    if (!needed) shaderErrors.delete(id);
    shaderButton.hidden = !needed || preparing === id;
    $("#visualWarning").textContent = !needed ? "" : preparing === id ? "Подготавливаем шейдеры…" :
      shaderErrors.get(id) || "Для шейдеров нужен совместимый мод.";
  }
  // Run inside the existing writer queue, strictly after ZIP confirmation:
  // cancelled imports must not install a mod, and a linked dependency may
  // already have supplied the renderer in the same transaction.
  async function prepareShaders(id, retry = false, previousProvider = null) {
    const list = await request(id, "shader", "list");
    const needed = needsShaderMod(id, list);
    const install = needed && (retry || !shaderErrors.has(id));
    if (install) preparing = id;
    try {
      if (here(id) && kind === "shader") await refresh(true, list);
      else window.Classic?.inventoryCount(id, "shaderpacks", list.items.length);
      if (!install) {
        if (list.shaderMod) {
          shaderErrors.delete(id);
          if (!previousProvider) await Mods.filesChanged(id).catch(report);
        }
        return !needed;
      }
      const result = await foreground("mods", id, "Подготавливаем шейдеры…", async () => {
        try {
          return await invoke("mods", {id, op: {action: "prepareShaders"}});
        } catch (error) {
          shaderErrors.set(id, error?.message || String(error));
          throw error;
        }
      });
      if (!result) return false;
      shaderErrors.delete(id);
      if (result.changed) await Mods.filesChanged(id).catch(report);
      if (here(id) && kind === "shader") await refresh(true);
      return true;
    } finally {
      preparing = null;
      shaderHint(id);
    }
  }
  function retryShaders() {
    const id = owner;
    if (!here(id) || kind !== "shader" || preparing === id || !needsShaderMod(id, inventory)) return;
    return queueAddon(id, ["visual", "shader", "prepareShaders"], () => {
      if (here(id) && kind === "shader") return prepareShaders(id, true);
    });
  }
  function run(action, fields, stage, id, type) {
    return foreground("visual", id, stage, () => fields?.upload ? LocalTransfer.consume(fields.upload) : request(id, type, action, fields),
      token => request(id, type, "discard", {token}));
  }
  function prepare(action, fields = {}) {
    const id = fields.upload?.id ?? owner, type = fields.upload?.kind ?? kind;
    if (!id) return;
    const previousProvider = inventory?.shaderMod;
    return queueAddon(id, ["visual", type, action, fields], async () => {
      const stage = action === "edit" ? "Проверяем файлы сборки" : action === "local" ?
        "Проверяем ZIP" : "Проверяем версию и контрольную сумму";
      const plan = await run(action, fields, stage, id, type);
      const result = await applyAddon(id, plan,
        token => run("confirm", {token}, "Применяем изменения", id, type),
        token => request(id, type, "discard", {token}));
      if (!result) return;
      if (here(id) && type === kind && action === "local" && !fields.upload) $("#visualFilter").value = "";
      const checkShader = type === "shader" && (action !== "edit" || fields.mode === "enable");
      if (checkShader && !await prepareShaders(id, false, previousProvider)) return;
      if (!here(id) || type !== kind) {
        if (!checkShader) window.Classic?.refreshCounts(id, type==="shader" ? "shaderpacks" : "resourcepacks");
        notify(labels[type] + " · " + (model.profiles.find(p => p.id === id)?.name || id));
        return;
      }
      if (!checkShader) await refresh(true);
      notify(action === "edit" ? "Изменения сохранены" : "Установка завершена. " + selectionHint(type));
    },fields.upload);
  }
  function connect() {
    shaderButton = button("Подготовить шейдеры", "btn", retryShaders);
    shaderButton.hidden = true;
    $("#visualInfo").append(shaderButton);
    picker = createAddonCatalog("visual", search, () => tab(false), () => catalog && here(owner));
    $("#visualMine").onclick = () => tab(false);
    $("#visualBrowse").onclick = () => tab(true);
    $("#visualRetry").onclick = () => refresh();
    $("#visualAdd").onclick = () => prepare("local");
    $("#visualFilter").oninput = () => { $("#visualRows").scrollTop = 0; renderLocal(); };
    $("#visualReset").onclick = () => {
      $("#visualFilter").value = "";
      renderLocal();
    };
    for (const mode of Object.keys(modes)) {
      $("#visual" + mode[0].toUpperCase() + mode.slice(1)).onclick = () => edit(mode);
    }
    $("#visualQuery").oninput = () => search(0);
    $("#visualQuery").onkeydown = event => { if (event.key === "Enter") search(0); };
    $("#visualOrder").onchange = $("#visualCategory").onchange = () => search(0);
    $("#visualTryAgain").onclick = () => search(offset);
    $("#visualClear").onclick = () => {
      $("#visualQuery").value = $("#visualCategory").value = "";
      $("#visualOrder").value = "relevance";
      search(0);
    };
    $("#visualPrev").onclick = $("#visualNext").onclick = event => {
      // Move focus before invalidating the list to avoid laying out an empty page.
      $("#visualQuery").focus({preventScroll: true});
      search(offset + (event.currentTarget.id === "visualPrev" ? -20 : 20));
    };
  }
  function closeCatalog() {
    if (page !== "visual" || !catalog) return false;
    tab(false);
    return true;
  }
  return {drop:upload=>prepare("local",{upload}),connect, sync, openInstalled, closeCatalog, get selection() { return intended || kind; }};
})();
