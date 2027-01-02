"use strict";

// Rust filters a reviewed local registry before handing over version IDs.
// Never infer a download from a project name or a repository URL in the DOM.
const Authors = (() => {
  // Loading ICU tables on the first catalog is cheaper than constructing
  // duplicate formatters for every hidden tab during startup.
  function numbers(options) {
    let formatter;
    return {format(value) {
      formatter ??= new Intl.NumberFormat("ru-RU",options);
      return formatter.format(value);
    }};
  }
  const count = numbers(), short = numbers({maximumFractionDigits:1});
  // Parse the small static SVGs shared by catalog rows once. Project or
  // publisher content never goes through this markup path.
  const glyphs = new Map();
  function glyph(name) {
    if (!glyphs.has(name)) {
      const node=document.createElement("template");
      node.innerHTML=ic(name);
      glyphs.set(name,node.content);
    }
    return glyphs.get(name).cloneNode(true);
  }
  // Reuse only detached, inert metadata. Controls, version pickers, artwork
  // and callbacks always belong to a single query and profile.
  const captions = new WeakMap(), spare={list:[], visual:[], pack:[]};
  // Reused across all five addon catalogues. The map registry has no
  // download totals, so omit that field unless the source supplies one.
  function addonHeading(title,author,downloads) {
    const line=document.createElement("div"), byline=document.createElement("div");
    line.className="addon-heading-line";
    byline.className="addon-byline";
    title.translate=author.translate=false;
    byline.append(author);
    if (downloads) byline.append(downloads);
    line.append(title,byline);
    return line;
  }
  function makeCaption(style) {
    const el = name => document.createElement(name);
    const root=el("div"), title=el("h3"), author=el(style==="list"?"span":"small");
    const description=el("p"), downloads=el("span"), number=document.createTextNode("");
    downloads.append(glyph("download"),number);
    const slot=el("div"), summary=el("div");
    slot.className="version-slot";
    summary.className="version-summary";
    slot.append(summary);
    summary.append(description);
    if (style==="pack") root.append(title,author,downloads);
    else {
      if (style==="list") root.className="mod-info";
      if (style==="visual") downloads.append(el("b"));
      root.append(addonHeading(title,author,downloads),slot);
    }
    return {style,root,title,author,description,slot,number};
  }
  function caption(row,hit,style="list") {
    const fields=spare[style].pop() || makeCaption(style);
    fields.title.textContent=hit.title || "";
    fields.author.textContent=hit.author || "";
    fields.title.translate=fields.author.translate=false;
    fields.number.data=count.format(hit.downloads);
    captions.set(row,fields);
    return fields;
  }
  let dates;
  function date(value) {
    const instant = new Date(value);
    if (Number.isNaN(instant.getTime())) return "";
    dates ??= new Intl.DateTimeFormat("ru-RU");
    return dates.format(instant);
  }
  function summary(page, empty) {
    if (!page.hits.length) return empty;
    return page.partial || page.offline ? "Сохранённые результаты" : "";
  }

  // A short-lived, bounded presentation cache. The Rust operation always
  // revalidates the selected ID, artifact and profile before an install.
  const recent = new Map(), releases = new Map(), unavailable = new Map();
  const releaseKey=(scope,id)=>JSON.stringify([address(scope,defaults).fields,id]);
  // Compact Rust labels are already filtered. Rich publisher / cached
  // records must match BOTH fields on a single release, never across IDs.
  function modRows(scope, rows) {
    if (scope[0]!=="mods" || !Array.isArray(rows)) return rows;
    const matches=v=>v?.id && (v.games==null || (Array.isArray(v.games) && v.games.includes(scope[3])))
      && (v.loaders==null || (Array.isArray(v.loaders) && v.loaders.includes(scope[2])));
    return rows.every(matches) ? rows : rows.filter(matches);
  }
  function modResult(scope, value) {
    if (!value || scope[0]!=="mods") return value;
    if (Array.isArray(value)) return modRows(scope,value);
    const versions=modRows(scope,value.versions);
    if (versions===value.versions) return value;
    return {...value,versions};
  }
  function modPage(scope,value) {
    const hits=[];
    for (let hit of value.hits) {
      const pinned=modRows(scope,hit.publisher?.versions);
      if (pinned!==hit.publisher?.versions) hit={...hit,publisher:{...hit.publisher,versions:pinned}};
      if (unavailable.size && lookup(unavailable,releaseKey(scope,hit.id),300000))
        hit={...hit,githubOnly:true};
      if (!hit.githubOnly || pinned?.length) hits.push(hit);
    }
    return {...value,hits};
  }
  function store(map, key, value, limit) {
    map.delete(key);
    map.set(key, {time: performance.now(), value});
    if (map.size > limit) map.delete(map.keys().next().value);
  }
  function lookup(map, key, ttl=45000) {
    const row = map.get(key);
    if (row && performance.now() - row.time < ttl) {
      // Retain a revisited page without extending its freshness window.
      map.delete(key);
      map.set(key,row);
      return row.value;
    }
    map.delete(key);
  }
  // Keep the full navigation context in memory only. Neither the profile key
  // nor the UI language is part of the public search request. Artwork bytes
  // and translations are shared only by asset ID and exact source text.
  const language=()=>document.documentElement?.lang || "ru";
  function context(scope) {
    const current=typeof active==="function" ? active() : null;
    const id=scope[0]==="pack" ? current?.id : scope[scope[0]==="visual" ? 2 : 1];
    return [id || "",current?.version || "",current?.loader || "",language()];
  }
  // Offline reads can contain only the subset whose exact file compatibility
  // is provable locally. Such a shelf can have partial=false and three hits.
  // A short *live* page, on the other hand, can be complete and is valid.
  const complete=value=>Array.isArray(value?.hits) && !value.offline && !value.partial && !value.preview;
  const warmingPages = new Map(), shelves = new Map(), shelfReads = new Map();
  const bundledImages = new WeakSet();
  const defaults = {query:"",sort:"relevance",category:"",offset:0};
  function needsImages(value) {
    return value?.hits.some(hit=>{
      if (!hit.iconAsset) return false;
      const key=hit.id+"/"+hit.iconAsset;
      return !images.has(key) && (bundledImages.has(hit) || evicted.has(key));
    });
  }
  function cachedPage(key, pages=recent) {
    const value=lookup(pages,key,300000);
    // A thumbnail evicted by the byte budget can be restored by one
    // SQLite page read instead of a separate IPC round trip per project.
    if (needsImages(value)) return;
    return value;
  }
  function address(scope, args) {
    const [group, type] = scope;
    const fields = group === "pack" ? {game:type.game, loader:type.loader, kind:"modpack"}
      : {game:scope.at(-1), loader:group === "mods" ? scope[2] : "",
        kind:group === "mods" ? "mod" : group === "datapacks" ? "datapack"
          : type === "resource" ? "resourcepack" : "shader"};
    const {query="",sort="relevance",category="",offset=0} = args;
    if (offset || query || category || sort!=="relevance") fields.page={query,sort,category,offset};
    return {key:JSON.stringify([context(scope),fields]),fields};
  }
  // Both the disk-only and refreshed pages may contain a bounded set of
  // thumbnails. Extract them once, never duplicate them in page history.
  function unpack(value,key,retained) {
    // Keep pixels for distant pages encoded. Rapid filter changes and long
    // scrolls must not compete with hundreds of abandoned Image.decode jobs.
    const focused=!key || visible?.key===key;
    const adjacent=visible?.neighbors.get(key)<=-76;
    const idle=wanted.has(key) && !visible;
    for (const [rank,hit] of (value?.hits || []).entries()) {
      if (hit.retainedIcon) {
        // Keep the exact bytes alive even if a racing preload evicted them.
        const src=retained?.get(hit.id+"/"+hit.iconAsset);
        delete hit.retainedIcon;
        if (src) {
          remember(hit.id,hit.iconAsset,src);
          bundledImages.add(hit);
          continue;
        }
      }
      const src = hit.cachedIcon;
      if (!src) continue;
      delete hit.cachedIcon;
      if (hit.iconAsset && valid(src)) {
        remember(hit.id,hit.iconAsset,src);
        bundledImages.add(hit);
        // Decode compact cache hits ahead of navigation, not just built-in
        // thumbnails. Limit speculative decoding of large files to one viewport.
        if (!focused && ((idle && rank<5) || (adjacent && src.length<32000))) decode(src);
      }
    }
    return value;
  }
  let recentCovers=[];
  function readShelf({key,fields}) {
    const saved = cachedPage(key,shelves);
    if (saved) return Promise.resolve(saved);
    if (shelfReads.has(key)) return shelfReads.get(key);
    // During incremental search consecutive results often share most
    // thumbnails. Only send bounded hints to the local reader.
    const op={action:"shelf",...fields}, retained=new Map();
    const foreground=visible?.key===key;
    if (foreground && !fields.page?.offset) {
      for (const [id,file] of recentCovers) {
        const name=id+"/"+file, src=images.get(name);
        if (!src || src.length>32000) continue;
        (op.retained??=[]).push([id,file]);
        retained.set(name,src);
      }
    }
    // An IME commit, a combined filter reset or rapid input can supersede
    // a previous request within one event loop turn. Coalesce those reads
    // before sending IPC. A separate warmup or a requested neighbour stays
    // valid, even after its original foreground result has been superseded.
    const current=()=>visible?.key===key ||
      visible?.neighbors.has(key) || wanted.has(key);
    const local = Promise.resolve().then(()=>current() ? invoke("packs",{op}) : null)
      .then(value=>current() ? unpack(value,key,retained) : null).then(value => {
      if (complete(value)) store(shelves,key,value,48);
      return value;
    }).catch(()=>null).finally(()=>shelfReads.delete(key));
    shelfReads.set(key,local);
    return local;
  }
  // All non-interactive search IPC shares two slots, including profile
  // warmup. A click promotes queued work and joins a request already sent.
  const background=new Map();
  let readers=0;
  function runBackground() {
    if (window.LauncherActivity.hidden) return;
    while (readers<2 && background.size) {
      const key=[...background.keys()].find(k=>visible?.neighbors.has(k)) ?? background.keys().next().value;
      const job=background.get(key);
      background.delete(key);
      if (!job.needed()) { job.resolve(null);continue; }
      readers++;
      job.run().finally(()=>{readers--;runBackground();});
    }
  }
  function startPage(entry, query, needed = () => true) {
    const {key,fields}=entry;
    const previous=warmingPages.get(key);
    if (previous) {
      if (visible?.key===key && background.has(key)) {
        const job=background.get(key);
        background.delete(key);
        job.run();
      }
      return previous;
    }
    const relevant=()=>needed() || visible?.key===key || visible?.neighbors.has(key) || wanted.has(key);
    const local=entry.missing ? Promise.resolve(entry.saved || null) : readShelf(entry);
    const live=local.then(saved=>{
      if (complete(saved)) return saved;
      if (window.LauncherActivity.hidden || !relevant()) return null;
      const read=()=>query ? query() : invoke("packs",{op:{action:"warm",...fields}});
      if (visible?.key===key) return read();
      return new Promise((resolve,reject)=>{
        const run=()=>Promise.resolve().then(read).then(resolve,reject);
        background.set(key,{needed:relevant,run,resolve});
        runBackground();
      });
    }).then(value=>{
      if (!relevant()) return null;
      const page=unpack(value,key);
      if (complete(page)) store(recent,key,page,48);
      return page;
    }).finally(()=>{
      if (warmingPages.get(key)?.live===live) warmingPages.delete(key);
    });
    const reads={local,live};
    warmingPages.set(key,reads);
    return reads;
  }
  // Reuse the pages already requested by activate. Never issue another
  // search merely to warm captions, or send local file names for translation.
  let textRun=0;
  function prepareText({id,loader,version},kind,valid) {
    const run=++textRun, lang=language();
    const relevant=()=>run===textRun && lang===language() && valid();
    const scopes={mods:["mods",id,loader,version],shader:["visual","shader",id,version],
      resource:["visual","resource",id,version],worlds:["datapacks",id,version]};
    const names=loader==="vanilla"?["resource","worlds"]:Object.keys(scopes);
    const distance=k=>Math.abs(names.indexOf(k)-names.indexOf(kind));
    for (const name of names.sort((a,b)=>distance(a)-distance(b))) {
      const {key,fields}=address(scopes[name],defaults);
      let seen;
      const prepare=value=>{
        if (value===seen || !relevant() || !complete(value)) return;
        seen=value;
        CatalogCopy.warm(value.hits.slice(0,name===kind?8:5),fields,relevant,name!==kind);
      };
      prepare(cachedPage(key) || cachedPage(key,shelves));
      const reads=warmingPages.get(key);
      if (reads) for (const read of [reads.local,reads.live]) read.then(prepare).catch(()=>{});
    }
  }
  function preload(scope, args, query) {
    const entry = address(scope,args);
    const known=cachedPage(entry.key);
    if (known) return warmIcons(entry.key,known);
    const {local,live} = startPage(entry,query,()=>!activation || wanted.has(entry.key));
    local.then(value=>warmIcons(entry.key,value)).catch(()=>{});
    live.then(value=>warmIcons(entry.key,value)).catch(()=>{});
  }
  let activation, activationTimer, deferredActivation;
  const wanted=new Set(), iconJobs=new Map();
  let passive=0, failedIcons=0;
  function activate(profile) {
    const token=JSON.stringify([profile?.id,profile?.version,profile?.loader,language()]);
    if (token===activation) return;
    activation=token;
    clearTimeout(activationTimer);
    wanted.clear();
    iconJobs.clear();
    failedIcons=0;
    // The global pack catalog is useful even before the first installation.
    // A profile change can join the same request without repeating it.
    const scopes=[["pack",{game:"",loader:""}]];
    if (profile) {
      const {id,version,loader}=profile;
      if(loader!=="vanilla") scopes.push(["mods",id,loader,version]);
      scopes.push(["visual","shader",id,version],["visual","resource",id,version],["datapacks",id,version]);
    }
    scopes.forEach(scope=>wanted.add(address(scope,defaults).key));
    // Let the first launcher frame render, coalesce rapid selection changes.
    // No interface lock or progress dock is acquired by background warming.
    deferredActivation=()=>{
      if (window.LauncherActivity.hidden) return;
      deferredActivation=null;
      scopes.forEach(scope=>preload(scope,defaults));
    };
    activationTimer=setTimeout(deferredActivation,32);
  }
  function warmIcons(key,value,priority=0) {
    if (!value?.hits || (!priority && activation && !wanted.has(key))) return;
    // Pin the entire bounded page. The first visible rows still win the queue.
    const hits=value.hits.slice(0,priority || activation ? 32 : 4);
    for (const [rank,hit] of hits.entries()) {
      if (!hit.iconAsset) continue;
      const id=hit.id+"/"+hit.iconAsset;
      const score=rank+priority;
      if (!images.has(id) && !pending.has(id) && (iconJobs.get(id)?.score ?? Infinity)>score)
        iconJobs.set(id,{key,rank,score,hit});
    }
    queueMicrotask(warmNext);
  }
  function warmNext() {
    if (window.LauncherActivity.hidden) return;
    // Limit traffic during an outage. A foreground card always has its
    // own path through drain(), independent of this speculative queue.
    while (passive<4 && iconJobs.size && failedIcons<8) {
      let selected;
      for (const item of iconJobs) if (!selected || item[1].score<selected[1].score) selected=item;
      const [id,{rank,hit}]=selected;
      iconJobs.delete(id);
      if (pending.has(id) || images.has(id)) continue;
      const token=activation;
      passive++;
      raster(hit.id,hit.iconAsset).then(src=>{
        if (activation!==token || !valid(src)) return;
        failedIcons=0;
        if (rank<5 || visible?.neighbors.has(selected[1].key)) decode(src);
      }).catch(()=>{if(activation===token)failedIcons++;})
        .finally(()=>{passive--;warmNext();});
    }
  }

  // Keep speculative disk work independent of HTTP. A slow or unreachable
  // API must not block reading page N+1 or restoring history from SQLite.
  let visible, trail, aheadTimer, refillTimer, aheadCount=0, diskCount=0;
  // Housekeeping for the old filter must not start during painting of its
  // successor. Start this quiet period on shelf arrival, not on keydown:
  // when a game is busy dispatching IPC can itself take much of a frame.
  const releaseTimers=new Set();
  function cancelWarmups() {
    for (const id of releaseTimers) clearTimeout(id);
    releaseTimers.clear();
  }
  const ahead=new Map(), disk=new Map(), failedBlocks=new Map();
  // A sequence of clicks across the end of the built-in catalog can
  // otherwise probe every absent page ten times before the first HTTP
  // response. These hints never participate in a foreground lookup.
  const diskMisses=new Map();
  function leave(group) {
    if (!visible || visible.group!==group) return;
    // An in-flight request remains joinable on a rapid return. Only one
    // generation may commit it, and the promise removes itself on settlement.
    visible=undefined;
    cancelWarmups();
    clearTimeout(refillTimer);
    clearTimeout(aheadTimer);
    ahead.clear();
    disk.clear();
    labelJobs.clear();
    for (const [id,task] of iconJobs) if (!wanted.has(task.key)) iconJobs.delete(id);
    for (const [key,job] of background) if (!wanted.has(key)) {
      background.delete(key);
      job.resolve(null);
    }
  }
  function navigation(scope,args,key) {
    const list=args.offset ? address(scope,{...args,offset:0}).key : key;
    const time=performance.now(), offset=args.offset || 0;
    const step=list===trail?.list ? (offset-trail.offset)/20 : 0;
    const direction=Math.abs(step)===1 ? step : 0;
    const fast=direction && trail.direction===direction && time-trail.time<600;
    const count=fast ? Math.min(4,trail.count+1) : 0;
    // Rapid category, order or compatibility changes should get local
    // results immediately, without a competing HTTP refresh per selection.
    const switching=!offset && trail?.group===scope[0] && list!==trail.list && time-trail.time<220;
    trail={list,time,offset,direction,count,group:scope[0]};
    return {key,scope,args,lang:language(),group:scope[0],neighbors:new Map(),direction,count,switching};
  }
  function heat(key,value) {
    const route=visible;
    if (!route?.neighbors.has(key) || !value?.hits?.length || route.lang!==language()) return;
    for (const hit of value.hits) {
      const src=images.get(hit.id+"/"+hit.iconAsset);
      if (src) decode(src);
    }
    if (route.diskOnly || !complete(value)) return;
    warmIcons(key,value,route.neighbors.get(key));
    // A language/filter change invalidates queued speculative translations.
    if (route.group==="pack") warmLabels(route,key,value.hits);
    CatalogCopy.warm(value.hits,address(route.scope,defaults).fields,
      ()=>visible===route && route.neighbors.has(key) && !window.LauncherActivity.hidden);
  }
  function refill() {
    if (window.LauncherActivity.hidden) return;
    // At most two outstanding network requests. Rust can populate five
    // adjacent pages from one response. Recheck queued misses in that range
    // before starting another request, including their cached thumbnails.
    while (aheadCount<2 && ahead.size) {
      const [key,entry]=ahead.entries().next().value;
      ahead.delete(key);
      const needed=()=>visible?.neighbors.has(key);
      // A failure affects only speculation within the same filtered
      // five-page range. Foreground navigation can always retry immediately.
      if (!needed() || lookup(failedBlocks,entry.block,4000)) continue;
      const known=cachedPage(key);
      if (known) { heat(key,known); continue; }
      aheadCount++;
      const {local,live}=startPage(entry,undefined,needed);
      local.then(value=>heat(key,value)).catch(()=>{});
      const failed=()=>{ if (needed()) store(failedBlocks,entry.block,true,32); };
      live.then(value=>{
        if (!needed() || !value) return;
        if (!complete(value)) return failed();
        failedBlocks.delete(entry.block);
        for (const [k,miss] of diskMisses) if (miss.value===entry.block) diskMisses.delete(k);
        heat(key,value);
        for (const item of ahead.values()) {
          if (item.block===entry.block) item.missing=false;
        }
      }).catch(failed).finally(()=>{aheadCount--;refill();});
    }
  }
  let resumeSpeculation=0, foregroundUntil=0;
  function readAhead() {
    if (window.LauncherActivity.hidden) return;
    while (diskCount<2 && disk.size) {
      const [key,entry]=disk.entries().next().value;
      // Pace speculative disk reads after the two closest pages.
      if (!visible?.neighbors.has(key)) { disk.delete(key);continue; }
      // A new filter owns the foreground. Keep immediate neighbours on
      // explicit navigation, defer warming unrelated pages while typing.
      const deadline=Math.max(visible.neighbors.get(key)>-52 ? resumeSpeculation : 0,
        visible.direction ? 0 : foregroundUntil);
      if (visible.neighbors.get(key)>-52 && navigator.scheduling?.isInputPending?.()) {
        clearTimeout(refillTimer);
        refillTimer=setTimeout(readAhead,24);
        return;
      }
      if (performance.now()<deadline) {
        clearTimeout(refillTimer);
        refillTimer=setTimeout(readAhead,Math.ceil(deadline-performance.now()));
        return;
      }
      disk.delete(key);
      const known=cachedPage(key) || cachedPage(key,shelves);
      if (known) { heat(key,known); continue; }
      const queueNetwork=saved=>{
        if (visible?.neighbors.has(key) && !visible.diskOnly) {
          ahead.set(key,{...entry,missing:true,saved});
          refill();
        }
      };
      if (warmingPages.has(key) || lookup(diskMisses,key,4000)) { queueNetwork(); continue; }
      diskCount++;
      readShelf(entry).then(saved=>{
        if (complete(saved) || visible?.diskOnly) heat(key,saved);
        else {
          if (!saved) store(diskMisses,key,entry.block,48);
          queueNetwork(saved);
        }
      }).catch(()=>{}).finally(()=>{diskCount--;
        // Let input and image presentation run before another pair of
        // speculative SQLite calls. Foreground misses bypass this clock.
        resumeSpeculation=performance.now()+(visible?.count ? 24 : 12);
        readAhead();});
    }
  }
  function prepareWindow(route,scope,args,value) {
    if (route!==visible || !Array.isArray(value?.hits)) return value;
    // An expired search may be the only available copy during an outage.
    // Read adjacent SQLite pages just like fresh ones, without speculative
    // HTTP for gaps, covers or releases. Explicit clicks can still retry.
    // A narrowing query may hide the covers needed again on Backspace.
    // Keep up to 32 exact, immutable names across those adjacent searches.
    const covers=new Map();
    for (const h of value.hits) {
      if (h.iconAsset && !/^icon/i.test(h.iconAsset) && h.id.length<=64 && h.iconAsset.length<=160)
        covers.set(h.id,[h.id,h.iconAsset]);
      if (covers.size===32) break;
    }
    for (const entry of recentCovers) {
      if (covers.size===32) break;
      if (!covers.has(entry[0])) covers.set(entry[0],entry);
    }
    recentCovers=[...covers.values()];
    route.diskOnly=!complete(value);
    if (!route.diskOnly) warmIcons(route.key,value,-128);
    clearTimeout(aheadTimer);
    ahead.clear();
    disk.clear();
    route.neighbors.clear();
    if (value.partial || route.lang!==language()) return value;
    const offset=args.offset || 0;
    const total=value.remoteTotal ?? value.total;
    // A rolling window rather than a speculative scan of ten pages.
    // On reversal prioritize the previous page. In a forward streak the
    // third page is useful only when no game is running.
    const steps=route.direction<0 ? [-1,1,2] : [1,2,-1];
    if (route.direction===1 && !gameSession()) steps.push(3);
    for (const [i,step] of steps.entries()) {
      const next=offset+step*20;
      if (next<0 || next>=total || next>100000 || (step>0 && value.more===false)) continue;
      const entry=address(scope,{...args,offset:next});
      entry.block=address(scope,{...args,offset:Math.floor(next/100)*100}).key;
      route.neighbors.set(entry.key,-100+i*24);
      disk.set(entry.key,entry);
    }
    // On the first page the user may still be typing. An explicit navigation
    // has already committed the query, so warm its neighbours immediately.
    if (disk.size) {
      const editing=!route.direction && !offset;
      if (editing && (gameSession() || route.switching)) foregroundUntil=performance.now()+125;
      const wait=editing ? Math.max(0,foregroundUntil-performance.now(),args.query ? 85 : 0) : 0;
      aheadTimer=setTimeout(readAhead,wait);
    }
    return value;
  }
  async function page(scope,args,query) {
    if (visible) leave(visible.group);
    const entry=address(scope,args), {key}=entry;
    const route=visible=navigation(scope,args,key);
    if (!route.direction) foregroundUntil=performance.now()+55;
    const ready=value=>{
      if (visible!==route) return {hits:[],total:0};
      if (scope[0]==="mods" && value?.hits?.length) value=modPage(scope,value);
      else if (unavailable.size && value?.hits?.length) {
        const hits=value.hits.filter(h=>h.publisher?.versions?.length ||
          !lookup(unavailable,releaseKey(scope,h.id),300000));
        if (hits.length!==value.hits.length) value={...value,hits};
      }
      return prepareWindow(route,scope,args,value);
    };
    failedIcons=0;
    const old=cachedPage(key) || cachedPage(key,shelves);
    if (old) return ready(old);
    const {local,live}=startPage(entry,query,()=>visible===route);
    // Never race a locally compatible subset against the authoritative result.
    // Keep the last committed rows inert and paint exactly once. On a real
    // outage the verified offline subset remains usable, explicitly labelled.
    let result,error;
    try { result=await live; } catch (e) { error=e; }
    if (visible!==route) return {hits:[],total:0};
    if (!result && (!error || /отмен/i.test(String(error))) && !busy() && !window.LauncherActivity.hidden) {
      try {
        result=unpack(await query(),key);
        if (visible===route && complete(result)) store(recent,key,result,48);
      } catch (e) { error=e; }
    }
    if (complete(result)) return ready(result);
    const saved=await local;
    if (saved?.hits?.length && (!result?.hits?.length || saved.hits.length>result.hits.length))
      return ready({...saved,offline:true});
    if (result?.hits) return ready({...result,offline:true});
    throw error || new Error("Каталог временно недоступен.");
  }

  // Read project releases from the exact game/loader shelf first. A stale
  // list may populate the selector while the network is stalled. A request
  // for "latest" must join the authoritative lookup instead.
  let warming = 0;
  const releaseReads = new Map(), presented = new Map(), speculative = [];
  // Direct intent on a version control can start a single local read even
  // when both speculative HTTP slots are occupied. A click or a regular
  // warmup consumes the very same promise. This tiny cache never supplies
  // an installation decision or replaces authoritative freshness checks.
  // Search hits from the native pack index have no release number.
  // Read the existing local-only preview for the next tiles. These hints
  // never confirm a file. resolve() still checks the exact live pin.
  const labels=new Map(), labelJobs=new Map();
  let labelReads=0;
  function packLabel(hit,filters) {
    if (hit.githubOnly) return hit.publisher?.versions;
    if (hit.releases?.length) return hit.releases;
    const key=releaseKey(["pack",filters],hit.id);
    return lookup(releases,key,300000)?.versions || lookup(labels,key,120000);
  }
  function warmLabels(route,key,hits) {
    const filters=route.scope[1];
    for (const [rank,hit] of hits.slice(0,12).entries()) {
      if (!hit.id || hit.githubOnly || packLabel(hit,filters)) continue;
      const id=releaseKey(route.scope,hit.id);
      labelJobs.set(id,{key,id,rank,project:hit.id,filters,route});
    }
    queueMicrotask(readLabel);
  }
  function readLabel() {
    if (window.LauncherActivity.hidden) return;
    while (labelReads<2 && labelJobs.size) {
      const job=[...labelJobs.values()].reduce((best,v)=>best.rank<=v.rank ? best : v);
      labelJobs.delete(job.id);
      const {route,key,id,project,filters}=job;
      if (visible!==route || !route.neighbors.has(key) || route.lang!==language() ||
          lookup(labels,id,120000) || lookup(releases,id,300000)) continue;
      labelReads++;
      const preview=()=>invoke("packs",{op:{action:"versions",project,game:filters.game,
        loader:filters.loader,preview:true}});
      Promise.resolve(readVersions(id,null,preview,true).display).then(data=>{
        if (!data?.versions?.length || !(visible?.key===key || visible?.neighbors.has(key))) return;
        const choices=InlineVersions.choices(data.versions,{kind:"modpack",...filters});
        const best=choices.find(v=>v.kind==="release") || choices.find(v=>v.kind==="beta") || choices[0];
        if (best) store(labels,id,[best],160);
      }).catch(()=>{}).finally(()=>{labelReads--;readLabel();});
    }
  }
  const hints=new Map(), intentTimes=[];
  let inspecting=false;
  function inspect(key,preview) {
    if (!preview || inspecting || releaseReads.has(key) || lookup(releases,key,300000) ||
        lookup(presented,key,30000) || lookup(hints,key,1200)) return;
    const now=performance.now();
    while (intentTimes.length && now-intentTimes[0]>60000) intentTimes.shift();
    if (intentTimes.length>=16) return;
    intentTimes.push(now);
    inspecting=true;
    const local=Promise.resolve().then(preview).catch(()=>null)
      .finally(()=>{ inspecting=false; });
    store(hints,key,local,3);
  }
  function readVersions(key, query, preview, localOnly) {
    const old = lookup(releases,key,300000);
    if (old) return {display:old,live:old};
    if (releaseReads.has(key)) return releaseReads.get(key);
    // A failed or offline refresh must not force another large IPC
    // transfer on every reopen. Only a display read uses this small LRU.
    const prior=lookup(presented,key,30000);
    const hint=lookup(hints,key,1200);
    hints.delete(key);
    const local=prior ? Promise.resolve(prior) : hint || (preview
      ? Promise.resolve().then(preview).catch(()=>null) : Promise.resolve(null));
    // Rendering every visible pack must not provoke a separate HTTP request
    // when the local compatibility index already has a suitable number.
    if (localOnly) {
      if (!prior) store(hints,key,local,12);
      return {display:local.then(saved=>saved || {versions:[]})};
    }
    const live=local.then(saved => saved?.preview===false && !saved.offline ? saved : query())
      .then(remote => {
        if (!remote.offline && !remote.partial && (remote.versions || remote).length)
          store(releases,key,remote,96);
        return remote;
      }).finally(() => releaseReads.delete(key));
    // Keep an open chooser stable. Reopening it sees the updated cache.
    const display=local.then(saved=>{
      if (!saved?.versions?.length) return live;
      if (!prior && saved.preview && saved.offline && saved.versions.length<=512)
        store(presented,key,saved,12);
      return saved;
    });
    // Either path may not have a subscriber when a card disappears.
    live.catch(()=>{});
    display.catch(()=>{});
    const requests={display,live};
    releaseReads.set(key,requests);
    return requests;
  }
  // One set of intent listeners per viewport, not three per result. A
  // detached project never keeps its old page alive through an event timer.
  const prefetch=new WeakMap(), bound=new WeakSet();
  function watch(root) {
    if (!root || bound.has(root)) return;
    bound.add(root);
    let timer;
    const project=event=>event.target.closest("[data-project]");
    root.addEventListener("pointerover",event=>{
      const row=project(event), warm=prefetch.get(row);
      if (!warm) return;
      const control=event.target.closest(".pack-version,[data-versions]");
      if (control && !control.contains(event.relatedTarget)) warm(true);
      if (row.contains(event.relatedTarget)) return;
      clearTimeout(timer);
      timer=setTimeout(warm,25);
    });
    root.addEventListener("pointerout",event=>{
      const row=project(event);
      if (!row?.contains(event.relatedTarget)) clearTimeout(timer);
    });
    root.addEventListener("focusin",event=>{
      const warm=prefetch.get(project(event));
      if (!warm) return;
      if (event.target.matches(".pack-version,[data-versions]")) warm(true);
      warm();
    });
  }
  const hitAreas={mods:"modHits",datapacks:"dataHits",pack:"packHits",visual:"visualHits"};
  function bind(row, index, hit, scope, query, preview, onUnavailable) {
    const caption=captions.get(row);
    if (caption) CatalogCopy.bind(caption.description,hit,address(scope,defaults).fields);
    // Most projects are neither hovered nor clicked. Delay compatibility
    // serialization until the first actual request for that project.
    let key;
    const identity=()=>key ??= releaseKey(scope,hit.id);
    // An invalid old snapshot is not proof of absence. Revalidate it
    // even if the local reader thought the snapshot was current.
    const local=scope[0]!=="mods" || !preview ? preview : async()=>{
      const saved=await preview(), checked=modResult(scope,saved);
      if (checked===saved) return saved;
      return checked.versions?.length ? {...checked,preview:true,offline:true} : null;
    };
    const live=scope[0]!=="mods" ? query : async()=>modResult(scope,await query());
    function load(latest=false) {
      return versions(hit, () => {
        const reads=readVersions(identity(),live,local,latest==="preview");
        if (latest==="preview") return reads.display;
        // Empty *live* lists invalidate only this game + engine. Never infer
        // incompatibility from a failed refresh or an absent local preview.
        Promise.resolve(reads.live).then(result=>{
          if (!result || result.offline || result.partial || result.preview) return;
          const rows=result.versions || result;
          if (!Array.isArray(rows)) return;
          if (rows.length) {
            if (scope[0]==="pack" && !row.dataset.picked && row.isConnected && prefetch.get(row)===warm)
              versions(hit,()=>result).then(page=>InlineVersions.suggest(row,page.versions)).catch(()=>{});
            unavailable.delete(identity());
            return;
          }
          if (hit.publisher?.versions?.length && !onUnavailable) return;
          store(unavailable,identity(),true,256);
          presented.delete(identity());
          if (row.isConnected && prefetch.get(row)===warm) {
            if (onUnavailable) onUnavailable();
            else row.remove();
          }
        }).catch(()=>{});
        return reads[latest ? "live" : "display"];
      });
    }
    function warm(intent=false) {
      if (window.LauncherActivity.hidden || hit.githubOnly || !row.isConnected ||
          row.closest("[hidden]") || busy()) return;
      if (intent && (scope[0]==="mods" || scope[0]==="pack")) return inspect(identity(),local);
      if (warming>=2 || visible?.diskOnly || releaseReads.has(identity()) || lookup(releases,key,300000)) return;
      const t = performance.now();
      while (speculative.length && t - speculative[0] > 60000) speculative.shift();
      if (speculative.length >= 16) return;
      speculative.push(t);
      warming++;
      load(true).catch(() => {}).finally(() => { warming--; });
    }
    if (!index) watch(document.getElementById(hitAreas[scope[0]]));
    if (!hit.githubOnly) {
      // Do not start version IPC for abandoned results between keystrokes.
      if (index < 2) {
        const delay=gameSession() ? 160 : visible?.switching || visible?.count ? 135 : 72;
        const timer=setTimeout(()=>{ releaseTimers.delete(timer); warm(); },delay);
        releaseTimers.add(timer);
      }
      prefetch.set(row,warm);
    }
    return load;
  }
  async function versions(hit, query) {
    const pinned = hit.publisher?.versions || [];
    if (hit.githubOnly) return {versions: pinned, direct: true};
    try {
      const remote = await query();
      const page = Array.isArray(remote) ? {versions: remote} : remote;
      if (!pinned.length) return page;
      // The native index links only releases verified by project ID and
      // SHA-512. Equal labels alone do not identify equal artifacts.
      const seen = new Set();
      const unique = id => {
        if (!id || seen.has(id)) return false;
        seen.add(id);
        return true;
      };
      const live = page.versions.filter(v => unique(v.id));
      const extra = pinned.filter(v => !seen.has(v.communityVersion) && unique(v.id));
      return {...page, versions: [...live, ...extra], direct: !live.length};
    } catch (error) {
      if (!pinned.length) throw error;
      return {versions: pinned, direct: true, partial: true};
    }
  }
  // Cards near the viewport can request a missing thumbnail directly.
  // Rust returns bounded raster data, never a remote URL.
  const cards = new WeakMap(), queue = [], images = new Map(), pending = new Map();
  const projectAssets = new Map(), evicted = new Set();
  const imageBudget=12*1024*1024;
  let bytes=0;
  let activeCount = 0;
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) if (entry.isIntersecting || !entry.target.isConnected) {
      observer.unobserve(entry.target);
      if (entry.isIntersecting) queue.push(entry.target);
    }
    drain();
  }, {rootMargin:"180px 0px",scrollMargin:"180px 0px"});
  function valid(src) {
    return typeof src === "string" && src.length <= 700000 &&
      /^data:image\/(png|webp|jpeg|gif);base64,[A-Za-z0-9+/]+={0,2}$/.test(src);
  }
  // Keep a long reverse walk of small covers in memory. Budget decoded
  // pixels as well as the URI: a 32 px tile costs 1/16 of a 128 px one.
  // Count in-flight decodes at the maximum until their dimensions are known.
  const prepared=new Map(), rendered=new WeakMap();
  // Drop only unmounted, decoded images. The small encoded cover cache and
  // the current page stay valid. No in-flight installation is interrupted.
  window.addEventListener("bh-activity", ({detail:hidden})=>{
    clearTimeout(activationTimer);
    if (hidden) {
      clearTimeout(aheadTimer);
      clearTimeout(refillTimer);
      cancelWarmups();
      hints.clear();
      prepared.clear();
      resident=0;
    } else {
      drain();
      if (deferredActivation) activationTimer=setTimeout(deferredActivation,32);
      runBackground();
      readLabel();
      readAhead();
      refill();
      warmNext();
    }
  });
  let resident=0;
  function take(src) {
    const entry=prepared.get(src);
    if (!entry) return;
    prepared.delete(src);
    resident-=entry.cost;
    return entry.image;
  }
  function reserve(src,image,decoding=false) {
    if (src.length>=32000 || prepared.has(src)) return;
    const pixels=decoding ? 128*128 : image.naturalHeight*image.naturalWidth;
    const cost=src.length+4*pixels;
    prepared.set(src,{image,cost});
    resident+=cost;
    while (prepared.size>1024 || resident>imageBudget) take(prepared.keys().next().value);
  }
  function cachedCover(node,src,fallbackIcon) {
    // A shelf has already passed the size, scheme and raster checks in
    // unpack(). Start loading while the card is still detached. Mounting
    // does not need to wait for 20 separate load handlers before layout.
    const image=take(src) || new Image();
    // Prepared images can be attached directly. Avoid allocating load
    // callbacks and fallback artwork on each back/forward transition.
    if (image.complete && image.naturalWidth) return mount(node,src,image);
    image.decoding="async";
    const fallback=fallbackIcon ? null : [...node.childNodes];
    image.onerror=()=>{
      if (image.parentNode!==node) return;
      node.classList.remove("catalog-cover");
      if (fallbackIcon) node.replaceChildren(glyph(fallbackIcon));
      else node.replaceChildren(...fallback);
    };
    image.onload=()=>{ image.onerror=image.onload=null; };
    if (!image.hasAttribute("src")) image.src=src;
    mount(node,src,image);
    if (image.complete && image.naturalWidth) image.onload();
  }
  // Keep a committed page in place while another page from the same
  // inventory is pending. A change of build/type may not reuse those rows.
  // Retire them only in the task which actually installs the replacement.
  const owners=new WeakMap();
  function beginPage(prefix,owner,args) {
    const {offset,...filter}=args;
    const identity=JSON.stringify([owner,filter,language()]);
    const root=document.getElementById(prefix+"Hits");
    const pages=document.getElementById(prefix+"Pages");
    const prior=owners.get(root);
    const keep=prior?.owner===owner && !!root.firstElementChild;
    if (!keep) {
      clearHits(root);
      pages.hidden=true;
    }
    if (!keep) owners.delete(root);
    root.setAttribute("aria-busy","true");
    root.inert=pages.inert=!!keep;
    let pending=true;
    function commit() {
      if (!pending) return;
      pending=false;
      owners.set(root,{owner,identity,offset});
      clearHits(root);
      root.scrollTop=0;
      root.inert=pages.inert=false;
      root.removeAttribute("aria-busy");
    }
    function fail() {
      // A failed page turn may restore the previous controls, never an
      // earlier profile, locale or set of filters. Retry keeps its own target.
      if (!pending) return;
      if (keep && prior.identity===identity && prior.offset!==offset) {
        pending=false;
        root.inert=pages.inert=false;
        root.removeAttribute("aria-busy");
        return prior.offset;
      }
      commit();
      owners.delete(root);
      pages.hidden=true;
    }
    return {keep,commit,fail};
  }
  function clearHits(root) {
    // Release the old cards first. Only detached, successfully decoded,
    // bounded images can be reused. Never retain old click listeners or
    // move a live thumbnail to a second project.
    if (!root.firstChild) return;
    const rows=Array.from(root.children);
    const ready=root.querySelectorAll(".catalog-cover > img");
    root.replaceChildren();
    // Work on the detached subtree. A connected :scope query can force
    // pending style updates for every offscreen card.
    for (const row of rows) {
      const fields=captions.get(row);
      if (!fields || spare[fields.style].length>=24) continue;
      InlineVersions.reset(row);
      fields.root.remove();
      if (fields.style==="pack") fields.slot.remove();
      captions.delete(row);
      spare[fields.style].push(fields);
    }
    for (const image of ready) {
      const target=image.parentElement;
      const entry=detailTargets.get(target);
      if (entry) {
        clearTimeout(entry.timer);
        entry.stop?.();
        detailTargets.delete(target);
      }
      const src=rendered.get(image);
      if (!src || image.isConnected || !image.complete || !image.naturalWidth ||
          image.naturalWidth>128 || image.naturalHeight>128) continue;
      image.remove();
      image.onload=image.onerror=null;
      reserve(src,image);
    }
  }
  // Keep the instantaneous offline tile. Only upgrade visible art, after
  // brief scrolling settles. A project can appear in several panes at once.
  const detailTargets=new WeakMap(), pendingDetail=new Map(), detailCache=new Map(), upgrades=new Map();
  let downloading=0, detailBytes=0;
  function keepDetail(key,value) {
    detailBytes-=(detailCache.get(key)?.src?.length||0);
    detailCache.delete(key);
    detailCache.set(key,value);
    detailBytes+=value.src?.length||0;
    while (detailBytes>8*1024*1024 || detailCache.size>256) {
      const oldest=detailCache.keys().next().value;
      detailBytes-=detailCache.get(oldest).src?.length||0;
      detailCache.delete(oldest);
    }
  }
  function pumpDetail(){
    while (downloading<3 && upgrades.size) {
      const [key,job]=upgrades.entries().next().value;
      upgrades.delete(key);
      if (![...job.nodes].some(eligible)) { job.done(null); continue; }
      downloading++;
      Promise.resolve().then(()=>invoke("packs",{op:job.op})).then(src=>{
        if (!valid(src)) return null;
        keepDetail(key,{src});
        return src;
      }).catch(()=>null).then(src=>{
        if (!src) keepDetail(key,{src:null,retry:Date.now()+30000});
        job.done(src);
      }).finally(()=>{downloading--;pumpDetail();});
    }
  }
  function eligible(node) {
    return !window.LauncherActivity.hidden && HarborImages.isVisible(node) && !node.dataset.localIconReady;
  }
  function detail(node,{project,asset},edge) {
    const key=project+"/"+asset+"/"+edge;
    const cached=detailCache.get(key);
    if (cached && (!cached.retry || Date.now()<cached.retry)) {
      keepDetail(key,cached);
      return Promise.resolve(cached.src);
    }
    let job=pendingDetail.get(key);
    if (!job) {
      job={nodes:new Set(),op:{action:"coverDetail",project,asset,edge}};
      job.promise=new Promise(resolve=>{job.done=resolve;}).finally(()=>pendingDetail.delete(key));
      pendingDetail.set(key,job);
      upgrades.set(key,job);
    }
    job.nodes.add(node);
    pumpDetail();
    return job.promise;
  }
  const extent=img=>Math.max(img.naturalWidth,img.naturalHeight);
  function improve(node,entry) {
    entry.stop?.();
    entry.stop=HarborImages.watch(node,size=>{
      const edge=Math.min(size,512);
      clearTimeout(entry.timer);
      // A smaller request may finish while a larger one is pending (for
      // example, when moving between displays). Match the card, not the
      // original preview, and compare with the image actually on screen.
      const candidate=()=>{
        if (!eligible(node) || detailTargets.get(node)!==entry) return;
        const img=node.firstElementChild;
        return img instanceof HTMLImageElement ? img : null;
      };
      const upgrade=async()=>{
        const initial=candidate();
        if (!initial) return;
        if (!initial.complete) await initial.decode();
        const current=candidate();
        if (!current || extent(current)>=edge) return;
        const src=await detail(node,entry,edge);
        const shown=candidate();
        if (!src || !shown || src===shown.src || extent(shown)>=edge) return;
        const next=new Image();
        next.alt="";
        next.decoding="async";
        next.src=src;
        await next.decode();
        const latest=candidate();
        if (latest && extent(next)>extent(latest)) {
          latest.replaceWith(next);
          rendered.set(next,src);
        }
      };
      const delay=detailCache.has(entry.project+"/"+entry.asset+"/"+edge)?0:85;
      entry.timer=setTimeout(()=>upgrade().catch(()=>{}),delay);
    });
  }
  function mount(node,src,image) {
    if (node.dataset.localIconReady==="1") return;
    image.alt="";
    node.classList.add("catalog-cover");
    node.replaceChildren(image);
    rendered.set(image,src);
    const entry=detailTargets.get(node);
    if (entry) improve(node,entry);
  }
  function paint(node, src, failed) {
    if (!node.isConnected || node.dataset.localIconReady==="1" || !valid(src)) return;
    const image = take(src) || new Image();
    image.alt = "";
    image.decoding = "async";
    image.onload = () => {
      image.onload = null;
      if (!node.isConnected || !image.naturalWidth || !image.naturalHeight) return;
      mount(node,src,image);
    };
    image.onerror = failed || null;
    if (!image.hasAttribute("src")) image.src = src;
    // Chromium can reuse a predecoded raster immediately, before the next
    // task dispatches load. Never display a broken image placeholder.
    if (image.complete && image.naturalWidth) image.onload();
  }
  function decode(src) {
    if (window.LauncherActivity.hidden || prepared.has(src) || src.length>=32000) return;
    const image=new Image();
    image.decoding="async";
    image.src=src;
    reserve(src,image,true);
    const discard=()=>{ if (prepared.get(src)?.image===image) take(src); };
    image.decode().then(()=>{
      const entry=prepared.get(src);
      if (entry?.image!==image) return;
      const {naturalWidth:w,naturalHeight:h}=image;
      if (!w || !h || w>128 || h>128) return discard();
      resident-=4*(128*128-w*h);
      entry.cost=src.length+4*w*h;
    },discard);
  }
  function remember(project,asset,src) {
    const key = project + "/" + asset;
    iconJobs.delete(key);
    bytes+=src.length - (images.get(key)?.length || 0);
    evicted.delete(key);
    images.delete(key);
    images.set(key,src);
    while (images.size>1024 || bytes>imageBudget) {
      const oldest=images.keys().next().value;
      bytes-=images.get(oldest).length;
      images.delete(oldest);
      evicted.add(oldest);
      if (evicted.size>1024) evicted.delete(evicted.values().next().value);
    }
    if (asset) {
      projectAssets.set(project,asset);
      if (projectAssets.size > 256) projectAssets.delete(projectAssets.keys().next().value);
    }
  }
  function raster(project,asset) {
    const key = project + "/" + asset;
    iconJobs.delete(key);
    if (images.has(key)) return Promise.resolve(images.get(key));
    if (!pending.has(key)) {
      const op = {action:"cover",project,asset};
      pending.set(key,invoke("packs",{op}).then(src => {
        if (valid(src)) remember(project,asset,src);
        return src;
      }).finally(()=>pending.delete(key)));
    }
    return pending.get(key);
  }
  function drain() {
    if (window.LauncherActivity.hidden) return;
    while (activeCount < 6 && queue.length) {
      const node = queue.shift();
      if (!node.isConnected || !cards.has(node)) continue;
      if (node.closest("[hidden]")) { observer.observe(node); continue; }
      const {project, asset} = cards.get(node);
      activeCount++;
      raster(project,asset).then(src=>paint(node,src)).catch(()=>{
        // A brief writer lock must not permanently suppress the thumbnail.
        if (node.isConnected && !cards.get(node)?.retried) {
          cards.set(node,{project,asset,retried:true});
          setTimeout(()=>{ if (node.isConnected) observer.observe(node); },450);
        }
      }).finally(()=>{ activeCount--; drain(); });
    }
  }
  function cover(hit,node,installedItem=false,fallbackIcon) {
    const project = hit.id;
    const fallback=()=>{
      if (fallbackIcon) node.replaceChildren(glyph(fallbackIcon));
      return node;
    };
    if (project?.startsWith("BHghP") && !hit.iconAsset) return fallback();
    if (!project || (!hit.iconAsset && !hit.githubOnly && !/^[a-zA-Z0-9]{8}$/.test(project))) return fallback();
    const asset = hit.iconAsset || projectAssets.get(project) || "";
    // The search hit already says whether the project has a valid image.
    // Only installed files can require a second metadata request to resolve it.
    if (!asset && !installedItem && !hit.githubOnly) return fallback();
    if (!installedItem && asset && /^[a-zA-Z0-9]{8}$/.test(project) && !hit.githubOnly) {
      detailTargets.set(node,{project,asset});
    }
    const key = project + "/" + asset;
    const src = images.get(key);
    if (src) {
      images.delete(key);
      images.set(key, src);
      cachedCover(node,src,fallbackIcon);
    } else {
      fallback();
      cards.set(node,{project,asset});
      observer.observe(node);
    }
    return node;
  }
  // Inventories arrive as new immutable snapshots, including after a queued
  // install. Index once, not twice per card on every keystroke in a big pack.
  // Neither a display name, ZIP name, nor a version label identifies bytes.
  // Only verified version receipts and full content digests identify a file.
  // A disabled archive is still installed. Local imports never use this gate.
  function installLabel(button,local,locked=false,idle="Установить") {
    button.disabled=!!local || locked;
    button.classList.toggle("addon-present",!!local);
    button.textContent=local ? "Установлено" : idle;
    if (local) button.prepend(glyph("check"));
  }
  function installedFile(items, version, project) {
    if (!Array.isArray(items) || !version) return;
    const {sha512, size, id, communityVersion}=version;
    const hashed=typeof sha512==="string" && /^[a-f0-9]{128}$/i.test(sha512);
    const match=item=>{
      if (item.folder || (size>0 && (item.size??item.bytes)>0 && (item.size??item.bytes)!==size)) return false;
      if (hashed && item.sha512)
        return Number.isSafeInteger(size) && size>0 && (item.size??item.bytes)===size &&
          typeof item.sha512==="string" && item.sha512.toLowerCase()===sha512.toLowerCase();
      return !!project && project===item.project && !!item.versionId &&
        (item.versionId===id || item.versionId===communityVersion);
    };
    return items.find(item=>item.enabled && match(item)) || items.find(match);
  }
  const installedProjects=new WeakMap();
  function installedProject(items,id) {
    if (!items || !id) return;
    let projects=installedProjects.get(items);
    if (!projects) {
      projects=new Map();
      for (const item of items) {
        const key=item.project;
        if (!key) {
          if (!item.folder && /^[a-f0-9]{128}$/i.test(item.sha512)) projects.set(null,item);
          continue;
        }
        const before=projects.get(key);
        if (!before || (!before.enabled && item.enabled)) projects.set(key,item);
      }
      installedProjects.set(items,projects);
    }
    return projects.get(id) || projects.get(null);
  }
  // A pack without local artwork can still have a known catalog asset.
  // Take over observation only after the file lookup has completed.
  function remoteFallback(node,project) {
    const asset=projectAssets.get(project);
    if (!asset || !/^[a-zA-Z0-9]{8}$/.test(project) || node.dataset.localIconReady) return;
    const entry={project,asset};
    detailTargets.set(node,entry);
    if (node.firstElementChild instanceof HTMLImageElement) improve(node,entry);
  }
  function prepareIcon(item) {
    // Use the existing bounded decoded-raster cache. This is purely local
    // and never starts a catalog/network request for a speculative row.
    if (valid(item.icon)) decode(item.icon);
  }
  function installed(item,node) {
    const fallback = () => cover({id:item.project},node,true);
    if (valid(item.icon)) queueMicrotask(()=>paint(node,item.icon,fallback));
    else fallback();
    return node;
  }
  return {count, short, date, glyph, addonHeading, caption, packLabel, summary, activate, page, leave, prepareText, preload, bind, cover, installed, prepareIcon, remoteFallback, installLabel, installedProject, installedFile, clearHits, beginPage};
})();
