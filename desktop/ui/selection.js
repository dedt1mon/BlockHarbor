"use strict";

// Only inventories are shared. A cached row never authorizes a write.
// Worlds and datapacks share the list of saves, never a selected destination.
const AddonInventory=(()=>{
  const cache=new Map();
  let context, timer, generation=0, workers=0, queue=[];
  function reset() {
    context=null;
    generation++;
    clearTimeout(timer);
    queue=[];
    cache.clear();
  }
  function signature(profile) {
    return JSON.stringify([profile?.id,profile?.loader,profile?.version,document.documentElement.lang]);
  }
  function fetchList(id,kind) {
    if (kind==="worlds") return invoke("worlds",{id,op:{action:"installedWorlds"}});
    if (kind==="mods") return invoke("mods",{id,op:{action:"list"}});
    return invoke("visual",{id,op:{kind,action:"list"}});
  }
  function valid(token) {
    return token===generation && !document.hidden && context===signature(active()) &&
      ["mods","visual","worlds","maps"].includes(page) && !interfaceLocked();
  }
  function pump() {
    while (workers<2 && queue.length) {
      const [token,id,kind]=queue.shift();
      if (!valid(token) || cached(kind)) continue;
      workers++;
      read(id,kind,true).catch(()=>{}).finally(()=>{workers--;pump();});
    }
  }
  function cached(kind) {
    const entry=cache.get(kind);
    return entry && performance.now()<entry.until && entry.promise;
  }
  function read(id,kind,speculative=false) {
    const profile=active();
    if (id!==profile?.id || interfaceLocked() || document.hidden) return fetchList(id,kind);
    const scope=signature(profile);
    if (scope!==context) {reset();context=scope;}
    if (!speculative) {
      const token=generation;
      clearTimeout(timer);
      // Run only inside the add-ons workspace, after the user's request.
      const types=profile.loader==="vanilla"?["resource","worlds"]:["mods","shader","resource","worlds"];
      const distance=k=>Math.abs(types.indexOf(k)-types.indexOf(kind));
      timer=setTimeout(()=>{
        if (!valid(token)) return;
        queue=types.filter(k=>k!==kind).sort((a,b)=>distance(a)-distance(b)).map(k=>[token,id,k]);
        pump();
        Authors.prepareText(profile,kind,()=>valid(token));
      },24);
    }
    const known=cached(kind);
    if (known) return known;
    const entry={promise:fetchList(id,kind),until:Infinity};
    cache.set(kind,entry);
    const drop=()=>{if (cache.get(kind)===entry) cache.delete(kind);};
    entry.promise.then(value=>{
      if (!Array.isArray(value?.[kind==="worlds"?"worlds":"items"])) return drop();
      entry.until=performance.now()+12000;
    },drop);
    return entry.promise;
  }
  window.addEventListener("blur",reset);
  window.addEventListener("bhLanguage",reset);
  document.addEventListener("visibilitychange",reset);
  return {read,reset};
})();

// Start each read immediately. Only slow requests get a visible status.
// Callers check their current tab and generation before painting it.
async function readInventory(request, onSlow) {
  const timer = setTimeout(onSlow, 250);
  try { return await request; }
  finally { clearTimeout(timer); }
}

