"use strict";
// Native shell and build tools share one set of navigation controls.
window.Classic = (() => {
  const d = document, root = d.documentElement, id = k => d.getElementById(k);
  const local = (key, fallback) => {try {return localStorage.getItem(key) || fallback;} catch {return fallback;}};
  const text = s => s;
  const call = op => invoke("hub", {op});
  const header = $("header .actions");
  const name = $('[data-view="skins"]');
  const paintKeys = ["themeColor","surfaceColor","accentColor","textColor"];
  const defaults = {themeColor:null,surfaceColor:null,accentColor:null,textColor:null,scale:100,reduced:false,detailColors:{},fontFamily:"",sidebarArt:true};
  try {localStorage.removeItem("bh16.layout");} catch { /* No persisted layout needed. */ }
  const cachedLanguage = local("bh4:ui:language","");
  const hasLanguage = value => typeof value === "string" && Object.hasOwn(Coop.locales,value);
  let pref = {...defaults,language:hasLanguage(cachedLanguage) ? cachedLanguage : "ru",
    layout:"classic",minimize:true};
  let revision = 0, pending, serial=Promise.resolve(), ticks=0;
  let logoReady = false, logoDirty = false;
  let previousPage, request;

  // A startup snapshot can be older than the migrated SQLite row. Never let
  // retired overrides escape through a later preference write or theme export.
  function currentDetails(input) {
    const details = {...input};
    if (!Object.hasOwn(details,"topBarIcons") && Object.hasOwn(details,"topBarText"))
      details.topBarIcons=details.topBarText;
    for (const key of ["topBarText","topDivider","sceneActive","sceneActiveInk","activeTab"])
      delete details[key];
    return details;
  }

  function colors() {
    const season = HarborSeasons.current(displaySeason());
    const view = HarborSeasons.palette({season});
    for (const key of paintKeys) if (pref[key]) view[key]=pref[key];
    view.detailColors=pref.detailColors || {};
    const palette=AppearanceColors.apply(view);
    HarborSeasons.showShore(pref.sidebarArt!==false);
    HarborArt.setMotion(pref.harborMotion);
    root.toggleAttribute("data-user-font",!!pref.fontFamily);
    root.style.fontFamily=pref.fontFamily ? JSON.stringify(pref.fontFamily)+",var(--interface-fonts)" : "";
    window.Preferences19?.sync(palette.details,pref);
    root.style.fontSize = (15*pref.scale/100)+"px";
    root.classList.toggle("reduce-fx",pref.reduced);
    id("typeScale").value=pref.scale+"%";
  }
  function save() {
    clearTimeout(pending); pending=null;
    if (logoDirty) {
      logoDirty = false;
      lastIconWrite = performance.now();
      // Explorer only sees a settled colour. Intermediate pointer movement
      // is rendered by the native window and tray without writing files.
      publishIcon();
    }
    const stamp=++revision;
    serial=serial.then(async()=>{
      if (stamp!==revision) return;
      // A language or resolution change queued behind an import must
      // preserve the newly committed palette.
      await call({kind:"save",value:{...pref}});
      if(stamp===revision) id("paintStatus").hidden=true;
    }).catch(()=>{
      if(stamp!==revision) return;
      const msg=id("paintStatus");
      msg.hidden=false;
      const retry=d.createElement("button");
      retry.className="btn"; retry.type="button"; retry.textContent=text("Повторить"); retry.onclick=save;
      msg.replaceChildren(text("Не удалось сохранить оформление. "), retry);
    });
  }
  // Keep a strict allowlist. In particular, never clone the whole profile:
  // the wallpaper and its crop stay in the local background database.
  function themeFile() {
    const file={
      format:"BlockHarbor.theme", version:1, season:displaySeason(),
      fontFamily:pref.fontFamily || "", scale:pref.scale, sidebarArt:pref.sidebarArt!==false,
      harborMotion:HarborArt.motion, detailColors:currentDetails(pref.detailColors)
    };
    for (const key of paintKeys) if (pref[key]) file[key]=pref[key];
    return file;
  }

  function applyTheme(file, previous) {
    if (pending || logoDirty) save();
    // Order the import with both the global season queue and the preference
    // writer. Only repaint after the single SQLite transaction has succeeded.
    const task=Promise.all([serial,sequence]).then(async()=>{
      if (closingWindow || savingSeason || JSON.stringify(themeFile())!==previous)
        throw new Error("themeChanged");
      const ok=await call({kind:"applyTheme",theme:file,language:pref.language});
      if (ok!==true) throw new Error("themeApply");
      for (const key of paintKeys) pref[key]=file[key] ?? null;
      Object.assign(pref,{
        detailColors:currentDetails(file.detailColors),fontFamily:file.fontFamily,scale:file.scale,
        sidebarArt:file.sidebarArt,harborMotion:file.harborMotion
      });
      model.season=file.season;
      id("paintStatus").hidden=true;
      lastIconWrite=performance.now();
      theme();
    });
    serial=sequence=task.catch(()=>{});
    return task;
  }

  function flushLogo() {
    if (logoDirty) save();
    return serial;
  }
  // A close or installation move can interrupt a non-logo colour debounce
  // as well as an in-flight reset/import. Drain both before leaving.
  async function flushAppearance() {
    // Another edit may be queued while SQLite is busy. Drain the latest
    // revision as well, without waiting for an untouched colour picker.
    let queued;
    do {
      if (pending || logoDirty) save();
      queued=serial;
      await queued;
    } while (queued!==serial || pending || logoDirty);
  }
  function labelAction(button, icon, label) {
    button.replaceChildren();
    if(icon) button.insertAdjacentHTML("afterbegin",ic(icon));
    button.append(text(label));
  }
  function setupActions() {
    for(const [browse,tools] of [[id("modBrowse"),id("modTools")],[id("visualBrowse"),id("visualTools")]]) {
      mount(browse,tools);
      browse.classList.add("btn","main");
      labelAction(browse,"download",browse.id==="modBrowse"?"Скачать мод":"Скачать ресурс-пак");
    }
    labelAction(id("modImport"),"plus","Загрузить мод");
    labelAction(id("visualAdd"),"plus","Загрузить ресурс-пак");
  }
  // The hero always has its final geometry. A late counter request must
  // never resize the canvas, unmount the title or overwrite another build.
  // The unpacked development scripts can load after the first
  // render. Only the single production script guarantees the handoff.
  let reading=null, opening=root.hasAttribute("data-split-tools");
  function homeVisible() {
    if (!opening) return;
    opening=false;
    if (page==="home") BuildCovers.home(active()?.id);
    if (reading) readCounts(reading);
  }
  const countKey = button => button.dataset.kind || ({maps:"maps",worlds:"datapacks",diagnostics:"diagnostics"})[button.dataset.homePage || button.dataset.openPage];
  const counters=new Map(Array.from(d.querySelectorAll(".addition-grid .tile"),btn=>[countKey(btn),btn]));
  const tabCounts=new Map(Array.from(id("addonTabs").querySelectorAll("button:has(span)"),btn=>[countKey(btn),btn.querySelector("span")]));
  function stats(activity) {
    id("totalDays").textContent=activity?.totalDays ?? "—";
    id("streakDays").textContent=activity?.streakDays ?? "—";
    const flame=id("dayFlame");
    flame.toggleAttribute("hidden",!activity?.flame);
    flame.setAttribute("class","flame "+(activity?.flame || ""));
  }
  function setCount(btn,n) {
    const known=Number.isInteger(n), key=countKey(btn);
    btn.querySelector("small").textContent=known?String(n):"—";
    if (key==="diagnostics") btn.toggleAttribute("data-has-errors",known && n>0);
    const badge=tabCounts.get(key);
    if (badge) {
      const label=known?" · "+n:"";
      if (badge.textContent!==label) badge.textContent=label;
    }
  }
  // Prefer a completed inventory scan to an older pending home snapshot.
  function inventoryCount(profile,kind,n) {
    if(profile!==active()?.id || !counters.has(kind)) return;
    pendingCounts.delete(kind);
    if(reading?.id===profile) reading.known.set(kind,n);
    setCount(counters.get(kind),n);
  }
  // A background commit can finish on another tab. Refresh only affected
  // totals. A newer list or a profile switch supersedes pending reads.
  const pendingCounts=new Map();
  const refreshDatapacks=profile=>refreshCounts(profile,"datapacks");
  async function refreshCounts(profile,...kinds) {
    if(profile!==active()?.id || (page!=="home" && !buildTools.has(page))) return;
    const ticket={};
    for(const kind of kinds) pendingCounts.set(kind,ticket);
    try {
      const summary=await call({kind:"home",id:profile});
      if(summary?.id!==profile) return;
      for(const kind of kinds) {
        if(pendingCounts.get(kind)===ticket && Number.isInteger(summary.counts?.[kind]))
          inventoryCount(profile,kind,summary.counts[kind]);
      }
    } catch { /* The next summary will retry without disturbing other counts. */ }
    finally {
      for(const kind of kinds) if(pendingCounts.get(kind)===ticket) pendingCounts.delete(kind);
    }
  }
  function detail(p) {
    id("playDays").hidden=!p;
    if(!p) {pendingCounts.clear();request=null;reading=null;stats(null);return;}
    if(reading?.id===p.id) return;
    pendingCounts.clear();
    if(request!==p.id) {
      stats(null);
      for(const btn of counters.values()) setCount(btn);
      request=p.id;
    }
    const snapshot=reading={id:p.id,known:new Map()};
    // Reserve the final geometry immediately. Don't let mod and world
    // enumeration compete with drawing Home. If the selection changes
    // before reveal, only the latest snapshot will ever reach the disk.
    if (!opening) readCounts(snapshot);
  }
  function readCounts(snapshot) {
    if (reading!==snapshot || snapshot.id!==active()?.id) {
      if (reading===snapshot) reading=null;
      return;
    }
    call({kind:"home",id:snapshot.id}).then(result=>{
      if(reading!==snapshot || result?.id!==active()?.id) return;
      stats(result.activity);
      for(const [kind,btn] of counters) setCount(btn,snapshot.known.get(kind) ?? result.counts?.[kind]);
    }).catch(()=>{ /* Retain the last committed counters for this selection. */ })
      .finally(()=>{if(reading===snapshot)reading=null;});
  }
  function selectTab() {
    const kind=page==="visual"?(Visual.selection==="shader"?"shaderpacks":"resourcepacks"):page;
    const add=id("visualAdd");
    if(page==="visual" && add.dataset.category!==kind) {
      add.dataset.category=kind;
      labelAction(id("visualBrowse"),"download",kind==="shaderpacks"?"Скачать шейдер":"Скачать ресурс-пак");
      labelAction(add,"plus",kind==="shaderpacks"?"Загрузить шейдер":"Загрузить ресурс-пак");
    }
    for(const button of id("addonTabs").querySelectorAll("button")) {
      button.setAttribute("aria-pressed",String((button.dataset.openPage || button.dataset.kind)===kind));
    }
  }
  let returnPage="home";
  function buildHeader(p) {
    id("crumb").textContent=text("Настройки сборки");
    $('aside [data-view="builds"]').classList.add("sel");
    const title=id("contentTitle");
    if(!title.childElementCount && title.textContent!==p.name) title.textContent=p.name;
    selectTab();
  }
  function mount(node,parent) {
    if(node.parentElement!==parent) parent.append(node);
  }
  function render() {
    if(!model)return;
    const p=active(), has=!!p;
    const onMain=page==="home";
    const inLibrary=page==="builds";
    const buildActions=$("#buildHeading .actions"), homeActions=$("#homeHeading .actions");
    if (onMain) {
      if (!opening) BuildCovers.home(p?.id);
      const chooser=id("homeBuild");
      if (homeActions.firstElementChild!==chooser) homeActions.prepend(chooser);
    } else mount(id("homeBuild"),header);
    mount(id("packImport"),inLibrary?buildActions:header);
    mount(id("newBuild"),onMain?homeActions:inLibrary?buildActions:header);
    const welcome=!has;
    id("classicWelcome").hidden=!welcome;
    id("homeScreen").classList.toggle("welcome-panel",welcome);
    id("identity").hidden=page!=="skins";
    id("additionPanel").hidden=!has;
    for(const button of d.querySelectorAll(':is(#addonTabs,.addition-grid) :is([data-kind="mods"],[data-kind="shaderpacks"])'))
      button.hidden=p?.loader==="vanilla";
    const configuring=has && buildTools.has(page);
    id("contents").hidden=!configuring;
    if(configuring) buildHeader(p);
    id("accountChip").hidden=!has;
    id("topUser").textContent=model.nickname || text("Мой профиль");
    if(page==="skins") id("crumb").textContent=name.getAttribute("aria-label");
    id("backFromView").hidden=!configuring;
    if(onMain || configuring) detail(p);
    if(previousPage!==page) {
      if(!configuring) returnPage=inLibrary?"builds":"home";
      previousPage=page;

    }
    window.BuildsClassic?.render();
    window.ProfileClassic?.render();
  }
  id("downloads").onclick=()=>invoke("downloads").catch(report);
  id("accountChip").onclick=()=>show("skins");
  function back(){
    if (page==="maps" && Maps.closeCatalog()) return;
    if (page==="worlds" && Worlds.closeCatalog?.()) return;
    if (page==="mods" && Mods.closeCatalog?.()) return;
    if (page==="visual" && Visual.closeCatalog?.()) return;
    show(returnPage);
  }
  id("backFromView").onclick=()=>show("builds");
  d.addEventListener("keydown",event=>{
    if(event.key!=="Escape" || event.defaultPrevented || !buildTools.has(page) ||
        d.querySelector("dialog[open]") || event.target.closest("input,textarea,select,[contenteditable]")) return;
    event.preventDefault();
    back();
  });
  function renameHeading(event) {
    const display=id("contentTitle");
    if (event.target!==display || !active() || interfaceLocked() || pendingSelections) return;
    event.preventDefault();
    window.BuildsClassic?.renameHeading(active(),display);
  }
  id("contentTitle").ondblclick=renameHeading;
  id("contentTitle").onkeydown=event=>{
    if(event.key==="F2" || event.key==="Enter") renameHeading(event);
  };
  id("instanceFolder").onclick=()=>{
    const p=active();
    if(p)invoke("sessions",{id:p.id,op:{kind:"instanceFolder"}}).catch(report);
  };
  d.addEventListener("click",event=>{
    const button=event.target.closest("button");
    if(!button)return;
    const parent=button.closest(".bh-dialog");
    if (button.hasAttribute("data-close-box") || button.hasAttribute("data-open-media")) {
      parent?.close(); return;
    }
    const next=button.dataset.homePage || button.dataset.openPage, kind=button.dataset.kind;
    if(!next && !(kind && button.closest("#addonTabs,.addition-grid")))return;
    parent?.close();
    if(next) {show(next);return;}
    if(kind==="mods") show("mods");
    else {
      useBuildTools(()=>{
        Visual.openInstalled(kind==="shaderpacks"?"shader":"resource");
        selectTab();
      });
    }
  },true);
  id("typeScale").onchange=()=>{pref.scale=parseInt(id("typeScale").value,10);colors();save();};
  id("resetPaint").onclick=()=>{
    // Set the effective season first so the reset palette and its native
    // icon both use the calendar, including while a manual choice is saving.
    if (displaySeason() !== "auto") chooseSeason("auto");
    customize({...defaults,detailColors:{},harborMotion:false},true);
  };
  window.addEventListener("bhLanguage",e=>{pref.language=e.detail;save();});
  if (!root.hasAttribute("data-split-tools")) setupActions();
  if(model) render();
  const earlyPreferences=window.__BH_OPENING?.preferences;
  if (window.__BH_OPENING) delete window.__BH_OPENING;
  const localePreference = (earlyPreferences
    ? earlyPreferences.then(reply=>reply ? reply.value : call({kind:"preferences"}))
    : call({kind:"preferences"})).then(stored=>{
    if(revision || pending)return;
    if(!stored) {
      // Only a new installation with no saved UI preference uses the
      // wizard language. Never save a default layout over imported settings.
      const code=window.__BH_SETUP_LANGUAGE;
      if(hasLanguage(cachedLanguage)) return save();
      if(!hasLanguage(code)) return;
      pref.language=code;
      try { localStorage.setItem("bh4:ui:language",code); } catch { /* Session only. */ }
      const syncLanguage=local("bh4:sync:language","");
      if(!hasLanguage(local("bh4:coop:language","")) && !hasLanguage(syncLanguage)) Coop.language(code);
      if(!hasLanguage(syncLanguage)) window.dispatchEvent(new CustomEvent("bhSyncLanguage",{detail:code}));
      return save();
    }
    // A cached opening snapshot from an older runtime may predate the DB migration.
    pref={...pref,...stored,detailColors:currentDetails(stored.detailColors),layout:"classic",minimize:true};
    delete pref.tabFill;
    colors();
    // Wait for the native preference before choosing a translation. A
    // stale WebView cache must not trigger a second language download.
    return pref.language !== (hasLanguage(cachedLanguage) ? cachedLanguage : "ru");
  }).catch(()=>{ /* The current session remains usable if settings cannot be read. */ })
    .finally(()=>{
      logoReady = true;
      publishIcon({preview:logoDirty});
    });
  setInterval(()=>{
    if(page==="home" && model && job?.playing && !d.hidden) detail(active());
  },30000);
  function pickLogo(hex, immediate) {
    if (pref.detailColors?.logo === hex) {
      if (immediate) flushLogo();
      return;
    }
    // The picker has already updated its swatch. Changing these three
    // independent faces doesn't need a full palette and form recalculation.
    for (const [name, value] of Object.entries(AppearanceColors.logoFaces(hex)))
      root.style.setProperty(name, value);
    customize({detailColors:{...pref.detailColors, logo:hex}}, immediate, true);
  }
  function customize(patch, immediate=false, painted=false) {
    const oldLogo = pref.detailColors?.logo;
    Object.assign(pref,patch);
    if (Object.hasOwn(patch,"detailColors")) pref.detailColors=currentDetails(patch.detailColors);
    if (oldLogo !== pref.detailColors?.logo) {
      logoDirty = true;
      if (!immediate) previewLogo();
    }
    if (!painted) colors();
    clearTimeout(pending);
    if(immediate) save(); else pending=setTimeout(save,180);
  }
  window.addEventListener("pagehide",()=>{if(pending) save();});
  d.addEventListener("visibilitychange",()=>{if(d.hidden && pending) save();});
  return {colors,render,homeVisible,setupActions,inventoryCount,refreshCounts,refreshDatapacks,customize,pickLogo,flushLogo,flushAppearance,themeFile,applyTheme,localePreference,get logoReady(){return logoReady;},get pref(){return pref;}};
})();

// WebView draws a native tooltip for any ancestor carrying title, including
// dynamically rendered options. Preserve accessible names without that popup.
(() => {
  function strip(node) {
    if (!node.hasAttribute("title")) return;
    if (node.matches("button,a,[role=button]") && !node.hasAttribute("aria-label") &&
        !node.getAttribute("aria-labelledby") && !node.textContent.trim() && node.title)
      node.setAttribute("aria-label", node.title);
    node.removeAttribute("title");
  }
  function clean(root) {
    if (root.nodeType !== Node.ELEMENT_NODE) return;
    strip(root);
    if (root.childElementCount) for (const n of root.querySelectorAll("[title]")) strip(n);
  }
  clean(document.body);
  new MutationObserver(records => {
    for (const record of records) {
      if (record.type === "attributes") strip(record.target);
      else for (const root of record.addedNodes) clean(root);
    }
  }).observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:["title"]});
})();
