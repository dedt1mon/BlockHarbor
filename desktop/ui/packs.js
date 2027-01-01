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
  const filters = () => ({game: $("#packGame").value.trim(), loader: $("#packLoader").value});
  let catalog = false, offset = 0, timer, ticket = 0, pending, reading = false;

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
    const root=$("#packHits");
    if (root) InlineVersions.close(false,root);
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
  let displayTicket=0;
  let retryOffset=0;
  function search(next, wait = 0) {
    const seq = invalidate();
    Authors.leave("pack");
    const args = {...filters(), query: $("#packQuery").value.trim(), sort: $("#packOrder").value, offset: next};
    const compatibility = {game:args.game, loader:args.loader};
    retryOffset = offset = next;
    reading = true;

    const paint = pageResult => {
      if (seq !== ticket || !catalog) return;
      const {hits, total, more} = pageResult;
      $("#packResult").textContent = Authors.summary(pageResult,"По этому запросу нет сборок.");
      transition.commit();
      displayTicket=seq;
      $("#packHits").replaceChildren(...hits.map((hit,index)=>card(hit,index,compatibility)));
      const hasNext=more ?? offset+20 < total;
      $("#packPages").hidden = !offset && !hasNext;
      $("#packPrev").disabled = offset === 0;
      $("#packNext").disabled = !hasNext;
      $("#packPage").textContent = "Страница " + (offset / 20 + 1);
    };
    const transition = Authors.beginPage("pack",JSON.stringify([active()?.id,active()?.version,active()?.loader]),args);
    if (!transition.keep) $("#packResult").textContent = "";
    $("#packRetry").hidden = true;
    $("#packReset").hidden = !args.query && !args.loader && !args.game && args.sort === "relevance";
    const run = async () => {
      // A quick cache hit must not add a temporary row above the cards.
      const progress = setTimeout(() => {
        if (seq === ticket && catalog && !transition.keep) $("#packResult").textContent = "Ищем сборки…";
      }, 200);
      try {
        const scope = ["pack", compatibility];
        paint(await Authors.page(scope, args, () => request("search", args)));
      } catch (error) {
        if (seq !== ticket) return;
        offset = transition.fail() ?? next;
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
    // The default label follows the interface locale. A selected file
    // version is publisher text and must never be translated.
    const label=el("span",value);
    track.append(label);
    button.append(track);
    return label;
  }
  function card(hit, index, f) {
    const row = el("article", "", "pack-hit panel");
    row.dataset.project = hit.id;
    const head = el("div", "", "pack-head");
    const {root:info,slot,description} = Authors.caption(row,hit,"pack");
    head.append(emblem(hit), info);
    const foot = el("div", "", "pack-foot");
    const select = el("button", null, "field pack-version");
    const text = versionLabel(select, "…");
    select.append(Authors.glyph("down"));
    select.setAttribute("aria-label", "Выбрать версию · " + hit.title);
    select.setAttribute("aria-expanded", "false");
    select.type = "button";
    const install = el("button", "Скачать", "btn main");
    const load = Authors.bind(row, index, hit, ["pack",f],
      () => request("versions", {project:hit.id, ...f}),
      () => request("versions", {project:hit.id, ...f,preview:true}),()=>{
        InlineVersions.close(false,row);
        if (hit.publisher?.versions?.length) row.replaceWith(card({...hit,githubOnly:true},index,f));
        else {
          row.remove();
          if (!$("#packHits").childElementCount)
            $("#packResult").textContent="По этому запросу нет сборок.";
        }
      });
    foot.append(select, install);
    row.append(head,slot,foot);
    const generation=displayTicket;
    InlineVersions.bind(row,select,load,{kind:"modpack",...f},{
      valid:()=>generation===displayTicket && catalog && f.game===filters().game && f.loader===filters().loader,
      seed:Authors.packLabel(hit,f),
      onPick:(version,summary,recommended)=>{
        text.dataset.userText="";
        text.dir="auto";
        const kind=version.kind==="release" ? "" : " · "+t(version.kind==="beta"?"Бета":"Альфа");
        text.textContent=(recommended?"★ ":"")+(version.number || version.name || version.id)+kind;
        select.title=summary;
        CatalogCopy.version(description,hit,version);
      }
    });
    install.onclick = async () => {
      if (interfaceLocked() || install.disabled || pending || !row.isConnected) return;
      row.dataset.installing = "";
      install.disabled = true;
      install.textContent = "Проверяем…";
      try {
        const version = await InlineVersions.resolve(row);
        if (!version) return;
        const args = {project:hit.id,version:version.id};
        await submitWork("", JSON.stringify(["pack", args]), async () => {
          const result = await run("catalog", args, "Проверяем сборку");
          if (!result) return;
          await importPlan(result, false, () => row.isConnected && catalog);
        });
      } catch(error) {
        DownloadDock.warn(error,"packInstall");
      } finally {
        delete row.dataset.installing;
        install.disabled = false;
        install.textContent = "Скачать";
      }
    };
    return row;
  }

  function nameHint() {
    const name = $("#packName").value.trim();
    DownloadDock.warn(!name ? "Введи название сборки." : "", "packName");
    $("#packConfirm").disabled = !name;
  }
  async function importPlan(item, optional, follow, name = item.name) {
    // The backend reopens and hashes the same archive before committing
    // a new profile. Never reuse an abandoned token on the next attempt.
    const created = await run("import", {token:item.token,name,optional}, "Импортируем сборку");
    if (!created) return discard(item.token).catch(()=>{});
    await imported(created, item.warnings, follow());
  }
  async function preview(action, fields = {}) {
    connectPanels();
    if (pending) return;
    const refresh = catalog && reading;
    invalidate();
    const result = await run(action, fields, action === "local" ? "Выбираем архив" : "Проверяем сборку");
    if (refresh && catalog) search(offset);
    if (!result) return;
    if (!result.chooseOptional) return importPlan(result, false, () => !catalog);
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
    const plan = pending, optional = $("#packOptional").checked;
    pending = null;
    $("#packPlan").close();
    await importPlan(plan, optional, () => !catalog, name);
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
    $("#packRetry").onclick = () => search(retryOffset);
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
  function drop(upload) {
    return submitWork("", "drop-"+upload.serial, () => LocalTransfer.run(upload,async()=>{
      const item=await foreground("packs","","Проверяем сборку",()=>LocalTransfer.consume(upload),discard);
      if(!item?.token)return;
      await importPlan(item,false,()=>false);
    }));
  }
  return {drop,sync, connect, exportZip, mine, browse};
})();