// A selection stays inside one rendered list. The owners keep their existing
// sets of profile IDs or filenames, so scrolling never changes the launch target.
window.PickRows = (() => {
  const bindings = new WeakMap();
  const interactive = '.world-copies,button:not(.media-frame),a,input,select,textarea,label,summary,[role="switch"],[contenteditable="true"]';
  function mark(row, picked, enabled=true) {
    if (!row.classList.contains("pick-row")) {
      row.classList.add("pick-row");
      row.setAttribute("role","row");
      row.querySelector(".build-pick,.mod-info,.map-copy,figcaption")?.setAttribute("role","gridcell");
    }
    row.classList.toggle("is-picked",!!picked);
    row.classList.toggle("pick-locked",!enabled);
    if (row.getAttribute("tabindex")!==(enabled?"0":"-1")) row.tabIndex=enabled?0:-1;
    if (row.getAttribute("aria-selected")!==String(!!picked)) row.setAttribute("aria-selected",String(!!picked));
  }
  function all(button, full, some=false) {
    button.classList.toggle("is-picked",!!full);
    button.setAttribute("aria-pressed",full?"true":some?"mixed":"false");
  }
  function bind(root, options) {
    // Rebinding an inventory after a filter/refresh only updates the callbacks.
    if (bindings.has(root)) { bindings.set(root,options); return; }
    bindings.set(root,options);
    root.setAttribute("role","grid");
    root.setAttribute("aria-multiselectable","true");
    const config=()=>bindings.get(root);
    const rowAt=el=>{
      const row=el.closest?.(".pick-row");
      return row?.parentElement===root && !row.closest("[hidden],[inert]") ? row : null;
    };
    const eligible=row=>row && row.parentElement===root && !row.hidden && config().enabled(row);
    const items=()=>config().items().filter(row=>!row.hidden && row.classList.contains("pick-row"));
    let anchor, dragged=false;

    function toggle(row,shift) {
      const list=items(), opt=config(), from=list.indexOf(anchor), to=list.indexOf(row);
      if(to<0 || !eligible(row)) return;
      if(shift && from>=0) {
        for (let i=Math.min(from,to); i<=Math.max(from,to); i++) {
          if (eligible(list[i])) opt.set(list[i],true);
        }
      } else {
        opt.set(row,!opt.selected(row));
        anchor=row;
      }
      opt.sync();
    }
    root.addEventListener("keydown",event=>{
      const row=rowAt(event.target);
      if (row!==event.target || event.isComposing || event.repeat || !eligible(row)) return;
      if (event.key===" " || event.key==="Enter") {
        event.preventDefault();
        if (event.key==="Enter" && config().open) config().open(row);
        else toggle(row,event.shiftKey);
      } else if ((event.ctrlKey || event.metaKey) && event.code==="KeyA") {
        event.preventDefault();
        for (const item of items()) if (eligible(item)) config().set(item,true);
        config().sync();
      }
    });
    root.addEventListener("click",event=>{
      if (dragged && event.detail) {
        event.preventDefault();
        event.stopImmediatePropagation();
        return;
      }
      const row=rowAt(event.target);
      if(!eligible(row) || event.target.closest(interactive)) return;
      if (config().open && event.target.closest(".media-frame")) {
        if (!event.detail) return; // the image button owns keyboard activation
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !items().some(config().selected)) {
          config().open(row);
          return;
        }
      }
      toggle(row,event.shiftKey);
    },true);
    root.addEventListener("dragstart",event=>{
      if(rowAt(event.target) && !event.target.closest(interactive)) event.preventDefault();
    });
    root.addEventListener("pointerdown",down=>{
      dragged=false;
      const first=rowAt(down.target);
      if (!down.isPrimary || down.button!==0 || down.pointerType==="touch" ||
          !eligible(first) || down.target.closest(interactive)) return;
      const id=down.pointerId, list=items(), start=list.indexOf(first);
      if (start<0) return;
      const scroller=root.closest("main[data-single-flow]") || root.closest(".inventory-scroll, main") || document.scrollingElement;
      const stop=new AbortController(), flags={capture:true,signal:stop.signal};
      const original=list.map(row=>config().selected(row));
      const value=!original[start], initialScroll=scroller.scrollTop;
      let x=down.clientX, y=down.clientY, last=-1, frame=0;
      const finish=()=>{
        stop.abort();
        cancelAnimationFrame(frame);
        if(root.hasPointerCapture(id)) root.releasePointerCapture(id);
      };
      // Binary search handles the gap between cards, quick mouse movements
      // that skip several rows, and the pointer moving outside a scrolling pane.
      function indexAt(px,py) {
        if(config().grid) {
          const hit=rowAt(document.elementFromPoint(px,py)||root);
          if(hit && list.includes(hit)) return list.indexOf(hit);
        }
        let lo=0,hi=list.length-1;
        while(lo<hi) {
          const mid=(lo+hi)>>1;
          if(list[mid].getBoundingClientRect().bottom<=py) lo=mid+1;
          else hi=mid;
        }
        if(config().grid) {
          const top=list[lo].getBoundingClientRect().top;
          let nearest=Infinity, index=lo;
          while(lo>0 && Math.abs(list[lo-1].getBoundingClientRect().top-top)<2) lo--;
          for(;lo<list.length;lo++) {
            const rect=list[lo].getBoundingClientRect();
            if(Math.abs(rect.top-top)>=2) break;
            const distance=Math.abs(px-(rect.left+rect.right)/2);
            if(distance<nearest) {nearest=distance;index=lo;}
          }
          return index;
        }
        return lo;
      }
      function paint() {
        if (!eligible(first) || first.closest("[hidden],[inert]")) { finish();return; }
        if(!dragged) {
          if(Math.hypot(x-down.clientX,y-down.clientY,scroller.scrollTop-initialScroll)<5) return;
          dragged=true;
          anchor=first;
          if(first.hasPointerCapture(id)) first.releasePointerCapture(id);
          try {root.setPointerCapture(id);} catch {finish();return;}
        }
        const bounds=scroller.getBoundingClientRect();
        const end=indexAt(x,Math.min(bounds.bottom-1,Math.max(y,bounds.top+1)));
        if(end===last) return;
        const opt=config(), previous=last<0 ? start : last;
        // Moving back restores the original selection outside the new range.
        for(let i=Math.min(previous,end);i<=Math.max(previous,end);i++) {
          const row=list[i];
          if(!eligible(row)) continue;
          opt.set(row,i>=Math.min(start,end) && i<=Math.max(start,end) ? value : original[i]);
        }
        last=end;
        opt.sync();
      }
      function scrollEdge() {
        frame=0;
        const bounds=scroller.getBoundingClientRect();
        const distance=y<bounds.top+34 ? y-bounds.top-34 : Math.max(0,y-bounds.bottom+34);
        const old=scroller.scrollTop;
        if(distance) scroller.scrollTop+=Math.sign(distance)*Math.ceil(Math.min(24,Math.abs(distance)*.55));
        if (old!==scroller.scrollTop) {
          paint();
          if (!stop.signal.aborted) frame=requestAnimationFrame(scrollEdge);
        }
      }
      window.addEventListener("pointermove",ev=>{
        if(ev.pointerId!==id) return;
        if(!(ev.buttons&1)) {finish();return;}
        x=ev.clientX;y=ev.clientY;
        paint();
        if(dragged && !frame && !stop.signal.aborted) frame=requestAnimationFrame(scrollEdge);
      },flags);
      scroller.addEventListener("scroll",paint,flags);
      for (const type of ["pointerup","pointercancel","lostpointercapture"]) {
        window.addEventListener(type,ev=>{if(ev.pointerId===id) finish();},flags);
      }
      window.addEventListener("blur",finish,{once:true,signal:stop.signal});
    },true);
  }
  return {bind,mark,all};
})();

