"use strict";

// Inline editing and the deleted list belong to the same library.
window.BuildsClassic = (() => {
  const archive = $("#deletedBuilds"), deleted = $("#deleted");
  const query = $("#query"), favorites = $("#onlyFavorites");
  const all=$("#buildAll"), batch=$("#buildBatch"), remove=$("#buildDelete");
  const chosen=new Set();
  let starredOnly=false, writing=false;
  const imp = $("#packImport");
  const keyed = new WeakMap();

  function focusRow(id, selector = ".star") {
    if (page !== "builds") return;
    const target = $("#library").querySelector('[data-profile="' + CSS.escape(id) + '"] ' + selector);
    if (target && !target.closest("[hidden]")) target.focus({preventScroll:true});
    else query.focus();
  }

  function action(el, icon, name) {
    el.innerHTML = ic(icon);
    if (!name) return;
    const title = document.createElement("span");
    title.textContent = name;
    el.append(title);
  }
  function actions(row, p) {
    const pick = row.querySelector(".build-pick");
    const name = pick.querySelector("strong");
    name.setAttribute("translate", "no");
    name.title = window.BlockHarborLanguage?.text("Двойное нажатие или F2") || "Двойное нажатие или F2";
    const star = row.querySelector(".star");
    star.title = p.favorite ? "Убрать из избранного" : "Добавить в избранное";
    star.classList.replace("tool", "btn");
    const pencil = row.querySelector(".pencil");
    if (pencil) {
      pencil.title = "Переименовать";
      star.before(pencil);
    }
    for (const [selector, icon, text, hint] of [
      [".settings", "gear", "Настройки", "Настройки сборки"],
      [".share", "upload", "Выгрузить", "Выгрузить сборку в ZIP"],
      [".trash", "trash", "", "Удалить сборку"]
    ]) {
      const control = row.querySelector(selector);
      control.title = hint;
      control.classList.replace("tool", "btn");
      if (icon === "trash") control.classList.add("danger");
      action(control, icon, text);
    }
    keyed.set(row, {
      id:p.id,
      favorite: p.favorite,
      search: [p.name, p.version, loaders[p.loader], p.loaderVersion].join(" ").toLowerCase()
    });
  }

  // Both entry points use the same optimistic rename command. A heading keeps
  // its listeners during editing, a list row keeps the other action buttons.
  function edit(p, display, row) {
    if (!p || interfaceLocked() || pendingSelections || display.hidden || !display.isConnected ||
        display.querySelector("input")) return;
    const originalPage = page;
    const tabIndex = display.tabIndex;
    const field = document.createElement("input");
    field.className = "build-title-input";
    field.autocomplete = "off";
    field.spellcheck = false;
    field.maxLength = 24;
    field.value = p.name;
    field.setAttribute("aria-label", "Название сборки");
    if (row) {
      display.hidden = true;
      row.insertBefore(field, display);
    } else {
      display.tabIndex = -1;
      display.replaceChildren(field);
    }
    field.focus();
    field.select();
    let done = false;
    async function finish(cancel, focus) {
      if (done) return;
      done = true;
      const name = field.value.trim();
      if (row) {
        display.hidden = false;
        field.remove();
      } else {
        display.tabIndex = tabIndex;
        if (display.contains(field)) display.textContent = p.name;
      }
      if (!cancel && display.isConnected && page === originalPage && !interfaceLocked() && !pendingSelections) {
        if (!name) notify("Введи название сборки.", true);
        else if (name !== p.name) {
          try {
            await update({action:"rename", id:p.id, expected:p.name, name});
            if (!row && display.isConnected && active()?.id === p.id) display.textContent = active().name;
          }
          catch (error) { report(error); }
        }
      }
      if (focus && !row && display.isConnected) display.focus({preventScroll:true});
      if (focus && row) focusRow(p.id);
    }
    field.onblur = () => finish(false, false);
    field.ondblclick = event => event.stopPropagation();
    field.onkeydown = event => {
      event.stopPropagation();
      if (event.isComposing || !["Escape", "Enter"].includes(event.key)) return;
      event.preventDefault();
      finish(event.key === "Escape", true);
    };
  }
  const rename = (p, row, pick) => edit(p, pick, row);
  const renameHeading = (p, display) => edit(p, display);

  // Search never recreates row controls, SVG, observers or click handlers.
  function filter() {
    const q = query.value.trim().toLowerCase();
    let count = 0;
    for (const row of $("#library").children) {
      const index = keyed.get(row);
      if (!index) continue;
      const matches = (!starredOnly || index.favorite) && index.search.includes(q);
      if (row.hidden === matches) row.hidden = !matches;
      if (matches) count++;
      else chosen.delete(index.id);
    }
    const emptyLibrary = !model.profiles.length && !q;
    $("#emptyLibrary").hidden = !emptyLibrary;
    $("#nothingFound").hidden = emptyLibrary || !!count;
    syncBatch();
  }
  function clearFilter() {
    starredOnly=false;
    chosen.clear();
    query.value="";
  }
  function syncBatch() {
    const rows=previousRows;
    let count=0, starred=true;
    const locked=writing || !!pendingSelections || interfaceLocked();
    for (const [id,{row}] of rows) {
      const info=keyed.get(row);
      if (!info) continue;
      if (!row.hidden) count++;
      const picked=chosen.has(id);
      PickRows.mark(row,picked,!locked);
      if (picked && !info.favorite) starred=false;
    }
    batch.hidden=!rows.size;
    PickRows.all(all,!!count && count===chosen.size,chosen.size);
    all.disabled=locked || !count;
    remove.disabled=locked || !chosen.size;
    favorites.disabled=locked;
    const label=chosen.size ? (starred ? "Убрать из избранного" : "В избранное") : "Избранное";
    if (favorites.dataset.actionLabel!==label) {
      favorites.dataset.actionLabel=label;
      favorites.querySelector("span").textContent=label;
    }
    if (chosen.size) favorites.removeAttribute("aria-pressed");
    else favorites.setAttribute("aria-pressed",String(starredOnly));
    favorites.classList.toggle("has-favorites", chosen.size ? starred : starredOnly);
  }
  PickRows.bind($("#library"),{
    items:()=>[...$("#library").children],
    enabled:row=>keyed.has(row) && !row.hidden && !writing && !pendingSelections && !interfaceLocked(),
    selected:row=>chosen.has(keyed.get(row).id),
    set(row,value) {
      const id=keyed.get(row).id;
      if(value) chosen.add(id);
      else chosen.delete(id);
    },
    sync:syncBatch
  });
  all.onclick=()=>{
    const complete=all.getAttribute("aria-pressed")==="true";
    chosen.clear();
    if (!complete) for (const [id,{row}] of previousRows) {
      if (!row.hidden) chosen.add(id);
    }
    syncBatch();
  };
  favorites.onclick=()=>{
    if (!chosen.size) {
      starredOnly=!starredOnly;
      filter();
    } else {
      const favorite=!model.profiles.every(p=>!chosen.has(p.id) || p.favorite);
      applyBatch({action:"favoriteSelected",favorite});
    }
  };
  remove.onclick=()=>applyBatch({action:"trashSelected"});
  async function applyBatch(op) {
    if (!chosen.size || writing || interfaceLocked() || pendingSelections) return;
    const ids=[...chosen];
    writing=true;
    syncBatch();
    try {
      await update({...op,ids});
      chosen.clear();
    } catch(error) {
      report(error);
      await update().catch(report);
    } finally {
      writing=false;
      syncBatch();
    }
  }


  // Keep the original controls and events for unchanged profiles. Reconcile
  // only the moved/changed rows. Editors and pending purge plans rely on
  // the original nodes staying connected across unrelated refreshes.
  let previousRows = new Map(), archivedRows = new Map();
  function reconcile(library, profiles, previous, inArchive) {
    const next = new Map(), fragment = document.createDocumentFragment();
    for (const profile of profiles) {
      const key = JSON.stringify(profile);
      let entry = previous.get(profile.id);
      if (entry?.key !== key) {
        const row = buildRow(profile, inArchive);
        entry = {key, row};
      }
      next.set(profile.id,entry);
    }
    for (const [id,entry] of previous) {
      if (next.get(id) !== entry) entry.row.remove();
    }
    let before = library.firstElementChild;
    for (const {row} of next.values()) {
      if (row === before) before = row.nextElementSibling;
      else if (before) library.insertBefore(row,before);
      else fragment.append(row);
    }
    if (fragment.childElementCount) library.append(fragment);
    return next;
  }
  function list() {
    if (!model.profiles.length) clearFilter();
    const sorted = [...model.profiles].sort((a,b) => Number(!!b.favorite) - Number(!!a.favorite));
    previousRows = reconcile($("#library"), sorted, previousRows, false);
    for (const id of chosen) if (!previousRows.has(id)) chosen.delete(id);
    filter();
  }

  const archiveKey = "bh4:ui:deletedBuildsOpen";
  let hadActive, savedOpen = false;
  function rememberArchive(open) {
    if (savedOpen === open) return;
    savedOpen = open;
    try {
      if (open) localStorage.setItem(archiveKey, "1");
      else localStorage.removeItem(archiveKey);
    } catch { /* Keep the manual choice for this window. */ }
  }
  function fillArchive() {
    if (deleted.parentNode !== archive || !model) return;
    if (archive.open && page === "builds") {
      archivedRows = reconcile(deleted, model.deleted, archivedRows, true);
    } else if (!archive.open && archivedRows.size) {
      archivedRows.clear();
      deleted.replaceChildren();
    }
  }
  // A native summary can be toggled by mouse or keyboard. Observe the
  // attribute before a queued toggle event or a quick navigation/reload.
  new MutationObserver(() => {
    rememberArchive(archive.open);
    fillArchive();
  }).observe(archive, {attributes:true, attributeFilter:["open"]});
  function syncArchive() {
    const hasActive = model.profiles.length > 0, count = model.deleted.length;
    if (hadActive === undefined) {
      try { savedOpen = localStorage.getItem(archiveKey) === "1"; } catch {}
      if (count && savedOpen) archive.open = true;
    }
    // Collapse once on the transition to zero, even for an IPC that
    // finishes on a different page. The user can then reopen the archive.
    if (!count || (hadActive && !hasActive)) {
      if (archive.open) archive.open = false;
      rememberArchive(false);
    }
    hadActive = hasActive;
    if (page !== "builds") return;
    const counter = $("#deletedCount");
    if (counter.textContent !== String(count)) counter.textContent = String(count);
    archive.hidden = !count;
    $("#buildArchive").hidden = !count;
    fillArchive();
  }
  // media.js owns the one-use deletion plan and creates the purge button.
  // Decorate that same button, without a second path to delete files.
  new MutationObserver(changes => {
    if (deleted.parentNode !== archive) return;
    for (const change of changes) {
      for (const node of change.addedNodes) {
        if (!node.matches?.(".media-purge") || node.closest(".archive-actions")) continue;
        node.classList.replace("tool", "btn");
        node.classList.add("danger");
        action(node, "trash", "Удалить с диска");
        const row = node.closest(".build-row");
        const controls = document.createElement("div");
        controls.className = "archive-actions";
        controls.append(row.querySelector(".btn"), node);
        row.append(controls);
      }
    }
  }).observe(deleted, {childList:true, subtree:true});

  // A catalog visit must not leave an invisible pending selection.
  new MutationObserver(()=>{
    if ($("#packLibrary").hidden && chosen.size) {chosen.clear();syncBatch();}
  }).observe($("#packLibrary"),{attributes:true,attributeFilter:["hidden"]});
  action(imp,"download","Загрузить сборку");
  function render() {
    if (page !== "builds") chosen.clear();
    else $("#newBuild").hidden = false;
    syncArchive();
  }

  const labels = {release:"Релиз", snapshot:"Снапшот", old_beta:"Бета", old_alpha:"Альфа"};
  const rank = type => type === "release" ? 0 : type === "snapshot" ? 1 : 2;
  // A small number of independently skippable blocks is cheaper to open
  // than one content-visibility boundary per version. Keep every option
  // native for typeahead, Home/End, the selected value and accessibility.
  // Older WebViews need direct options, even if a CSS feature is backported.
  let groupedVersions;
  function versionBlocks(rows) {
    if (rows.length < 48) return rows;
    if (groupedVersions === undefined) {
      const test=document.createElement("select"), block=document.createElement("div");
      block.append(new Option("test","test"));
      test.append(block);
      groupedVersions=test.options.length===1 && test.value==="test" &&
        CSS.supports("appearance","base-select") && CSS.supports("selector(::picker(select))") &&
        CSS.supports("selector(select:open)") && CSS.supports("content-visibility","auto");
    }
    if (!groupedVersions) return rows;
    const blocks=[], size=16;
    for (let i=0;i<rows.length;i+=size) {
      const block=document.createElement("div");
      block.className="version-block";
      const chunk=rows.slice(i,i+size);
      block.style.setProperty("--version-count",chunk.length);
      block.append(...chunk);
      blocks.push(block);
    }
    return blocks;
  }
  let gameIndex, remainingVersions;
  // A pointer, keyboard or assistive technology user can open the picker
  // before the next frame. Complete its options before the native action.
  function finishVersions() {
    if (remainingVersions) remainingVersions();
  }
  for (const event of ["pointerdown","focus","keydown","click"])
    game.addEventListener(event,finishVersions,{capture:true});
  // Prepare native options off the document, in small idle slices. Never
  // publish a partial list as a complete catalog or reuse a translated label
  // for another language, forced-colour mode or updated Rust snapshot.
  let prepared;
  function customPickerMode() {
    return CSS.supports("appearance","base-select") &&
      CSS.supports("selector(::picker(select))") && !matchMedia("(forced-colors:active)").matches;
  }
  function matches(index,catalog,code,custom) {
    return index?.catalog===catalog && index.code===code && index.custom===custom;
  }
  function plan(catalog,code,custom) {
    if (matches(prepared,catalog,code,custom)) return prepared;
    const groups=[[],[],[]];
    for (const entry of catalog) groups[rank(entry.type)].push(entry);
    const entries=groups[0].concat(groups[1],groups[2]);
    const templates=new Map(), options=[];
    function append(end, deadline) {
      const start=performance.now();
      for (let i=options.length;i<end;i++) {
        if (deadline && i%16===0 && (deadline.timeRemaining()<2 || performance.now()-start>=3)) break;
        const {id,type}=entries[i];
        let template=templates.get(type);
        if (!template) {
          const label=BlockHarborLanguage.text(labels[type] || type);
          const node=document.createElement("option");
          node.dataset.type=type;
          node.dataset.label=label;
          templates.set(type,template={node,label});
        }
        const title=id+" · "+template.label;
        const option=template.node.cloneNode(false);
        option.value=id;
        option.textContent=custom ? id : title;
        option.setAttribute("aria-label",title);
        options.push(option);
      }
      return options.length===entries.length;
    }
    return prepared={catalog,code,custom,entries,options,append,split:groups[0].length};
  }
  function prepareVersions(catalog,deadline) {
    if (deadline.timeRemaining()<2) return false;
    return plan(catalog,BlockHarborLanguage.code,customPickerMode()).append(catalog.length,deadline);
  }
  function versionOptions(catalog, preferred, full=false) {
    const custom=customPickerMode(), code=BlockHarborLanguage.code;
    if (matches(gameIndex,catalog,code,custom) && game.options.length===catalog.length) {
      if (preferred) game.value=preferred;
      if (!preferred || !game.value) game.selectedIndex=0;
      return;
    }
    remainingVersions=null;
    const batch=plan(catalog,code,custom);
    prepared=null;
    const {entries,options,split}=batch;
    const selected=preferred ? entries.findIndex(v=>v.id===preferred) : -1;
    const partial=!full && selected>=0 && selected<split && split<entries.length;
    const limit=partial ? split : entries.length;
    batch.append(limit);
    if (selected>=0) options[selected].selected=true;
    game.replaceChildren(...versionBlocks(options.slice(0,limit)));
    gameIndex={catalog,code,custom};
    if (!partial) return;
    // A focus or pointer event completes the same batch synchronously, even
    // if a suspended background tab never received an idle callback.
    const finish=()=>{
      if (remainingVersions!==finish) return;
      remainingVersions=null;
      batch.append(entries.length);
      game.append(...versionBlocks(options.slice(split)));
    };
    remainingVersions=finish;
    function advance(deadline) {
      if (remainingVersions!==finish) return;
      if (batch.append(entries.length,deadline.didTimeout ? null : deadline)) finish();
      else requestIdleCallback(advance,{timeout:180});
    }
    if (window.requestIdleCallback) requestIdleCallback(advance,{timeout:180});
    else requestAnimationFrame(()=>setTimeout(finish,0));
  }
  const originalOrder = [...loader.options];
  const classicOrder = ["forge","fabric","neoforge","vanilla"].map(id =>
    originalOrder.find(option => option.value === id));
  function editorLayout(profile, preset) {
    $("#editor").classList.toggle("classic-create", !profile);
    if (loader.firstElementChild!==classicOrder[0]) loader.append(...classicOrder);
    loader.value = preset?.loader || "forge";
    $("#editorLabel").textContent = "Название";
    $("#name").placeholder = "Название сборки";
    if(!profile) action($("#save"), "plus", "Создать сборку");
  }
  return {render, clearFilter, syncBatch, actions, rename, renameHeading, focusRow, list, filter, versionBlocks, versionOptions, prepareVersions, editor:editorLayout};
})();

