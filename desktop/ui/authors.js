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
  function makeCaption(style) {
    const el = name => document.createElement(name);
    const root=el("div"), title=el("h3"), author=el(style==="list"?"span":"small");
    const description=el("p"), downloads=el("span"), number=document.createTextNode("");
    downloads.append(glyph("download"),number);
    root.append(title);
    if (style==="list") {
      root.className="mod-info";
      const meta=el("small");
      meta.className="mod-meta";
      meta.append(author,downloads);
      root.append(meta,description);
    } else if (style==="visual") {
      const foot=el("div");
      foot.className="pack-foot";
      downloads.append(el("b"));
      foot.append(downloads);
      root.append(author,description,foot);
    } else root.append(author,downloads);
    return {style,root,title,author,description,number};
  }
  function caption(row,hit,style="list") {
    const fields=spare[style].pop() || makeCaption(style);
    fields.title.textContent=hit.title || "";
    fields.author.textContent=hit.author || "";
    fields.description.textContent=hit.description || "";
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
  // Page identity contains exactly the public compatibility, filter and
  // pagination inputs. Never send launcher profile IDs, paths or world names.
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
    return {key:JSON.stringify(fields),fields};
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
    const current=()=>!foreground || visible?.key===key ||
      visible?.neighbors.has(key) || wanted.has(key);
    const local = Promise.resolve().then(()=>current() ? invoke("packs",{op}) : null)
      .then(value=>current() ? unpack(value,key,retained) : null).then(value => {
      if (value?.hits?.length && !value.partial) store(shelves,key,value,64);
      return value;
    }).catch(()=>null).finally(()=>shelfReads.delete(key));
    shelfReads.set(key,local);
    return local;
  }
  function startPage(entry, query, needed = () => true, deferRefresh=false) {
    const {key,fields} = entry;
    const previous = warmingPages.get(key);
    if (previous) {
      // The refresh can outlive both caches. Reuse its network promise, but
      // rehydrate evicted images in one local read even if HTTP is stalled.
      const local=previous.local.then(saved=>{
        if (!needsImages(saved)) return saved;
        return readShelf(entry).then(page=>page || saved);
      });
      return {local,live:previous.live};
    }
    // At a preview boundary a completed disk miss can be reused by the
    // normal two-slot network queue. A click can still bypass that queue.
    const local = entry.missing ? Promise.resolve(null) : readShelf(entry);
    const live = local.then(async saved => {
      if (saved?.hits && !saved.offline && !saved.partial) return saved;
      // Fast scrolling through bundled pages should not generate one
      // request per click. Only revalidate a preview if the user paused.
      // Resolve the local shelf on input. Coalesce only HTTP while the
      // user is typing, leaving the snapshot free to paint immediately.
      const typing=fields.page?.query && !fields.page.offset;
      if ((typing || deferRefresh) && saved?.hits?.length && !saved.partial)
        await new Promise(resolve=>setTimeout(resolve,typing ? 90 : 115));
      if (window.LauncherActivity.hidden || (!needed() && visible?.key!==key)) return null;
      if (query) return query();
      return invoke("packs",{op:{action:"warm",...fields}});
    }).then(value=>unpack(value,key)).then(value => {
      if (value?.hits?.length && !value.partial && !value.offline) store(recent,key,value,64);
      return value;
    }).finally(() => {
      if (warmingPages.get(key)?.live === live) warmingPages.delete(key);
    });
    warmingPages.set(key, {local,live});
    return {local,live};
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
    const token=profile ? JSON.stringify([profile.version,profile.loader]) : "[]";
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
    // Distant pages can reuse every bundled image, but limit speculative
    // downloads there to the first viewport until they get closer.
    const hits=value.hits.slice(0,priority>0 ? 5 : activation || priority ? 32 : 4);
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
    while (passive<6 && iconJobs.size && failedIcons<8) {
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
        if (rank<5) decode(src);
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
    // The HTTP request can remain pending during an outage. Release its
    // references to old rows, filters and encoded covers on navigation.
    if (!wanted.has(visible.key)) warmingPages.delete(visible.key);
    visible=undefined;
    cancelWarmups();
    clearTimeout(refillTimer);
    clearTimeout(aheadTimer);
    ahead.clear();
    disk.clear();
    for (const [id,task] of iconJobs) if (!wanted.has(task.key)) iconJobs.delete(id);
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
    return {key,group:scope[0],neighbors:new Map(),direction,count,switching};
  }
  function heat(key,value) {
    // Crossing into the first two neighbours promotes existing cache hits
    // without waiting for the foreground click or a second disk read.
    if (visible?.neighbors.get(key)<=-76) for (const hit of value?.hits || []) {
      const src=images.get(hit.id+"/"+hit.iconAsset);
      if (src && src.length<32000) decode(src);
    }
    if (!visible?.diskOnly && visible?.neighbors.has(key)) warmIcons(key,value,visible.neighbors.get(key));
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
        if (value.offline || value.partial) return failed();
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
      if (warmingPages.has(key)) continue;
      const queueNetwork=()=>{
        if (visible?.neighbors.has(key) && !visible.diskOnly && !warmingPages.has(key)) {
          ahead.set(key,{...entry,missing:true});
          refill();
        }
      };
      if (lookup(diskMisses,key,4000)) { queueNetwork(); continue; }
      diskCount++;
      readShelf(entry).then(saved=>{
        if (saved?.hits?.length && !saved.partial) heat(key,saved);
        else {
          store(diskMisses,key,entry.block,48);
          queueNetwork();
        }
      }).catch(()=>{}).finally(()=>{diskCount--;
        // Let input and image presentation run before another pair of
        // speculative SQLite calls. Foreground misses bypass this clock.
        resumeSpeculation=performance.now()+(visible?.count ? 24 : 12);
        readAhead();});
    }
  }
  function prepareWindow(route,scope,args,value) {
    if (route!==visible || !value?.hits?.length) return value;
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
    route.diskOnly=value.offline && !value.preview;
    if (!route.diskOnly) warmIcons(route.key,value,-128);
    clearTimeout(aheadTimer);
    ahead.clear();
    disk.clear();
    route.neighbors.clear();
    if (value.partial) return value;
    const offset=args.offset || 0;
    const total=value.remoteTotal ?? value.total;
    // A single open warms two pages. Consecutive clicks extend the window
    // up to two five-page batches, mirrored when navigating backwards.
    // Always retain one neighbour in the other direction for a quick turn.
    const direction=route.direction || 1;
    const steps=[direction,2*direction];
    if (route.direction) {
      steps.push(-direction);
      // Large images consume the byte limit before the entry limit. Keep
      // headroom for the current page and a turn in the opposite direction.
      const pageBytes=value.hits.reduce((sum,h)=>sum+(images.get(h.id+"/"+h.iconAsset)?.length || 0),0);
      const capacity=pageBytes ? Math.max(2,Math.floor(imageBudget/pageBytes)-3) : 10;
      const span=Math.min(10,4+route.count*2,capacity);
      for (let n=3;n<=span;n++) steps.push(n*direction);
    }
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
  async function page(scope, args, query, refresh) {
    if (visible) leave(visible.group);
    const entry = address(scope,args), {key}=entry;
    const route = visible = navigation(scope,args,key);
    if (!route.direction) foregroundUntil=performance.now()+55;
    const ready = value => {
      if (scope[0]==="mods" && value?.hits?.length) {
        value=modPage(scope,value);
      } else if (unavailable.size && value?.hits?.length) {
        const hits=value.hits.filter(h=>h.publisher?.versions?.length ||
          !lookup(unavailable,releaseKey(scope,h.id),300000));
        if (hits.length!==value.hits.length) value={...value,hits};
      }
      return prepareWindow(route,scope,args,value);
    };
    failedIcons=0;
    const old = cachedPage(key);
    if (old) return ready(old);
    // A live game shares CPU with WebView. While stepping through filters,
    // avoid a competing network refresh for every intermediate snapshot.
    // Shelf misses and explicit version/install requests never wait here.
    const {local,live} = startPage(entry,query,()=>visible===route,route.switching || route.count>=2 || !!gameSession());
    // A preserved disk snapshot may be shown immediately while a stale
    // page is revalidated. It is never used as an installation plan.
    // Publisher-only matches are valid local results even when Modrinth
    // hasn't replied yet. Keep their actions available during revalidation.
    const snapshot = local.then(value => {
      if (value?.hits?.length || (value?.hits && !value.offline && !value.partial)) return value;
      return live;
    });
    try {
      const firstResult = await Promise.race([live,snapshot]);
      if (!firstResult) return visible===route ? ready(unpack(await query())) : {hits:[],total:0};
      if ((firstResult.offline || firstResult.partial) && refresh) {
        // Let the caller paint the snapshot first, even on an already
        // resolved transfer. Its late completion cannot target another page.
        queueMicrotask(() => live.then(value => {
          if (visible!==route || !value || value===firstResult || value.partial || value.offline) return;
          value=ready(value);
          const prefix = {mods:"mod",datapacks:"data",pack:"pack",visual:"visual"}[route.group];
          const hits = document.getElementById(prefix + "Hits");
          // Never move targets underneath a click, an open chooser or the
          // keyboard cursor. The fresh page remains available on reopening.
          if (!busy() && !hits.scrollTop && !hits.querySelector(
              'button:hover, [data-picked], [data-project]:focus-within, [aria-expanded="true"]')) refresh(value);
        }).catch(()=>{}));
      }
      return ready(firstResult);
    } catch (error) {
      const saved = await local;
      if (saved?.hits?.length) return ready({...saved,offline:true});
      if (/отмен/i.test(String(error)) && visible===route && !busy()) return ready(unpack(await query()));
      throw error;
    }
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
  function readVersions(key, query, preview) {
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
        const reads=readVersions(identity(),live,local);
        // Empty *live* lists invalidate only this game + engine. Never infer
        // incompatibility from a failed refresh or an absent local preview.
        Promise.resolve(reads.live).then(result=>{
          if (!result || result.offline || result.partial || result.preview) return;
          const rows=result.versions || result;
          if (!Array.isArray(rows)) return;
          if (rows.length) { unavailable.delete(identity()); return; }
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
  function options(select, choices, direct, auto) {
    // An author-only selection always sends an explicit version. An empty
    // version would incorrectly choose a Modrinth release during planning.
    if (!direct) choices.unshift(new Option(auto, ""));
    select.replaceChildren(...choices);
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
  }, {rootMargin:"180px"});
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
  function beginPage(prefix,owner) {
    const root=document.getElementById(prefix+"Hits");
    const pages=document.getElementById(prefix+"Pages");
    const keep=owners.get(root)===owner && !!root.firstElementChild;
    if (!keep) {
      clearHits(root);
      pages.hidden=true;
    }
    owners.set(root,owner);
    root.setAttribute("aria-busy","true");
    root.inert=pages.inert=!!keep;
    let pending=true;
    function commit() {
      if (!pending) return;
      pending=false;
      clearHits(root);
      root.scrollTop=0;
      root.inert=pages.inert=false;
      root.removeAttribute("aria-busy");
    }
    function fail() {
      if (!pending) return;
      commit();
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
      fields.root.remove();
      if (fields.style==="pack") fields.description.remove();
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
  const installedProjects=new WeakMap();
  function installedProject(items,id) {
    if (!items || !id) return;
    let projects=installedProjects.get(items);
    if (!projects) {
      projects=new Map();
      for (const item of items) {
        const key=item.project;
        if (!key) continue;
        const before=projects.get(key);
        if (!before || (!before.enabled && item.enabled)) projects.set(key,item);
      }
      installedProjects.set(items,projects);
    }
    return projects.get(id);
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
  function installed(item,node) {
    const fallback = () => cover({id:item.project},node,true);
    if (valid(item.icon)) queueMicrotask(()=>paint(node,item.icon,fallback));
    else fallback();
    return node;
  }
  return {count, short, date, glyph, caption, summary, activate, page, leave, preload, bind, options, cover, installed, remoteFallback, installedProject, clearHits, beginPage};
})();