// Keep the active list usable at large text sizes and on very short windows.
// This measurement depends on the controls above/below the list, never on
// its row count. A fallback therefore cannot oscillate with its own height.
(() => {
  const main=document.querySelector("main");
  let lists=[],footers=[];
  let frame=0;
  function fit() {
    frame=0;
    const root=lists.find(node=>node.isConnected && !node.closest("[hidden]") && node.getClientRects().length);
    let flow=false;
    if (root) {
      const css=getComputedStyle(main);
      const top=root.getBoundingClientRect().top-main.getBoundingClientRect().top+main.scrollTop;
      let room=main.clientHeight-parseFloat(css.paddingBottom)-top;
      for(const pager of footers) {
        if (!pager.offsetHeight) continue;
        const style=getComputedStyle(pager);
        room-=pager.offsetHeight+parseFloat(style.marginTop)+parseFloat(style.marginBottom)
          +(parseFloat(getComputedStyle(pager.parentElement).rowGap)||0);
      }
      const local=root.matches(".inventory-scroll") && !root.closest(".map-browser");
      // Reserve a whole five-row list and the card insets. A pack also
      // keeps its header. Never base this on whether a list is open.
      const versionRail=root.matches("#modHits,#visualHits,#dataHits,#cfFilters:not([hidden]) ~ #mapRows");
      flow=room<(local ? 36 : versionRail ? 114 : root.id==="packHits" ? 262 : 80);
    }
    if (flow!==main.hasAttribute("data-single-flow")) {
      main.toggleAttribute("data-single-flow",flow);
      if (!flow) main.scrollTop=0;
    }
  }
  function schedule() {
    if (!frame && !document.hidden) frame=requestAnimationFrame(fit);
  }
  const changes=new ResizeObserver(schedule);
  function mount() {
    // The release bundle creates add-on, pack and media descendants on
    // first use. Subscribe only to panel mounting, not every row change.
    lists=[...main.querySelectorAll(
      "#skins,#coopDetails,#modHits,#visualHits,#dataHits,#packHits,#mapRows,#dataRows,#visualRows,#modRows,#mediaBody,#buildListScroll")];
    footers=main.querySelectorAll("#packPages,#visualPages,#modPages,#dataPages,#cfPager,#mediaPages,#mapUndo");
    for (const list of lists) window.HarborImages?.observePane(list);
    for (const target of [main,...lists,...footers,...main.querySelectorAll(
        "#contents,#identity,.coop-forms,.addon-heading,.mod-fields,.mod-summary,.addon-batch,.gallery-controls,#mapTools,#dataRequirement")])
      changes.observe(target);
  }
  const panels=new MutationObserver(mount);
  for (const panel of main.querySelectorAll("#mods,#visual,#worlds,#maps,#packCatalog,#mediaAlbum,#coop"))
    panels.observe(panel,{childList:true});
  mount();
  document.addEventListener("visibilitychange",schedule);
  window.addEventListener("harbor-pixel-ratio",schedule);
})();
