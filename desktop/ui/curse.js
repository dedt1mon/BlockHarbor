"use strict";

// The online source shares the map list, search, download queue and selected
// instance. All remote inputs are data. Only Rust can resolve files and URLs.
function CurseMaps({call,node,action,size,symbol,installed,hasMap,render,here,resetScroll,onSourceChange=()=>{}}) {
  const by = id => document.getElementById(id);
  const tr = value => window.BlockHarborLanguage?.text(value) || value;
  const issues = {
    CURSE_SELECT_FILE:"Открой «Версии» и выбери файл вручную.",
    CURSE_LIMIT:"Слишком много запросов. Повтори чуть позже.",
    CURSE_UNAVAILABLE:"Каталог CurseForge сейчас недоступен.",
    CURSE_RESTRICTED:"Автор ограничил загрузку через лаунчеры.",
    CURSE_INCOMPATIBLE:"Для этой версии Minecraft нет подходящего файла.",
    CURSE_INTEGRITY:"Не удалось проверить целостность карты.",
    CURSE_INVALID:"Этот файл не подходит для установки карты.",
    CURSE_TOO_LARGE:"Карта превышает лимит 2 ГиБ."
  };
  const explain = error => issues[error?.message || error] || issues.CURSE_UNAVAILABLE;
  const text = (tag,css,value) => {
    const el=node(tag,css,value);
    el.dataset.userText="";
    el.dir="auto";
    return el;
  };
  let owner=null, remote=false, route=0, ticket=0, timer=0, offset=0;
  const writes = new Set();
  // A visit owns search data, text labels and raster thumbnails. File and
  // install requests are checked again in Rust.
  const pages=new Map();
  let artSize=0;
  // Keep only the active list in the document. The weak caches share the
  // lifetime of an individual result, never key an image by its row number.
  const thumbnails=new WeakMap(), descriptions=new WeakMap();
  const slots=[], spare=[];
  let numberFormat, numberLocale;
  const lifetime=60_000, maxPages=12, maxArt=8*1024*1024;
  let version="", loader="", categorySet="";
  const activeView = (id,stamp) => remote && owner===id && here(id) && stamp===ticket
    && active()?.version===version && active()?.loader===loader && lang===document.documentElement.lang;
  const raster=src=>typeof src==="string" && /^data:image\/(?:png|jpeg|webp|gif);base64,/.test(src);
  // Maintain the bounded cache incrementally. Counting every thumbnail on
  // every icon reply repeatedly walks up to twelve complete pages.
  function clearPages() {
    pages.clear();
    artSize=0;
  }
  function forget(key) {
    const entry=pages.get(key);
    if (!entry) return;
    artSize-=entry.chars;
    pages.delete(key);
  }
  function trim() {
    while (pages.size>maxPages || artSize>maxArt) forget(pages.keys().next().value);
  }
  function setIcon(entry,item,src) {
    const delta=(src?.length || 0)-(item.icon?.length || 0);
    item.icon=src;
    // A reply for a just-evicted page can still be visible. It must not
    // count against the next page that happens to use the same key.
    if (pages.get(entry.key)!==entry) return;
    entry.chars+=delta;
    artSize+=delta;
    trim();
  }
  const options = () => ({
    query:by("mapSearch").value.trim(), category:Number(by("cfCategory").value),
    compatible:true, sort:Number(by("cfOrder").value)
  });
  function feedback(msg="",again=false) {
    by("cfFeedback").hidden=!msg;
    by("cfFeedback").querySelector("span").textContent=msg;
    by("cfRetry").hidden=!again;
  }
  function finishRead(root) {
    if (!root.hasAttribute("aria-busy")) return;
    root.removeAttribute("aria-busy");
    root.inert=false;
  }
  function reset() {
    InlineVersions.close(false,by("mapRows"));
    ++ticket;
    stopWarm();
    shown=null;
    currentScope="";
    clearTimeout(timer);
    slots.length=spare.length=0;
    by("cfPager").hidden=true;
    finishRead(by("mapRows"));
    feedback();
  }
  function close() {
    ++route;
    version=loader="";
    clearPages();
    categorySet="";
    owner=null;
    remote=false;
    reset();
    by("cfFilters").hidden=true;
    by("mapCurse").textContent="CurseForge";
    by("cfOrder").value="1";
    const category=by("cfCategory");
    category.replaceChildren(category.options[0]);
    category.value="0";
    by("mapCurse").disabled=false;
    by("cfVersion").value="current";
  }
  function source(next,initial=false) {
    reset();
    clearPages();
    onSourceChange();
    remote=next;
    by("cfFilters").hidden=!remote;
    by("mapFilter").hidden=remote;
    by("mapCurse").textContent=remote?"Подборка":"CurseForge";
    if (remote) {
      by("mapStatus").hidden=true;
      by("mapUndo").hidden=true;
      search(0,true,initial);
    } else render();
  }
  function fallback() {
    feedback("Каталог CurseForge недоступен. Показана встроенная подборка.",true);
  }
  // Keep the local shelf usable during the readiness check. Never replace
  // it after the user started filtering or installing a featured map.
  function interact() {
    if (remote) return;
    ++route;
    by("mapCurse").disabled=false;
    feedback();
  }
  async function enter(id) {
    owner=id;
    const visit=++route;
    const current=()=>visit===route && here(id);
    by("mapCurse").disabled=true;
    feedback();
    let ready=false;
    try {
      const result=await call(id,"curseAccess");
      ready=result?.configured===true;
    } catch { /* The bundled collection is already visible. */ }
    if (!current()) return;
    by("mapCurse").disabled=false;
    if (ready) source(true,true);
    else fallback();
  }
  // The native service has one search token. Starting another search also
  // cancels its icon and file requests. Promote a requested warm page in
  // place, and never start a speculative turn while a file list is reading.
  const hidden=()=>window.LauncherActivity?.hidden ?? document.hidden;
  let shown=null, lane=null, warmTimer=0, fileReads=0, retryAt=0, blockedUntil=0;
  let currentScope="", lang="", network=0, queued=null;
  const keyOf=(scope,start)=>JSON.stringify([scope,start]);
  const selected=task=>task===lane && task.scope===currentScope &&
    activeView(task.id,ticket);
  function lookup(key) {
    const entry=pages.get(key);
    if (entry && performance.now()-entry.time>=lifetime) forget(key);
    else return entry;
  }
  function limited(error) {
    if ((error?.message || error)==="CURSE_LIMIT") {
      blockedUntil=performance.now()+60000;
      clearTimeout(warmTimer);
    }
  }
  function stopWarm() {
    clearTimeout(warmTimer);
    // A superseding native search expires all outstanding thumbnail handles.
    // Keep the displayed object alive but don't pin it as a prepared page
    // for the return trip if navigation interrupted the cover batch.
    if (lane?.entry && pages.get(lane.key)===lane.entry) forget(lane.key);
    lane=null;
    queue.length=0;
    queued?.();
  }
  function activity() {
    clearTimeout(warmTimer);
    if (!shown || hidden() || fileReads || lane || !activeView(shown.id,shown.stamp) ||
        performance.now()<blockedUntil) return;
    const view=shown;
    warmTimer=setTimeout(()=>{
      if (view!==shown || hidden() || fileReads || lane || !activeView(view.id,view.stamp)) return;
      const {id,scope,args,entry}=view;
      const total=Math.min(10000,entry.page.total);
      for (const delta of [20,-20,40]) {
        const start=args.offset+delta;
        if (start<0 || start>=total || (delta>0 && !entry.page.more)) continue;
        const key=keyOf(scope,start);
        if (view.attempts.has(key)) continue;
        view.attempts.add(key);
        const ready=lookup(key);
        if (ready) {
          warmCopy(ready,scope);
          continue;
        }
        // One page per turn with an idle gap. A failure stops speculation
        // until a later visit. The visible page remains fully usable.
        request(id,{...args,offset:start},scope,key).catch(()=>{});
        return;
      }
    },120);
  }
  function language() {
    if (remote && lang!==document.documentElement.lang) search(offset,true);
  }
  function warmCopy(entry,scope) {
    if (entry.warmed===ticket) return;
    entry.warmed=ticket;
    CatalogCopy.warm?.(entry.page.items,{kind:"map"},()=>scope===currentScope &&
      pages.get(entry.key)===entry && remote && here(owner) && !hidden() &&
      lang===document.documentElement.lang && Math.abs(entry.page.offset-offset)<=40);
  }
  function search(start=0,now=false,initial=false,retry=false) {
    if (!remote || !here(owner)) return;
    const root=by("mapRows");
    clearTimeout(timer);
    clearTimeout(warmTimer);
    InlineVersions.close(false,root);
    const id=owner, stamp=++ticket;
    const profile=active();
    if (version!==profile.version || loader!==profile.loader) {
      clearPages();
      version=profile.version;
      loader=profile.loader;
      start=0;
      by("cfVersion").options[0].textContent="Minecraft "+version;
    }
    offset=retryAt=start;
    lang=document.documentElement.lang;
    const filters=options();
    const scope=JSON.stringify([id,version,loader,lang,filters]);
    if (currentScope!==scope) {
      stopWarm();
      currentScope=scope;
      shown=null;
    }
    const args={...filters,offset}, key=keyOf(scope,start);
    const entry=lookup(key);
    if (entry && !retry) {
      pages.delete(key);
      pages.set(key,entry);
      display(id,stamp,args,entry);
      return;
    }
    if (!root.hasAttribute("aria-busy")) {
      root.setAttribute("aria-busy","true");
      root.inert=true;
      by("cfBack").disabled=by("cfNext").disabled=true;
    }
    if (!root.firstElementChild) feedback("Загрузка…");
    else if (!by("cfFeedback").hidden) feedback();
    const load=async()=>{
      if (!activeView(id,stamp)) return;
      try {
        const result=await request(id,args,scope,key);
        if (activeView(id,stamp)) display(id,stamp,args,result);
      } catch(error) {
        if (!activeView(id,stamp)) return;
        if (initial && explain(error)===issues.CURSE_UNAVAILABLE) {
          source(false);
          fallback();
        } else {
          // A failed turn restores the last confirmed page. Never reuse a
          // result for different filters or a different instance.
          if (shown?.scope===scope) {
            offset=shown.args.offset;
            display(id,stamp,shown.args,shown.entry);
            clearTimeout(warmTimer);
          } else {
            slots.length=spare.length=0;
            root.replaceChildren();
            by("cfPager").hidden=true;
          }
          feedback(explain(error),true);
        }
      } finally {
        if (activeView(id,stamp)) finishRead(root);
      }
    };
    if (now) load();
    else timer=setTimeout(load,220);
  }
  function request(id,args,scope,key) {
    if (lane?.key===key) return lane.promise;
    if (performance.now()<blockedUntil) return Promise.reject("CURSE_LIMIT");
    if (lane) stopWarm();
    const task=lane={id,key,scope};
    task.promise=readPage(task,args);
    return task.promise;
  }
  async function readPage(task,args) {
    const {id,key,scope}=task;
    let entry;
    try {
      // At most two outstanding IPC calls during rapid edits. New native
      // searches supersede the old one. Keep just the latest queued intent.
      if (network>=2) await new Promise(resolve=>{queued?.();queued=resolve;});
      if (!selected(task)) throw "CURSE_UNAVAILABLE";
      if (performance.now()<blockedUntil) throw "CURSE_LIMIT";
      let result;
      network++;
      try { result=await call(id,"curseSearch",args); }
      finally {
        network--;
        const resume=queued;
        queued=null;
        resume?.();
      }
      if (!selected(task) || (result.offset!=null && result.offset!==args.offset))
        throw "CURSE_UNAVAILABLE";
      const page={...result,offset:args.offset,items:result.items.map(item=>({
        ...item,installKey:id+"|cf:"+item.id,icon:raster(item.icon)?item.icon:null
      }))};
      forget(key);
      const chars=page.items.reduce((sum,item)=>sum+(item.icon?.length || 0),0);
      entry={key,page,chars,time:performance.now(),signature:JSON.stringify(page.categories || [])};
      pages.set(key,entry);
      artSize+=chars;
      trim();
      if (args.offset!==offset) warmCopy(entry,scope);
      return entry;
    } catch(error) {
      if (selected(task)) {
        limited(error);
        lane=null;
      }
      throw error;
    } finally {
      // The full set of records is available now. Cover downloads do not
      // gate the text, page number, controls or explicit installation.
      if (entry) prepareArt(task,entry);
    }
  }
  let images=0;
  const queue=[];
  function prepareArt(task,entry) {
    task.entry=entry;
    const art=entry.page.items.filter(item=>item.hasIcon || item.icon);
    let left=art.length;
    const finish=()=>{
      if (task!==lane) return;
      lane=null;
      activity();
    };
    if (!left) { finish();return; }
    for (const item of art) queue.push({task,entry,item,done(){if (!--left) finish();}});
    drainArt();
  }
  function drainArt() {
    while (images<4 && queue.length) {
      const job=queue.shift();
      if (!selected(job.task)) { job.done();continue; }
      images++;
      loadArt(job).catch(error=>{if (selected(job.task)) limited(error);})
        .finally(()=>{images--;job.done();drainArt();});
    }
  }
  async function loadArt({task,entry,item}) {
    if (!item.icon && performance.now()<blockedUntil) return;
    const src=item.icon || await call(task.id,"curseIcon",{project:item.id});
    if (!selected(task) || !raster(src)) return;
    const img=node("img");
    img.alt="";
    img.src=src;
    await img.decode();
    if (!selected(task)) return;
    if (!item.icon) setIcon(entry,item,src);
    thumbnails.set(item,img);
    if (shown?.entry!==entry || !activeView(shown.id,shown.stamp)) return;
    const slot=slots[entry.page.items.indexOf(item)];
    if (slot?.project===item.id) image(slot,item);
  }

  function categories(rows,signature) {
    if (!rows?.length) return;
    if (signature===categorySet) return;
    categorySet=signature;
    const field=by("cfCategory"), selected=field.value;
    const top=field.options[0];
    field.replaceChildren(top,...rows.map(c=>{
      const option=text("option","",c.name);
      option.value=String(c.id);
      return option;
    }));
    field.value=[...field.options].some(o=>o.value===selected)?selected:"0";
  }
  function display(id,stamp,args,entry) {
    const root=by("mapRows"), {page}=entry;
    // Returning to the top while the old page is still visible would
    // flash the old first row during the wait. Reset at commit, before
    // modifying layout, for both uncached results and immediate hits.
    resetScroll(root);
    finishRead(root);
    // The initial access probe may have left the local shelf on screen.
    // Replace it in the same task that binds the first remote page.
    if (!slots.length && root.firstChild) root.replaceChildren();
    categories(page.categories,entry.signature);
    shown={id,stamp,args,entry,scope:currentScope,attempts:new Set()};
    // Consecutive cache hits do not touch the scroll container, toggle
    // the pager or rebuild the entire tree. A short last page has no
    // hidden, focusable or stale surplus controls.
    let added;
    // Only keep the inert row structure between the short final page and
    // the preceding full page. Drop per-visit actions and large artwork so
    // an old gesture or a detached button cannot target a different map.
    while (slots.length>page.items.length) {
      const slot=slots.pop();
      slot.root.remove();
      slot.controls.replaceChildren();
      InlineVersions.reset(slot.root);
      slot.badge.replaceChildren();
      delete slot.badge.dataset.terrain;
      slot.install=slot.versions=slot.ops=null;
      spare.push(slot);
    }
    page.items.forEach((item,i)=>{
      let slot=slots[i];
      if (!slot) {
        slot=spare.pop() || createSlot();
        slots.push(slot);
        (added ||= document.createDocumentFragment()).append(slot.root);
      }
      card(slot,id,stamp,item,args.compatible);
    });
    if (added) root.append(added);
    refreshTracked();
    if (!page.items.length || (page.limited && !page.more) || !by("cfFeedback").hidden)
      feedback(!page.items.length?"Ничего не найдено.":page.limited&&!page.more?
        "Для остальных карт уточни запрос или категорию.":"");
    const pager=by("cfPager"), back=by("cfBack"), next=by("cfNext");
    const hide=!offset && !page.more;
    if (pager.hidden!==hide) pager.hidden=hide;
    const label=by("cfPage"), range=(offset/20+1)+" / "+Math.max(1,Math.ceil(Math.min(page.total,10000)/20));
    if (label.firstChild) setText(label.firstChild,range);
    else label.textContent=range;
    if (back.disabled!==(offset===0)) back.disabled=offset===0;
    if (next.disabled!==!page.more) next.disabled=!page.more;
    activity();
  }
  // The containing badge belongs to the visible slot. Keep its layout
  // box mounted. Only the decoded image belongs to the cached project.
  function paint(badge,img) {
    if (badge.firstChild===img) return;
    if (badge.hasAttribute("data-terrain")) delete badge.dataset.terrain;
    badge.replaceChildren(img);
  }
  function image(slot,item) {
    const {badge}=slot;
    const ready=thumbnails.get(item);
    if (ready) paint(badge,ready);
    else if (!badge.hasAttribute("data-terrain")) {
      badge.dataset.terrain="hill";
      badge.replaceChildren(node("span"));
    }
  }
  function downloadCount(item) {
    if (!Number.isFinite(item.downloads)) return "";
    const lang=document.documentElement.lang;
    const cached=descriptions.get(item);
    if (cached?.lang===lang) return cached.value;
    if (lang!==numberLocale) {
      numberFormat=new Intl.NumberFormat(lang || undefined);
      numberLocale=lang;
    }
    const value=numberFormat.format(item.downloads);
    descriptions.set(item,{lang,value});
    return value;
  }
  function setText(target,value) {
    if (target.data!==value) target.data=value;
  }
  function createSlot() {
    const root=node("article","map-entry cf-project");
    const header=node("div","cf-header"), controls=node("div","map-controls mod-options");
    const rail=node("div","version-slot"), body=node("div","version-summary");
    const notice=node("p","cf-notice");
    notice.hidden=true;
    notice.setAttribute("role","status");
    // Keep stable text nodes so the language and tooltip observers need
    // not traverse a newly inserted tree on every turn.
    const copy=node("div","map-copy"), downloads=node("span");
    // The block labels use unicode-bidi:plaintext. Only the inline author
    // needs dir=auto to isolate it from the download count.
    const title=node("strong"), author=text("span","","");
    const summary=node("p","cf-summary");
    title.dataset.userText=summary.dataset.userText="";
    const count=document.createTextNode("");
    for (const label of [title,author,summary]) label.append(document.createTextNode(""));
    downloads.append(Authors.glyph("download"),count);
    body.append(summary);
    rail.append(body);
    copy.append(Authors.addonHeading(title,author,downloads),rail);
    const badge=symbol({});
    header.append(badge,copy,controls);
    root.append(header,notice);
    const slot={root,badge,controls,rail,notice,title,author,summary,count,downloads};
    // One listener per slot. Installation still has a fresh target for
    // every visit, so a detached target or an old gesture cannot submit.
    controls.onclick=event=>{
      const button=event.target.closest("button");
      if (slot.stamp!==ticket || !root.isConnected || !button || button.disabled ||
          (button!==slot.install && button!==slot.versions)) return;
      const ops=slot.ops ||= operations(slot,slot.id,slot.stamp,slot.project,slot.key,slot.compatible);
      if (button===slot.install) ops.download();
      else {
        slot.engaged=true;
        ops.toggle(button);
      }
    };
    return slot;
  }
  // Keep an untouched disclosure button in its original layout box. As
  // soon as a gesture starts, bind that control permanently to this
  // generation. Key-up, pointer-up and late clicks must not open another
  // map's versions, even after a back/forward round trip.
  function disclosure(slot) {
    if (!slot.versions || slot.engaged) {
      const button=node("button","linkbtn");
      button.type="button";
      button.dataset.versions="";
      button.append(Authors.glyph("down"));
      button.setAttribute("aria-expanded","false");
      const capture=()=>{
        if (slot.versions===button) slot.engaged=true;
      };
      button.onpointerdown=button.onfocus=capture;
      button.onkeydown=event=>{
        capture();
        if (event.key==="ArrowDown" || event.key==="ArrowUp") {
          event.preventDefault();
          button.click();
        }
      };
      if (slot.versions) slot.versions.replaceWith(button);
      else slot.controls.append(button);
      slot.versions=button;
      slot.engaged=false;
    }
  }
  // Delay the file-list state, async operations and validation closures
  // until a control is used. These still capture the exact visit and card.
  // Resolve only maps with previous receipts. Never queue a file-list read
  // for every search result or use a project ID as an installed file ID.
  const checks=new Set();
  let checking=0;
  function advance() {
    while (checking<2 && checks.size) {
      const job=checks.values().next().value;
      checks.delete(job);
      checking++;
      job().finally(()=>{checking--;advance();});
    }
  }
  function refreshTracked() {
    for (const slot of slots) {
      if (!slot.install || !(slot.ops || hasMap(slot.project) || writes.has(slot.key))) continue;
      const ops=slot.ops ||= operations(slot,slot.id,slot.stamp,slot.project,slot.key,slot.compatible);
      ops.refresh();
    }
  }
  function operations(slot,id,stamp,project,key,compatible) {
    const {root,notice}=slot;
    function show(message) {notice.textContent=message;notice.hidden=!message;}
    const valid=()=>activeView(id,stamp) && root.isConnected && slot.stamp===stamp;
    let selected=null, recommended=null, resolving=false, attempted=false, offset=0;
    async function read(index) {
      fileReads++;
      clearTimeout(warmTimer);
      try {
        if (performance.now()<blockedUntil) throw "CURSE_LIMIT";
        const page=await call(id,"curseFiles",{project,offset:index,compatible});
        if (!valid()) return [];
        const rows=[], seen=new Set();
        if (index) rows.push({id:"prev",name:tr("Назад"),page:index-20});
        for (const file of page.items) {
          if (!file.allowed || !file.compatible || !file.versions?.includes(version) ||
              !Number.isSafeInteger(file.id) || file.id<=0 || seen.has(file.id)) continue;
          seen.add(file.id);
          const name=file.name || String(file.id);
          const channel=["","release","beta","alpha"][file.release];
          if (!channel) continue;
          const tag=tr(["","Релиз","Бета","Альфа"][file.release]);
          rows.push({id:String(file.id),name,tag,file,channel,
            note:[name,version,size(file.size)].join(" · ")});
        }
        if (!index) {
          recommended=[1,2,3].map(type=>rows.find(row=>row.file?.release===type)).find(Boolean)?.file;
          attempted=true;
          refresh();
        }
        if (page.more) rows.push({id:"next",name:tr("Далее"),page:index+20});
        return rows;
      } catch(error) {
        limited(error);
        return [{id:"retry",name:tr("Повторить"),tag:tr(explain(error)),note:tr(explain(error)),page:index}];
      } finally { fileReads--;activity(); }
    }
    function refresh() {
      if (!valid() || !slot.install || slot.project!==project) return;
      const pending=writes.has(key);
      if (!pending && !selected && !attempted && !resolving && hasMap(project)) {
        resolving=true;
        checks.add(async()=>{
          try { if (valid() && !selected && !attempted) await read(0); }
          finally { resolving=false; attempted=true; refresh(); }
        });
        advance();
      }
      const file=selected?.file || recommended;
      Authors.installLabel(slot.install,file && hasMap(project,file.id),pending || (!selected && resolving),
        pending ? "Загрузка…" : "Установить");
    }
    async function download() {
      if (!valid() || writes.has(key) || !slot.install || slot.install.disabled) return;
      const file=selected?.file || recommended;
      if (file && hasMap(project,file.id)) return refresh();
      writes.add(key);
      show("");
      refresh();
      try {
        await queueAddon(id,["worldMap","curse",project],async()=>{
          // The explicit install captures the original build. A subsequent
          // search cannot retarget it. Native code revalidates the pair.
          const response=await foreground("worlds",id,"Скачиваем карту",async()=>{
            try {
              return await call(id,"installCurse",{project,file:file?.id || 0});
            } catch(error) {
              const reason=error?.message || error;
              const message=issues[reason] || String(reason);
              if (valid()) show(message);
              throw tr(message);
            }
          });
          if (response?.folder) {
            const fileId=response.curseFile || file?.id;
            if (fileId && !file) { recommended={id:fileId}; attempted=true; }
            await installed(id,fileId ? {...response,curseFile:fileId,curseProject:project} : response);
          }
          return response;
        });
      } catch(error) {
        if (valid()) show(explain(error));
      } finally {
        writes.delete(key);
        refreshTracked();
      }
    }
    return {download,refresh,toggle(versions) {
      if (!slot.install || !valid()) return;
      InlineVersions.files(versions,slot.controls,{
        read,valid,selected,offset,
        choose(item,at) {
          selected=item;
          offset=at;
          refresh();
          root.dataset.picked=item.id;
          versions.setAttribute("aria-label",tr("Версии")+" · "+item.name+" · "+item.tag);
        }
      });
    }};
  }
  // Avoid constructing a class list, text node and several closures per
  // card on the hot path. The locale observer translates each new button.
  const prototype=action("Установить",null,"main");
  function bindControls(slot,id,stamp,item,compatible) {
    slot.id=id;
    slot.stamp=stamp;
    slot.project=item.id;
    slot.key=item.installKey;
    slot.compatible=compatible;
    slot.ops=null;
    disclosure(slot);
    slot.versions.disabled=!item.allowed;
    slot.versions.setAttribute("aria-label",tr("Версии")+" · "+item.project);
    if (item.allowed) {
      const pending=writes.size && writes.has(slot.key);
      const install=pending ? action("Загрузка…",null,"main") : prototype.cloneNode(true);
      if (pending) install.disabled=true;
      if (slot.install) slot.install.replaceWith(install);
      else slot.controls.insertBefore(install,slot.versions);
      slot.install=install;
    } else {
      slot.install?.remove();
      slot.install=null;
    }
  }
  function card(slot,id,stamp,item,compatible) {
    const {root,badge,notice}=slot;
    if (root.hasAttribute("data-picked")) {
      InlineVersions.reset(root);
      delete root.dataset.picked;
    }
    if (item.allowed) {
      if (!notice.hidden) notice.hidden=true;
      if (notice.firstChild) notice.replaceChildren();
    } else {
      // Even consecutive restricted cards must not inherit an earlier
      // file-specific notice or translated error from the prior project.
      notice.textContent=issues.CURSE_RESTRICTED;
      notice.hidden=false;
    }
    bindControls(slot,id,stamp,item,compatible);
    root.dataset.project=String(item.id);
    setText(slot.title.firstChild,item.project || "");
    setText(slot.author.firstChild,item.author || "CurseForge");
    setText(slot.count,downloadCount(item));
    if (slot.downloads.hidden===!!slot.count.data) slot.downloads.hidden=!slot.count.data;
    CatalogCopy.bind(slot.summary,item,{kind:"map"});
    image(slot,item);
  }
  function connect() {
    by("mapCurse").onclick=()=>{
      if (!here(owner)) return;
      if (remote) source(false);
      else enter(owner);
    };
    by("cfRetry").onclick=()=>{
      if (!here(owner)) return;
      if (remote) search(retryAt,true,false,true);
      else enter(owner);
    };
    for(const id of ["cfCategory","cfVersion","cfOrder"]) by(id).onchange=()=>search(0,true);
    for (const [name,delta] of [["cfNext",20],["cfBack",-20]]) by(name).onclick=()=>{
      if (!remote || by(name).disabled) return;
      search(Math.max(0,offset+delta),true);
    };
  }
  return {enter,close,connect,search,interact,activity,language,refresh:refreshTracked,visible:()=>remote};
}
