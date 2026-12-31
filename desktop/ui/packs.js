"use strict";

// Catalog metadata is displayed as text only. Paths, downloads, hashes and
// archive contents stay in Rust, including when a native dialog is cancelled.
const Packs = (() => {
  const request = (action, fields = {}) => invoke("packs", {op: {action, ...fields}});
  const discard = token => request("discard", {token});
  const run = (action, fields, stage) =>
    foreground("packs", fields.id || "", stage, () => request(action, fields), discard);
  const t = value => window.BlockHarborLanguage?.text(value) ?? value;
  const {count, short} = Authors;
  const channels = {release: "Релиз", beta: "Бета", alpha: "Альфа"};
  const filters = () => ({game: $("#packGame").value.trim(), loader: $("#packLoader").value});
  let catalog = false, offset = 0, timer, ticket = 0, pending, reading = false;

  // Covers both the short IPC wait and an open popover. A newer action
  // cancels only presentation, never a shared refresh or installation.
  let picker;

  function bytes(n) {
    if (n >= 1073741824) return short.format(n / 1073741824) + " ГиБ";
    if (n >= 1048576) return short.format(n / 1048576) + " МиБ";
    return count.format(Math.ceil(n / 1024)) + " КиБ";
  }
  function contents(item) {
    return count.format(item.files) + " " + plural(item.files) + " · " + bytes(item.bytes);
  }
  function plural(n) {
    if (n % 100 >= 11 && n % 100 <= 14) return "файлов";
    if (n % 10 === 1) return "файл";
    return n % 10 >= 2 && n % 10 <= 4 ? "файла" : "файлов";
  }
  function target(version, loader, pin) {
    return loaders[loader] + (pin ? " " + pin : "") + " · Minecraft " + version;
  }
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }
  function warnings(selector, items) {
    $(selector).hidden = !items.length;
    $(selector).replaceChildren(...items.map(text => el("li", text)));
  }
  function open(dialog) {
    dialog.showModal();
    dialog.querySelector(".pack-body").scrollTop = 0;
  }
  function invalidate() {
    dismissMenu();
    clearTimeout(timer);
    return ++ticket;
  }
  function sync() {
    $("#packImport").disabled = $("#packBrowse").disabled = interfaceLocked();
    $("#packImport").hidden = page !== "builds";
    if (catalog && (page !== "builds" || interfaceLocked())) {
      catalog = false;
      Authors.leave("pack");
      invalidate();
    }
    $("#packMine").setAttribute("aria-pressed", String(!catalog));
    $("#packBrowse").setAttribute("aria-pressed", String(catalog));
    $("#packLibrary").hidden = catalog;
    $("#packFilter").hidden = catalog;
    $("#packCatalog").hidden = !catalog;
  }
  async function populateGames() {
    const list = $("#packGame");
    if (list.options.length > 1) return;
    try {
      const versions = games || await invoke("versions");
      list.append(...versions.filter(v => v.type === "release").map(v => new Option(v.id, v.id)));
    } catch { /* Keep the unfiltered catalog usable while offline. */ }
  }
  function mine() {
    catalog = false;
    Authors.leave("pack");
    invalidate();
    sync();
  }
  function browse() {
    connectPanels();
    if (interfaceLocked()) return;
    catalog = true;
    show("builds");
    populateGames();
    search(0);
    $("#packQuery").focus({preventScroll: true});
  }
  function search(next, wait = 0) {
    const seq = invalidate();
    Authors.leave("pack");
    const args = {...filters(), query: $("#packQuery").value.trim(), sort: $("#packOrder").value, offset: next};
    const compatibility = {game:args.game, loader:args.loader};
    offset = next;
    reading = true;
    let painted = false;
    const paint = pageResult => {
      if (seq !== ticket || !catalog) return;
      const {hits, total, more} = pageResult;
      // Do not replace a card after a user has started choosing a version.
      const keepCards = painted && (picker || $("#packHits").contains(document.activeElement)
        || $("#packHits").querySelector("[data-installing],[data-picked],:popover-open"));
      painted = true;
      // The shelf is a normal, usable view of this catalogue. Do not announce
      // its origin, even for the first paint before the live response arrives.
      $("#packResult").textContent = hits.length || keepCards ? "" : "По этому запросу нет сборок.";
      transition.commit();
      if (!keepCards) $("#packHits").replaceChildren(...hits.map((hit,index)=>card(hit,index,compatibility)));
      const hasNext=more ?? offset+20 < total;
      $("#packPages").hidden = !offset && !hasNext;
      $("#packPrev").disabled = offset === 0;
      $("#packNext").disabled = !hasNext;
      $("#packPage").textContent = "Страница " + (offset / 20 + 1);
    };
    const transition = Authors.beginPage("pack","builds");
    if (!transition.keep) $("#packResult").textContent = "";
    $("#packRetry").hidden = true;
    $("#packReset").hidden = !args.query && !args.loader && !args.game && args.sort === "relevance";
    const run = async () => {
      // A quick cache hit must not add a temporary row above the cards.
      const progress = setTimeout(() => {
        if (seq === ticket && catalog && !painted && !transition.keep) $("#packResult").textContent = "Ищем сборки…";
      }, 200);
      try {
        const scope = ["pack", compatibility];
        paint(await Authors.page(scope, args, () => request("search", args), paint));
      } catch (error) {
        if (seq !== ticket) return;
        if (painted && /отмен/i.test(String(error))) {
          $("#packResult").textContent = "";
          return;
        }
        transition.fail();
        $("#packResult").textContent = error?.message || error;
        $("#packRetry").hidden = false;
      } finally {
        clearTimeout(progress);
        if (seq === ticket) reading = false;
      }
    };
    if (wait) timer = setTimeout(run, wait);
    else run();
  }

  // Keep the card stable while Rust retrieves its image, or if no cover exists.
  function emblem(hit) {
    const id=hit.id;
    let seed = 7;
    for (const c of id) seed = (Math.imul(seed, 31) + c.charCodeAt(0)) >>> 0;
    const mark = el("span", "", "pack-emblem tone-" + seed % 4);
    mark.setAttribute("aria-hidden", "true");
    Authors.cover(hit,mark);
    if (mark.classList.contains("catalog-cover")) return mark;
    // A single vector path preserves the old symmetric 5×5 fallback. A
    // grid of 25 cells per icon used to be laid out again on every popup.
    const ns="http://www.w3.org/2000/svg";
    const icon=document.createElementNS(ns,"svg"), art=document.createElementNS(ns,"path");
    icon.setAttribute("viewBox","0 0 5 5");
    let pixels="";
    const masks=[1,2,4,2,1];
    for (let y=0;y<5;y++) {
      seed=(Math.imul(seed,1664525)+1013904223)>>>0;
      const bits=seed%7+1;
      for (let x=0;x<5;x++) if (bits&masks[x]) pixels+="M"+x+" "+y+"h1v1h-1Z";
    }
    art.setAttribute("d",pixels);
    icon.append(art);
    mark.append(icon);
    return mark;
  }
  // Keep the button stationary while its label pans inside a clipped track.
  function versionLabel(button,value) {
    const track=el("span","","pack-choice-track");
    const label=el("bdi",value);
    track.append(label);
    button.append(track);
    return label;
  }
  let optionGroup;
  function groupTemplate(button) {
    if (!optionGroup) {
      optionGroup=el("div","","pack-choice-group");
      optionGroup.setAttribute("role","presentation");
      for (let i=0;i<16;i++) optionGroup.append(button.cloneNode(true));
    }
    return optionGroup;
  }
  function card(hit, index, f) {
    const row = el("article", "", "pack-hit panel");
    row.dataset.project = hit.id;
    const head = el("div", "", "pack-head");
    const {root:info,description} = Authors.caption(row,hit,"pack");
    head.append(emblem(hit), info);
    const foot = el("div", "", "pack-foot");
    const select = el("button", null, "field pack-version");
    const text = versionLabel(select, "Последняя версия");
    select.append(Authors.glyph("down"));
    select.setAttribute("aria-label", "Выбрать версию · " + hit.title);
    select.setAttribute("aria-haspopup", "listbox");
    select.setAttribute("aria-expanded", "false");
    // Allocate the popover and its keyboard controls only if opened.
    let menu, openMenu;
    select.type = "button";
    select.onclick = () => {
      if (picker?.select===select) return dismissMenu();
      if (interfaceLocked() || install.disabled || !row.isConnected) return;
      dismissMenu();
      if (!menu) openMenu=attachMenu();
      picker={select, menu};
      openMenu(picker);
    };
    const install = el("button", "Скачать", "btn main");
    const status = el("small", "", "pack-status");
    status.setAttribute("role", "status");
    const load = Authors.bind(row, index, hit, ["pack",f],
      () => request("versions", {project:hit.id, ...f}),
      () => request("versions", {project:hit.id, ...f,preview:true}),()=>{
        if (picker?.select===select) dismissMenu();
        if (hit.publisher?.versions?.length) row.replaceWith(card({...hit,githubOnly:true},index,f));
        else {
          row.remove();
          if (!$("#packHits").childElementCount)
            $("#packResult").textContent="По этому запросу нет сборок.";
        }
      });
    let selected, source, ordered;
    async function choices(latest=false, turn) {
      const result = await load(latest);
      // A submitted download outlives its card when filters change.
      if (!latest && (turn!==picker || !row.isConnected)) return [];
      // Only identical immutable arrays can reuse the order. A live
      // response, even with unchanged IDs, may carry different metadata.
      if (source!==result.versions) {
        source=result.versions;
        ordered=source.map(version=>({version, time:Date.parse(version.date)||0}))
          .sort((a,b)=>b.time-a.time ||
            Number(b.version.kind==="release")-Number(a.version.kind==="release"))
          .map(entry=>entry.version);
      }
      if (!ordered.length || status.textContent)
        status.textContent = ordered.length ? "" : "Нет подходящих версий .mrpack. Попробуй другие фильтры.";
      return ordered;
    }
    function attachMenu() {
      menu = el("div", "", "pack-choices");
      // The trigger is part of the dismissal boundary even on WebView2
      // versions that dismiss automatic popovers before button activation.
      menu.popover = "manual";
      menu.setAttribute("role", "listbox");
      menu.setAttribute("aria-label", hit.title);
      // Channel labels are localized here. Modpack names and version IDs
      // are text from the catalog, not interface phrases.
      menu.setAttribute("data-user-text","");
      foot.append(menu);
      function positionMenu(count) {
        const area=select.getBoundingClientRect();
        const rowHeight=Math.max(36,Math.ceil(parseFloat(getComputedStyle(document.documentElement).fontSize)*2.6));
        const below=innerHeight-area.bottom, above=area.top;
        const rows=Math.min(5,count);
        const inset=12; // gap, border and viewport margin
        const up=below<rows*rowHeight+inset && above>below;
        const fit=Math.max(1,Math.floor(((up ? above : below)-inset)/rowHeight));
        menu.style.setProperty("--pack-row",rowHeight+"px");
        Object.assign(menu.style, {
          left:area.left+"px", width:area.width+"px",
          top:up ? "auto" : (area.bottom+5)+"px",
          bottom:up ? (innerHeight-area.top+5)+"px" : "auto",
          maxHeight:(Math.min(rows,fit)*rowHeight+2)+"px"
        });
      }
      let choicesById, rendered, language, currentChoice;
      const optionTemplate=el("button");
      optionTemplate.type="button";
      optionTemplate.setAttribute("role","option");
      optionTemplate.setAttribute("aria-selected","false");
      versionLabel(optionTemplate,"");
      function populate(list) {
        if (rendered===list && language===document.documentElement.lang) return currentChoice;
        const localized=Object.fromEntries(Object.entries(channels).map(([k,name])=>[k,t(name)]));
        const fragment=document.createDocumentFragment();
        choicesById=new Map();
        let active, next;
        // Keep all choices accessible. Leave the first five rows plus a
        // small scroll buffer ungrouped, then defer layout in batches.
        for (let i=-1;i<list.length;i++) {
          const v=list[i];
          if (i>=8 && !next) {
            const group=groupTemplate(optionTemplate).cloneNode(true);
            while (group.childElementCount>list.length-i) group.lastElementChild.remove();
            fragment.append(group);
            next=group.firstElementChild;
          }
          const node=next || optionTemplate.cloneNode(true);
          if (next) next=next.nextElementSibling;
          else fragment.append(node);
          node.firstElementChild.firstElementChild.textContent=v ? [v.loaders.map(k=>loaders[k] || k).join(", "),v.games[0],
            v.number || v.name,localized[v.kind]].filter(Boolean).join(" · ") : t("Последняя версия");
          node.dataset.version=v?.id || "";
          if (selected?.id===v?.id) {
            active=node;
            node.setAttribute("aria-selected","true");
          }
          if (v) choicesById.set(v.id,v);
        }
        menu.replaceChildren(fragment);
        rendered=list;
        language=document.documentElement.lang;
        currentChoice=active || menu.firstElementChild;
        return currentChoice;
      }
      menu.onclick=event=>{
        const node=event.target.closest("button[data-version]");
        if (!node || !menu.contains(node)) return;
        currentChoice?.setAttribute("aria-selected","false");
        node.setAttribute("aria-selected","true");
        currentChoice=node;
        selected=choicesById.get(node.dataset.version);
        row.toggleAttribute("data-picked",!!selected);
        text.textContent=node.textContent;
        select.setAttribute("aria-label",text.textContent+" · "+hit.title);
        menu.hidePopover();
        select.focus({preventScroll:true});
      };

      menu.onkeydown = event => {
        if (!["ArrowDown","ArrowUp","Home","End","Escape"].includes(event.key)) return;
        event.preventDefault();
        event.stopPropagation();
        if (event.key === "Escape") { menu.hidePopover(); select.focus(); return; }
        const buttons = [...menu.querySelectorAll("button")];
        const index = buttons.indexOf(document.activeElement);
        const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length-1 :
          Math.max(0, Math.min(buttons.length-1, index+(event.key==="ArrowUp"?-1:1)));
        buttons[next]?.focus();
      };
      menu.addEventListener("beforetoggle", event => {
        const closed=event.newState==="closed";
        if (closed && picker?.menu===menu) {
          picker.stopLayout();
          picker=null;
        }
        select.setAttribute("aria-expanded",String(!closed));
      });
      return async turn => {
        const current=()=>picker===turn && row.isConnected && !interfaceLocked() && !install.disabled;
        // Opening an empty popover forces WebView2 to lay out the card and
        // its placeholder, only to repeat the work for the real options.
        // Build the list off screen first. Give slow requests a progress
        // indication without ever delaying a ready result.
        let count=1;
        turn.realign=()=>positionMenu(count);
        turn.stopLayout=observePickerLayout(select,alignPicker);
        const waiting=setTimeout(()=>{
          if (!current()) return;
          rendered=currentChoice=choicesById=null;
          menu.replaceChildren(el("span",t("Загружаем список версий…")));
          turn.realign();
          menu.showPopover();
        },45);
        try {
          const list=await choices(false,turn);
          if (!current() || !list.length) {
            if (picker===turn) dismissMenu();
            return;
          }
          count=list.length+1;
          turn.realign();
          const active=populate(list);
          if (!menu.matches(":popover-open")) menu.showPopover();
          active.focus({preventScroll:true});
          if (active===menu.firstElementChild) menu.scrollTop=0;
          else active.scrollIntoView({block:"nearest",inline:"nearest"});
        } catch(error) {
          if (picker!==turn) return;
          dismissMenu();
          if (row.isConnected) DownloadDock.warn(error,"packVersion");
        } finally {
          clearTimeout(waiting);
        }
      };
    }
    install.onclick = async () => {
      if (interfaceLocked() || install.disabled || pending || !row.isConnected) return;
      row.dataset.installing = "";
      install.disabled = true;
      install.textContent = "Проверяем…";
      try {
        const version = selected || (await choices(true)).find(v=>v.kind==="release" || v.kind==="beta");
        if (!version) return;
        const args = {project:hit.id,version:version.id};
        await submitWork("", JSON.stringify(["pack", args]), async () => {
          const result = await run("catalog", args, "Проверяем сборку");
          if (!result) return;
          const created = await run("import", {token:result.token,name:result.name,optional:false}, "Импортируем сборку");
          if (created) await imported(created, result.warnings, row.isConnected && catalog);
        });
      } catch(error) {
        DownloadDock.warn(error,"packInstall");
      } finally {
        delete row.dataset.installing;
        install.disabled = false;
        install.textContent = "Скачать";
      }
    };
    foot.append(select, install);
    row.append(head, description, foot, status);
    return row;
  }

  function nameHint() {
    const name = $("#packName").value.trim();
    const same = model.profiles.some(p => p.name.toLowerCase() === name.toLowerCase());
    DownloadDock.warn(!name ? "Введи название сборки."
      : same ? "Такое название уже есть. Существующая сборка останется без изменений." : "", "packName");
    $("#packConfirm").disabled = !name;
  }
  async function preview(action, fields = {}) {
    connectPanels();
    if (pending) return;
    const refresh = catalog && reading;
    invalidate();
    const result = await run(action, fields, action === "local" ? "Выбираем архив" : "Проверяем сборку");
    if (refresh && catalog) search(offset);
    if (!result) return;
    await waitForDialogs();
    pending = result;
    $("#packPlanTitle").textContent = result.format === "mrpack"
      ? "Импорт из Modrinth" : "Импорт ZIP BlockHarbor";
    $("#packName").value = Array.from(result.name).slice(0, 24).join("");
    $("#packTarget").textContent = target(result.version, result.loader, result.pin);
    $("#packContents").textContent = (result.optional ? "Вместе с необязательными файлами · " : "") + contents(result);
    $("#packOptionalLabel").hidden = !result.optional;
    $("#packOptionalLabel span").textContent = "Добавить необязательные файлы (" + count.format(result.optional) + ")";
    $("#packOptional").checked = false;
    warnings("#packWarnings", result.warnings);
    open($("#packPlan"));
    nameHint();
    $("#packName").select();
  }
  async function confirm(event) {
    event.preventDefault();
    const name = $("#packName").value.trim();
    if (busy() || !pending || !name) return;
    const op = {token: pending.token, name, optional: $("#packOptional").checked};
    pending = null;
    $("#packPlan").close();
    const created = await run("import", op, "Импортируем сборку");
    if (created) await imported(created);
  }
  async function imported(created, notes = [], follow = true) {
    try {
      await update();
      if (follow && page === "builds" && !document.querySelector("dialog[open]") &&
          (!created.id || active()?.id === created.id)) {
        $("#query").value = "";
        show("home");
      }
      notify([t("Сборка импортирована")+" · "+created.name, ...notes.map(t)].join(" "));
    } catch (error) { report(error); }
  }
  async function exportZip(p, button) {
    const arrival = window.DownloadArrivalUI?.capture(button);
    return submitWork(p.id, "export", () => saveZip(p, arrival));
  }
  async function saveZip(p, arrival) {
    const saved = await run("export", {id:p.id,config:true,quick:true}, "Сохраняем архив");
    if (!saved) return;
    window.DownloadArrivalUI?.complete(arrival);
    notify([t("Загрузки")+" · "+saved.filename, ...saved.warnings.map(t),
      t("В ZIP есть настройки. Проверь их перед отправкой.")].join(" "));
  }
  function connect() {
    $("#packImport").onclick = () => submitWork("", "import", () => preview("local"));
    $("#packMine").onclick = mine;
    $("#packBrowse").onclick = browse;
  }
  let connected=false;
  function connectPanels() {
    if (connected) return;
    ensurePanel("packCatalog");
    ensurePanel("packPlan");
    connected=true;
    $("#packQuery").oninput = () => search(0);
    $("#packQuery").onkeydown = event => { if (event.key === "Enter") search(0); };
    $("#packGame").onchange = $("#packOrder").onchange = $("#packLoader").onchange = () => search(0);
    $("#packRetry").onclick = () => search(offset);
    $("#packReset").onclick = () => {
      $("#packQuery").value = $("#packGame").value = $("#packLoader").value = "";
      $("#packOrder").value = "relevance";
      search(0);
    };
    $("#packPrev").onclick = $("#packNext").onclick = event => {
      // Move focus before invalidating the list to avoid laying out an empty page.
      $("main").scrollTop = 0;
      $("#packQuery").focus({preventScroll: true});
      search(offset + (event.currentTarget.id === "packPrev" ? -20 : 20));
    };
    for (const button of document.querySelectorAll("[data-pack-close]")) {
      button.onclick = () => button.closest("dialog").close();
    }
    $("#packName").oninput = nameHint;
    $("#packPlan form").onsubmit = confirm;
    $("#packPlan").onclose = () => {
      if (!pending || $("#packPlan").open) return;
      const {token} = pending;
      pending = null;
      discard(token).catch(report);
    };
  }
  function dismissMenu() {
    if (!picker) return;
    const {menu}=picker;
    picker.stopLayout();
    picker=null;
    if (menu.matches(":popover-open")) menu.hidePopover();
  }
  function alignPicker() {
    if (!picker) return;
    const box=picker.select.getBoundingClientRect(), main=$("main").getBoundingClientRect();
    if (!box.width || box.bottom<=main.top || box.top>=main.bottom) return dismissMenu();
    picker.realign();
  }
  document.querySelector("main").addEventListener("scroll", alignPicker, {passive:true});
  const outside = event => {
    if (picker && !picker.menu.contains(event.target) && !picker.select.contains(event.target))
      dismissMenu();
  };
  document.addEventListener("pointerdown", outside, true);
  document.addEventListener("focusin", outside);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.target.closest(".pack-choices")) dismissMenu();
  });
  function drop(upload) {
    return submitWork("", "drop-"+upload.serial, () => LocalTransfer.run(upload,async()=>{
      const item=await foreground("packs","","Проверяем сборку",()=>LocalTransfer.consume(upload),discard);
      if(!item?.token)return;
      const created=await run("import",{token:item.token,name:item.name,optional:false},"Импортируем сборку");
      if(created) await imported(created,item.warnings,false);
      else await discard(item.token).catch(()=>{});
    }));
  }
  return {drop,sync, connect, exportZip, mine, browse};
})();
