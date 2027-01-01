"use strict";

// Profile IDs survive renaming, sorting and moving to the recycle bin.
// Keep just square renditions locally, never the selected path or original.
const BuildCovers = (() => {
  const file = $("#buildCoverFile");
  const failed = "Не удалось сохранить обложку сборки.";
  const invalid = "Выбери GIF, PNG, JPG или WebP.";
  const pending = new Map();
  const reads = new WeakMap();
  const hero = $("#heroCover");
  let heroId;
  let database, target;

  function open() {
    if (!database) database = new Promise((resolve,reject) => {
      const req = indexedDB.open("bh4-build-covers",1);
      req.onupgradeneeded = () => req.result.createObjectStore("covers");
      req.onerror = req.onblocked = () => reject(failed);
      req.onsuccess = () => {
        req.result.onversionchange = () => { req.result.close(); database = null; };
        resolve(req.result);
      };
    }).catch(e => { database = null; throw e; });
    return database;
  }
  // Preserve the legacy 144px key so an upgrade never erases artwork.
  // Larger variants come directly from the user's crop, never by enlarging
  // an old miniature. Replace or remove all variants in one transaction.
  const sizes=[144,256,512];
  const key=(id,edge)=>edge===144 ? id : ["v2",id,edge];
  async function record(id, variants, edge=144) {
    const db = await open();
    return new Promise((resolve,reject) => {
      const tx = db.transaction("covers",variants === undefined ? "readonly" : "readwrite");
      const store = tx.objectStore("covers");
      let req;
      if (variants === undefined) req=store.get(key(id,edge));
      else for (const size of sizes) {
        const value=variants?.[size], index=key(id,size);
        if (value) store.put(value,index);
        else store.delete(index);
      }
      tx.oncomplete = () => resolve(req?.result);
      tx.onabort = () => reject(failed);
    });
  }

  const pendingPaint=new WeakMap(), recent=new Map(), watches=new WeakMap();
  function unwatch(slot) {
    watches.get(slot)?.();
    watches.delete(slot);
  }
  const removed=new MutationObserver(changes=>{
    for (const change of changes) for (const row of change.removedNodes) {
      const slot=!row.isConnected && row.querySelector?.(".mini-icon");
      if (!slot) continue;
      pendingPaint.delete(slot);
      reads.delete(slot);
      unwatch(slot);
    }
  });
  for (const list of [$("#library"),$("#deleted")]) removed.observe(list,{childList:true});

  const valid=(src,max)=>typeof src==="string" && src.length<max &&
    /^data:image\/png;base64,iVBORw0KGgo[A-Za-z0-9+/]+=*$/.test(src);
  function upgrade(slot, id) {
    const face=slot.querySelector(".cover-face");
    let revision=0;
    const stop=HarborImages.watch(slot,async edge=>{
      const ticket=++revision;
      const current=face.firstElementChild;
      const validRequest=()=>revision===ticket && watches.get(slot)===stop &&
        HarborImages.isVisible(slot) && face.firstElementChild===current;
      if (edge<=144 || !current?.naturalWidth || current.naturalWidth>=edge) return;
      const levels=edge<=256 ? [256] : [512,256];
      try {
        for (const level of levels) {
          const src=await record(id,undefined,level);
          if (!validRequest()) return;
          if (!valid(src,4*level*level*1.5+4096)) continue;
          const img=new Image();
          img.alt="";
          img.src=src;
          await img.decode();
          if (validRequest() && img.naturalWidth>current.naturalWidth) {
            current.replaceWith(img);
          }
          return;
        }
      } catch { /* Retain the decoded cover during a failed upgrade. */ }
    });
    watches.set(slot,stop);
  }
  function remember(id, src) {
    recent.delete(id);
    if (!src) return;
    recent.set(id,src);
    if (recent.size>40) recent.delete(recent.keys().next().value);
  }
  function paint(slot, src, id) {
    unwatch(slot);
    reads.delete(slot);
    const face = slot.querySelector(".cover-face");
    const clear = slot.querySelector(".cover-clear");
    const custom = valid(src,150000);
    pendingPaint.delete(slot);
    if (!custom) {
      if (clear) clear.hidden=true;
      if (slot === hero) slot.hidden=true;
      if (slot === hero) face.replaceChildren();
      else face.innerHTML = ic("cube");
      return;
    }
    if (face.firstElementChild?.getAttribute("src")===src) {
      upgrade(slot,id);
      return;
    }
    const image = new Image();
    image.alt = "";
    pendingPaint.set(slot,image);
    function commit() {
      if (pendingPaint.get(slot)!==image) return;
      pendingPaint.delete(slot);
      if (image.naturalWidth<=64) image.style.imageRendering="pixelated";
      face.replaceChildren(image);
      if (clear) clear.hidden=false;
      if (slot === hero) slot.hidden=false;
      upgrade(slot,id);
    }
    image.decoding="async";
    image.src=src;
    if (image.complete && image.naturalWidth) commit();
    else image.decode().then(commit,()=>{
      if (pendingPaint.get(slot)===image) paint(slot,null);
    });
  }

  // The home slot is reused even for two builds with the same display name.
  // A subsequent selection or committed save invalidates an older read.
  const coverReads = new Map();
  function load(slot, id) {
    if (recent.has(id)) {
      paint(slot,recent.get(id),id);
      return;
    }
    let read = coverReads.get(id);
    if (!read) {
      read=record(id).finally(()=>{ if (coverReads.get(id)===read) coverReads.delete(id); });
      coverReads.set(id,read);
    }
    reads.set(slot,read);
    read.then(src => {
      if (reads.get(slot) === read && src && slot.isConnected) {
        remember(id,src);
        paint(slot,src,id);
      }
    }).catch(() => { /* IndexedDB is optional. Leave the cube in place. */ })
      .finally(() => { if (reads.get(slot) === read) reads.delete(slot); });
  }
  function home(id) {
    if (id === heroId) return;
    if (heroId) paint(hero,null);
    heroId = id;
    if (id) load(hero,id);
  }

  function refresh(id, src) {
    coverReads.delete(id);
    remember(id,src);
    if (id === heroId) paint(hero,src,id);
    for (const row of document.querySelectorAll("#builds .build-row")) {
      if (row.dataset.profile === id) paint(row.querySelector(".mini-icon"),src,id);
    }
  }

  async function save(id, source) {
    const ticket = {};
    pending.set(id,ticket);
    let data = null;
    try {
      if (source) {
        const image = await window.BlockHarborRaster.decode(source);
        const w = image.naturalWidth, h = image.naturalHeight, size = Math.min(w,h);
        data={};
        const canvas = document.createElement("canvas");
        for (const edge of sizes) {
          const n=Math.min(edge,size);
          canvas.width=canvas.height=n;
          const context = canvas.getContext("2d");
          context.imageSmoothingEnabled = true;
          context.imageSmoothingQuality = "high";
          context.drawImage(image,(w-size)/2,(h-size)/2,size,size,0,0,n,n);
          data[edge]=canvas.toDataURL("image/png");
          if (size<=edge) break;
        }
      }
      if (pending.get(id) !== ticket) return;
      await record(id,data);
      if (pending.get(id) === ticket) refresh(id,data?.[144]);
    } catch (e) {
      if (pending.get(id) === ticket) report(e === failed || data || !source ? failed :
        typeof e === "string" ? e : invalid);
    } finally {
      if (pending.get(id) === ticket) pending.delete(id);
    }
  }
  file.onchange = () => {
    const id = target, source = file.files[0];
    target = null;
    file.value = "";
    if (source && id && model.profiles.some(p => p.id === id)) save(id,source);
  };
  file.oncancel = () => { target = null; };

  function mount(slot, p, archived) {
    const face = document.createElement("span");
    face.className = "cover-face";
    face.innerHTML = ic("cube");
    if (archived) slot.append(face);
    else {
      const pick = document.createElement("button"), clear = document.createElement("button");
      pick.type = clear.type = "button";
      pick.className = "cover-pick";
      pick.setAttribute("aria-label","Выбрать обложку сборки · "+p.name);
      pick.innerHTML = ic("upload");
      pick.prepend(face);
      pick.onclick = () => {
        if (!slot.isConnected) return;
        target = p.id;
        file.click();
      };
      clear.className = "cover-clear";
      clear.setAttribute("aria-label","Вернуть значок сборки · "+p.name);
      clear.hidden = true;
      clear.innerHTML = ic("close");
      clear.onclick = () => { pick.focus({preventScroll:true}); save(p.id,null); };
      slot.append(pick,clear);
    }
    // Do not open a transaction for every profile as soon as the grid
    // is created. Resize and scroll warm only the nearby square covers.
    const stop=HarborImages.watch(slot,()=>{
      stop();
      watches.delete(slot);
      load(slot,p.id);
    },true);
    watches.set(slot,stop);
  }
  function forget(id) {
    if (target === id) target = null;
    return save(id,null);
  }
  return {mount,home,forget};
})();
