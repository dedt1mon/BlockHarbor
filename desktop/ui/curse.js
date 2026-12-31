"use strict";

// The online source shares the map list, search, download queue and selected
// instance. All remote inputs are data. Only Rust can resolve files and URLs.
function CurseMaps({call,node,action,size,symbol,installed,render,here,resetScroll,onSourceChange=()=>{}}) {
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
  const thumbnails=new WeakMap(), descriptions=new WeakMap(), loading=new WeakMap();
  const slots=[], spare=[];
  let numberFormat, numberLocale;
  const lifetime=60_000, maxPages=12, maxArt=8*1024*1024;
  let version="", loader="", categorySet="";
  const activeView = (id,stamp) => remote && owner===id && here(id) && stamp===ticket
    && active()?.version===version && active()?.loader===loader;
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
    ++ticket;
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
  function search(start=0,now=false,initial=false,retry=false) {
    if (!remote || !here(owner)) return;
    const root=by("mapRows");
    clearTimeout(timer);
    const id=owner, stamp=++ticket;
    const profile=active();
    if (version!==profile.version || loader!==profile.loader) {
      clearPages();
      version=profile.version;
      loader=profile.loader;
      start=0;
      by("cfVersion").options[0].textContent="Minecraft "+version;
    }
    offset=start;
    const args={...options(),offset};
    const key=JSON.stringify([id,version,loader,args]);
    let entry=pages.get(key);
    if (entry && (retry || performance.now()-entry.time>=lifetime)) {
      forget(key);
      entry=null;
    }
    // The native service consumes thumbnail addresses once and revokes
    // them on the next search. Only complete pages can skip that search.
    if (entry && entry.page.items.every(item=>!item.hasIcon || item.icon)) {
      pages.delete(key);
      pages.set(key,entry);
      display(id,stamp,args,entry);
      return;
    }
    // Keep the last committed page at its normal height while waiting for
    // an uncached response. The ticket already invalidates old operations.
    // Inert also prevents a pointer-down in this window from reaching the
    // next generation. Do not push the scrollport down with a loading row.
    if (!root.hasAttribute("aria-busy")) {
      root.setAttribute("aria-busy","true");
      root.inert=true;
      by("cfBack").disabled=by("cfNext").disabled=true;
    }
    if (!root.firstElementChild) feedback("Загрузка…");
    else if (!by("cfFeedback").hidden) feedback();
    const load=()=>list(id,stamp,initial,args,key,entry);
    if (now) load();
    else timer=setTimeout(load,220);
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
  async function list(id,stamp,initial,args,key,previous) {
    if (!activeView(id,stamp)) return;
    try {
      const result=await call(id,"curseSearch",args);
      if (!activeView(id,stamp)) return;
      const page={...result,items:result.items.map(item=>{
        const old=item.hasIcon && previous?.page.items.find(p=>p.id===item.id && p.slug===item.slug);
        return {...item,installKey:id+"|cf:"+item.id,icon:raster(item.icon)?item.icon:old?.icon || null};
      })};
      forget(key);
      const chars=page.items.reduce((sum,item)=>sum+(item.icon?.length || 0),0);
      const entry={key,page,chars,time:performance.now(),signature:JSON.stringify(page.categories || [])};
      pages.set(key,entry);
      artSize+=chars;
      trim();
      display(id,stamp,args,entry);
    } catch (error) {
      if (!activeView(id,stamp)) return;
      forget(key);
      if (initial && explain(error)===issues.CURSE_UNAVAILABLE) {
        source(false);
        fallback();
      } else {
        slots.length=spare.length=0;
        by("mapRows").replaceChildren();
        by("cfPager").hidden=true;
        feedback(explain(error),true);
      }
    } finally {
      if (activeView(id,stamp)) finishRead(by("mapRows"));
    }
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
    const art=[];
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
      slot.detail.replaceChildren();
      slot.badge.replaceChildren();
      delete slot.badge.dataset.terrain;
      slot.install=slot.versions=slot.ops=slot.picture=null;
      spare.push(slot);
    }
    page.items.forEach((item,i)=>{
      let slot=slots[i];
      if (!slot) {
        slot=spare.pop() || createSlot();
        slots.push(slot);
        (added ||= document.createDocumentFragment()).append(slot.root);
      }
      card(slot,id,stamp,item,args.compatible,art,entry);
    });
    if (added) root.append(added);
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
    // Four in flight at most. Drop the rest as soon as a filter changes.
    async function fetchThumbnail(){
      while (art.length && activeView(id,stamp)) {
        const [project,apply]=art.shift();
        try {
          const value=await call(id,"curseIcon",{project});
          if (activeView(id,stamp)) apply(value);
        } catch { /* Keep the local terrain icon for missing artwork. */ }
      }
    }
    for (let n=0;n<4 && art.length;n++) fetchThumbnail();
  }
  // The containing badge belongs to the visible slot. Keep its layout
  // box mounted. Only the decoded image belongs to the cached project.
  function paint(badge,img) {
    if (badge.firstChild===img) return;
    if (badge.hasAttribute("data-terrain")) delete badge.dataset.terrain;
    badge.replaceChildren(img);
  }
  function image(slot,item,art,entry) {
    const {badge}=slot;
    const ready=thumbnails.get(item);
    if (ready && item.icon) {
      slot.picture=item.icon;
      return paint(badge,ready);
    }
    // Two pages can refer to the very same raster in the same slot.
    // Keep the already decoded image there instead of flashing the
    // terrain fallback while a duplicate element loads.
    if (item.icon && slot.picture===item.icon && badge.firstChild?.tagName==="IMG") {
      thumbnails.set(item,badge.firstChild);
      return;
    }
    slot.picture=null;
    if (!badge.hasAttribute("data-terrain")) {
      badge.dataset.terrain="hill";
      badge.replaceChildren(node("span"));
    }
    const generation=ticket;
    const apply = src=>{
      if (!raster(src)) return;
      if (!item.icon) setIcon(entry,item,src);
      // Clicking forward/back while a raster is being decoded only
      // updates its destination. Obsolete completions can populate the
      // original page cache but must never paint into a later visit.
      const work=loading.get(item);
      if (work) {
        work.slot=slot;
        work.generation=generation;
        return;
      }
      const current={slot,generation};
      loading.set(item,current);
      const img=node("img");
      img.alt="";
      img.onload=()=>{
        img.onload=img.onerror=null;
        loading.delete(item);
        if (src!==item.icon) return;
        thumbnails.set(item,img);
        if (current.generation!==ticket) return;
        current.slot.picture=src;
        paint(current.slot.badge,img);
      };
      img.onerror=()=>{
        img.onload=img.onerror=null;
        loading.delete(item);
        if (item.icon===src) setIcon(entry,item,null);
      };
      img.src=src;
    };
    if (item.icon) apply(item.icon);
    else if (item.hasIcon) art.push([item.id,apply]);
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
    const value=" · ↓ "+numberFormat.format(item.downloads);
    descriptions.set(item,{lang,value});
    return value;
  }
  function setText(target,value) {
    if (target.data!==value) target.data=value;
  }
  function createSlot() {
    const root=node("article","map-entry cf-project");
    const header=node("div","cf-header"), controls=node("div","map-controls");
    const detail=node("div","cf-files"), notice=node("p","cf-notice");
    detail.hidden=notice.hidden=true;
    notice.setAttribute("role","status");
    // Keep stable text nodes so the language and tooltip observers need
    // not traverse a newly inserted tree on every turn.
    const copy=node("div","map-copy"), meta=node("p");
    // The block labels use unicode-bidi:plaintext. Only the inline author
    // needs dir=auto to isolate it from the download count.
    const title=node("strong"), author=text("span","","");
    const summary=node("p","cf-summary");
    title.dataset.userText=summary.dataset.userText="";
    const count=document.createTextNode("");
    for (const label of [title,author,summary]) label.append(document.createTextNode(""));
    meta.append(author,count);
    copy.append(title,meta,summary);
    const badge=symbol({});
    header.append(badge,copy,controls);
    root.append(header,notice,detail);
    const slot={root,badge,controls,detail,notice,title,author,summary,count};
    // One listener per slot. Installation still has a fresh target for
    // every visit, so a detached target or an old gesture cannot submit.
    controls.onclick=event=>{
      const button=event.target;
      if (slot.stamp!==ticket || !root.isConnected || button.disabled ||
          (button!==slot.install && button!==slot.versions)) return;
      const ops=slot.ops ||= operations(slot,slot.id,slot.stamp,slot.project,slot.key,slot.compatible);
      if (button===slot.install) ops.download(null);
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
      const button=action("Версии",null);
      button.setAttribute("aria-expanded","false");
      const capture=()=>{
        if (slot.versions===button) slot.engaged=true;
      };
      button.onpointerdown=button.onfocus=button.onkeydown=capture;
      if (slot.versions) slot.versions.replaceWith(button);
      else slot.controls.append(button);
      slot.versions=button;
      slot.engaged=false;
    }
  }
  // Delay the file-list state, async operations and validation closures
  // until a control is used. These still capture the exact visit and card.
  function operations(slot,id,stamp,project,key,compatible) {
    const {root,notice,detail}=slot;
    function show(message) {notice.textContent=message;notice.hidden=!message;}
    const valid=()=>activeView(id,stamp) && root.isConnected;
    let filesTicket=0;
    async function files(index) {
      if (!valid() || detail.hidden) return;
      const request=++filesTicket;
      detail.replaceChildren(node("p","","Загрузка…"));
      try {
        const page=await call(id,"curseFiles",{project,offset:index,compatible});
        if (!valid() || request!==filesTicket) return;
        detail.replaceChildren();
        for (const file of page.items) {
          if (!file.compatible) continue;
          const line=node("div","cf-file");
          const info=node("div","map-copy");
          const type=["","Release","Beta","Alpha"][file.release] || "";
          info.append(text("strong","",file.name),text("p","",[type,(file.versions||[]).join(", "),size(file.size)].filter(Boolean).join(" · ")));
          line.append(info);
          if (file.allowed && file.compatible) {
            const install=action("Установить",()=>download(file),"main");
            install.disabled=writes.has(key);
            line.append(install);
          } else {
            line.append(node("small","",file.reason?explain(file.reason):"Другая версия Minecraft"));
          }
          detail.append(line);
        }
        if (!page.items.length) detail.append(node("p","",issues.CURSE_INCOMPATIBLE));
        if (index || page.more) {
          const nav=node("div","cf-navigation");
          if (index) nav.append(action("Назад",()=>files(index-20)));
          if (page.more) nav.append(action("Далее",()=>files(index+20)));
          detail.append(nav);
        }
      } catch(error) {
        if (valid() && request===filesTicket) detail.replaceChildren(node("p","",explain(error)),action("Повторить",()=>files(index)));
      }
    }
    function refresh() {
      const pending=writes.has(key);
      const row=[...by("mapRows").children].find(n=>n.dataset.project===String(project));
      if (!row || !here(id) || !remote) return;
      for (const control of row.querySelectorAll(".btn.main")) control.disabled=pending;
      const install=row.querySelector(".cf-header .btn.main");
      if (install) install.textContent=pending?"Загрузка…":"Установить";
    }
    async function download(file) {
      if (!valid() || writes.has(key)) return;
      writes.add(key);
      show("");
      refresh();
      try {
        const result=await queueAddon(id,["worldMap","curse",project],async()=>{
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
          if (response?.folder) await installed(id,response);
          return response;
        });
        if (valid() && result?.folder) show("Карта установлена");
      } catch(error) {
        if (valid()) show(explain(error));
      } finally {
        writes.delete(key);
        refresh();
      }
    }
    return {download,toggle(versions) {
      if (!valid()) return;
      detail.hidden=!detail.hidden;
      versions.setAttribute("aria-expanded",String(!detail.hidden));
      if (!detail.hidden) files(0);
      else ++filesTicket;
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
    if (item.allowed) {
      const pending=writes.size && writes.has(slot.key);
      const install=pending ? action("Загрузка…",null,"main") : prototype.cloneNode(true);
      if (pending) install.disabled=true;
      if (slot.install) slot.install.replaceWith(install);
      else slot.controls.append(install);
      slot.install=install;
    } else {
      slot.install?.remove();
      slot.install=null;
    }
  }
  function card(slot,id,stamp,item,compatible,art,entry) {
    const {root,badge,detail,notice}=slot;
    if (detail.firstChild) detail.replaceChildren();
    if (!detail.hidden) detail.hidden=true;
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
    setText(slot.summary.firstChild,item.summary || "");
    if (slot.summary.hidden===!!item.summary) slot.summary.hidden=!item.summary;
    image(slot,item,art,entry);
  }
  function connect() {
    by("mapCurse").onclick=()=>{
      if (!here(owner)) return;
      if (remote) source(false);
      else enter(owner);
    };
    by("cfRetry").onclick=()=>{
      if (!here(owner)) return;
      if (remote) search(offset,true,false,true);
      else enter(owner);
    };
    for(const id of ["cfCategory","cfVersion","cfOrder"]) by(id).onchange=()=>search(0,true);
    for (const [name,delta] of [["cfNext",20],["cfBack",-20]]) by(name).onclick=()=>{
      if (!remote || by(name).disabled) return;
      search(Math.max(0,offset+delta),true);
    };
  }
  return {enter,close,connect,search,interact,visible:()=>remote};
}
