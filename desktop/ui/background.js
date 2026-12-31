"use strict";

// The custom panorama belongs to this WebView profile. It is independent
// of the season used for the window, shortcuts and launcher palette.
(() => {
  // Check dimensions before decoding. Store only a newly typed raster,
  // never a filename, a URL, or the caller-supplied MIME type.
  const invalid = "Выбери GIF, PNG, JPG или WebP.";
  const tooLarge = "Файл слишком большой. Выбери изображение до 16 МиБ.";
  const tooMany = "Уменьши размер изображения или длительность GIF.";
  const failed = "Не удалось сохранить фон на этом устройстве.";
  const check = (w,h) => {
    if (!w || !h) throw invalid;
    if (w>4096 || h>4096 || w*h>8388608) throw tooMany;
  };
  function inspect(bytes) {
    const u = new Uint8Array(bytes), view = new DataView(bytes);
    const tag = (pos,n) => String.fromCharCode(...u.subarray(pos,pos+n));
    const word = i => view.getUint16(i,true);
    const dword = i => view.getUint32(i,true);
    if (u.length<13) throw invalid;
    if (tag(0,6)==="GIF87a" || tag(0,6)==="GIF89a") {
      const w=word(6),h=word(8);
      check(w,h);
      const palette = flags => (flags&128) ? 6 << (flags&7) : 0;
      let pos=13+palette(u[10]), frames=0;
      while (pos<u.length) {
        const marker=u[pos++];
        if (marker===59 && frames) return ["image/gif",frames>1];
        if (marker===44) {
          if (++frames>480 || frames*w*h>200000000) throw tooMany;
          const fw=word(pos+4),fh=word(pos+6);
          if (!fw || !fh || fw+word(pos)>w || fh+word(pos+2)>h) throw invalid;
          pos+=10+palette(u[pos+8]); // descriptor + palette + LZW code size
        } else if (marker===33) pos++; // extension label
        else throw invalid;
        while (pos<u.length && u[pos]) pos+=1+u[pos];
        pos++;
      }
    } else if (view.getUint32(0)===0x89504e47 && view.getUint32(4)===0x0d0a1a0a &&
               tag(12,4)==="IHDR") {
      check(view.getUint32(16),view.getUint32(20));
      for (let i=8;i+12<=u.length;i+=12+view.getUint32(i)) {
        if (tag(i+4,4)==="acTL") throw invalid;
        if (tag(i+4,4)==="IDAT") return ["image/png",false];
      }
    } else if (u[0]===255 && u[1]===216) {
      let pos=2;
      while (pos<u.length && u[pos]===255) {
        while (u[pos]===255) pos++;
        const marker=u[pos++], size=view.getUint16(pos);
        if (size<2 || pos+size>u.length || marker===218) throw invalid;
        if ([192,193,194].includes(marker)) {
          check(view.getUint16(pos+5),view.getUint16(pos+3));
          return ["image/jpeg",false];
        }
        pos+=size;
      }
    } else if (tag(0,4)==="RIFF" && tag(8,4)==="WEBP") {
      const kind=tag(12,4);
      if (kind==="VP8X" && !(u[20]&2)) check(1+word(24)+u[26]*65536,1+word(27)+u[29]*65536);
      else if (kind==="VP8L") check(1+(dword(21)&16383),1+((dword(21)>>>14)&16383));
      else if (kind==="VP8 ") check(word(26)&16383,word(28)&16383);
      else throw invalid;
      return ["image/webp",false];
    }
    throw invalid;
  }
  function dataUrl(blob) {
    return new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result);
      reader.onerror=()=>reject(invalid);
      reader.readAsDataURL(blob);
    });
  }
  async function decode(input) {
    if (!(input instanceof Blob) || !input.size) throw invalid;
    if (input.size>16*1024*1024) throw tooLarge;
    const bytes=await input.arrayBuffer();
    const [type,animated]=inspect(bytes);
    const blob=new Blob([bytes],{type});
    const img=new Image();
    img.alt="";
    img.decoding="async";
    img.src=await dataUrl(blob);
    await img.decode();
    check(img.naturalWidth,img.naturalHeight);
    return {img,blob,animated};
  }
  // Build covers use the same decoder and limits as the panorama.
  window.BlockHarborRaster = Object.freeze({decode:async input=>(await decode(input)).img});

  // Stored custom imagery is still restored immediately when enabled.
  // This hint only controls scheduling. IndexedDB remains authoritative and
  // is also checked on older installations with no hint, after first paint.
  const hint="bh4:background:active";
  window.mountBackdrop=function mountBackdrop() {
    const byId = id => document.getElementById(id);
    const scene = byId("harborScene"), preview = byId("backdropPreview");
    const tabs = [byId("seasonTitle"), byId("customTitle"), byId("iconsTitle")];
    const icons = byId("dashboardIcons");
    const presets = byId("seasonPresets"), panel = byId("customBackdrop");
    const today = document.querySelector(".season-auto");
    const file = byId("backdropFile"), pick = byId("backdropPick");
    const remove = byId("backdropRemove");
    const home = document.createElement("div");
    home.id = "customHarbor";
    home.setAttribute("aria-hidden","true");
    home.hidden = true;
    scene.after(home);

    const clip = n => Math.min(1,Math.max(0,n));
    function normalized(crop) {
      return {
        x:Number.isFinite(crop?.x) ? clip(crop.x) : .5,
        y:Number.isFinite(crop?.y) ? clip(crop.y) : .5,
        zoom:Number.isFinite(crop?.zoom) ? Math.min(4,Math.max(1,crop.zoom)) : 1
      };
    }
    // A fraction of the overflow keeps all four edges reachable even when
    // the user resizes the window. Retain the original animation and pixels.
    function place(frame,{x,y,zoom}) {
      frame.style.width=frame.style.height=100*zoom+"%";
      frame.style.objectPosition=x*100+"% "+y*100+"%";
      frame.style.left=x*(1-zoom)*100+"%";
      frame.style.top=y*(1-zoom)*100+"%";
    }
    async function load(input,saved) {
      const {img,blob,animated}=await decode(input);
      const crop=normalized(saved);
      function frame(freeze) {
        if (!freeze || !animated) return img.cloneNode();
        const poster=document.createElement("canvas");
        // Freeze at the checked source resolution, before crop/zoom. A
        // fixed 1440px poster was visibly softer than the playing GIF.
        poster.width=img.naturalWidth;
        poster.height=img.naturalHeight;
        poster.getContext("2d").drawImage(img,0,0);
        return poster;
      }
      const mounted=new WeakMap();
      function show(freeze) {
        freeze=animated && freeze;
        for (const target of draft ? [home] : [home,preview]) {
          const current=mounted.get(target);
          if (current && current.node===target.firstChild && current.freeze===freeze) {
            // Re-cropping the original keeps the same image, including its GIF clock.
            place(current.node,crop);
            continue;
          }
          const node=frame(freeze);
          place(node,crop);
          target.replaceChildren(node);
          mounted.set(target,{node,freeze});
        }
      }
      return {blob,animated,show,frame,crop,aspect:img.naturalWidth/img.naturalHeight};
    }

    // Use one small database scoped to the app origin. A replacement and
    // the selected mode commit together, or the old backdrop remains intact.
    const open = new Promise((resolve,reject)=>{
      const request=indexedDB.open("bh4-background",1);
      request.onupgradeneeded=()=>request.result.createObjectStore("panorama");
      request.onerror=request.onblocked=()=>reject(failed);
      request.onsuccess=()=>{
        request.result.onversionchange=()=>request.result.close();
        resolve(request.result);
      };
    });
    async function settings(write) {
      const db=await open;
      return new Promise((resolve,reject)=>{
        const tx=db.transaction("panorama",write ? "readwrite" : "readonly");
        const store=tx.objectStore("panorama");
        const image=write ? undefined : store.get("image");
        const enabled=write ? undefined : store.get("enabled");
        const crop=write ? undefined : store.get("crop");
        if (write) {
          if (write.blob) store.put(write.blob,"image");
          if (write.crop) store.put(write.crop,"crop");
          if (write.remove) {
            store.delete("image");
            store.delete("crop");
          }
          store.put(write.enabled,"enabled");
        }
        tx.onabort=()=>reject(failed);
        tx.oncomplete=()=>{
          try { localStorage.setItem(hint,(write ? write.enabled : enabled?.result) ? "1" : "0"); } catch {}
          resolve({image:image?.result,enabled:enabled?.result,crop:crop?.result});
        };
      });
    }

    const head=today.parentElement, box=preview.parentElement;
    const edit=byId("backdropEdit"), actions=byId("backdropActions"), commit=byId("backdropCommit");
    const controls=byId("backdropCrop"), zoom=byId("backdropZoom"), reset=byId("backdropReset");
    const cancel=byId("backdropCancel"), save=byId("backdropSave");
    let iconTab=false, custom=false, image, changed=false, busy=false, modified=false;
    let draft, crop, drag;
    head.append(commit);
    // Fit an integer number of dashes around the rounded outline so the
    // last dash meets the first with the same gap at every window width.
    const outline=box.querySelector(".backdrop-outline rect");
    new ResizeObserver(([{contentRect:{width,height}}])=>{
      if (!width || !height) return;
      const perimeter=2*(width+height-4)-(8-2*Math.PI)*10;
      outline.setAttribute("pathLength",String(11*Math.max(1,Math.round(perimeter/11))));
    }).observe(outline.ownerSVGElement);
    // Reuse the latest actual hero aspect, including its smaller welcome mode.
    // A quick settings click can hide Home before this observer
    // delivers any non-zero box. Seed the crop from the painted canvas.
    if (scene.dataset.panorama && scene.width && scene.height)
      preview.style.aspectRatio=String(scene.width/scene.height);
    new ResizeObserver(([entry])=>{
      const {width,height}=entry.contentRect;
      if (width && height) preview.style.aspectRatio=String(width/height);
    }).observe(scene.parentElement);
    function lock(on) {
      busy=on;
      for (const control of [edit,pick,remove,save,cancel,zoom,reset]) control.disabled=busy;
    }
    function report(problem) {
      DownloadDock.warn([tooLarge,tooMany,failed].includes(problem) ? problem : invalid,"background");
    }
    function render() {
      for (const [index,tab] of tabs.entries()) {
        const current=index===(iconTab ? 2 : custom ? 1 : 0);
        tab.setAttribute("aria-selected",String(current));
        tab.tabIndex=current ? 0 : -1;
      }
      presets.hidden=today.hidden=custom || iconTab;
      panel.hidden=!custom || iconTab;
      icons.hidden=!iconTab;
      const enabled=!!(custom && image);
      const editing=!!(custom && draft);
      const slot=image ? head : box;
      if (slot!==actions.parentElement) slot.append(actions);
      actions.hidden=!custom || editing || iconTab;
      controls.hidden=commit.hidden=!editing || iconTab;
      byId("backdropBlank").hidden=!!image || editing;
      if (image || editing) pick.removeAttribute("aria-describedby");
      else pick.setAttribute("aria-describedby","backdropFormats");
      edit.hidden=remove.hidden=!image;
      preview.hidden=!(enabled || editing);
      home.hidden=!enabled;
      scene.hidden=enabled;
      if (!enabled) home.replaceChildren();
      if (!enabled && !editing) preview.replaceChildren();
      HarborArt.replaceScene(enabled ? image : null);
    }
    function tab(index) {
      // Icon controls do not switch off a saved GIF, discard an unfinished crop
      // or update the active backdrop record.
      iconTab=index===2;
      if (iconTab) {render(); return;}
      const next=index===1;
      changed=true;
      DownloadDock.clearAlert("background");
      if (!next && draft && !busy) discard();
      custom=next;
      render();
      settings({enabled:custom}).catch(report);
    }
    tabs.forEach((button,i)=>{
      button.onclick=()=>tab(i);
      button.onkeydown=event=>{
        if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
        event.preventDefault();
        event.stopPropagation();
        const n=tabs.length,step=document.dir==="rtl"?-1:1;
        const index=event.key==="Home" ? 0 : event.key==="End" ? n-1 :
          (i+n+(event.key==="ArrowLeft"?-step:step))%n;
        tabs[index].focus();
        tab(index);
      };
    });
    function refresh() {
      place(preview.firstChild,crop);
      zoom.value=String(Math.round(crop.zoom*100));
      byId("backdropScale").textContent=zoom.value+"%";
      zoom.setAttribute("aria-valuetext",zoom.value+"%");
      zoom.style.setProperty("--fill",((Number(zoom.value)-100)/3)+"%");
    }
    function begin(next) {
      draft=next;
      crop=normalized(next.crop);
      preview.tabIndex=0;
      preview.setAttribute("role","group");
      preview.setAttribute("aria-label","Фон главной страницы");
      preview.setAttribute("aria-describedby","backdropHint");
      const motion=byId("harborMotion").getAttribute("aria-pressed");
      preview.replaceChildren(next.frame(motion==="false" ||
        (motion===null && matchMedia("(prefers-reduced-motion: reduce)").matches)));
      DownloadDock.clearAlert("background");
      render();
      refresh();
      preview.focus({preventScroll:true});
      controls.scrollIntoView({block:"nearest"});
    }
    function discard() {
      draft=crop=drag=undefined;
      preview.replaceChildren();
      for (const attr of ["tabindex","role","aria-label","aria-describedby"]) preview.removeAttribute(attr);
      DownloadDock.clearAlert("background");
    }
    function overflow(scale) {
      const {width,height}=preview.getBoundingClientRect();
      const w=Math.max(width,height*draft.aspect)*scale;
      return {x:Math.max(0,w-width),y:Math.max(0,w/draft.aspect-height)};
    }
    function move(origin,dx,dy) {
      const gap=overflow(crop.zoom);
      crop.x=gap.x>.001 ? clip(origin.x-dx/gap.x) : .5;
      crop.y=gap.y>.001 ? clip(origin.y-dy/gap.y) : .5;
      refresh();
    }
    preview.onpointerdown=e=>{
      if (!draft || busy || !e.isPrimary || e.button!==0) return;
      drag={...crop,px:e.clientX,py:e.clientY,id:e.pointerId};
      preview.setPointerCapture(e.pointerId);
    };
    preview.onpointermove=e=>{
      if (drag && !busy && drag.id===e.pointerId) move(drag,e.clientX-drag.px,e.clientY-drag.py);
    };
    preview.onlostpointercapture=()=>{drag=undefined;};
    preview.onkeydown=e=>{
      if (!draft || busy) return;
      const step=e.shiftKey ? 32 : 8;
      const delta={ArrowLeft:[-step,0],ArrowUp:[0,-step],ArrowRight:[step,0],ArrowDown:[0,step]}[e.key];
      if (!delta) return;
      e.preventDefault();
      e.stopPropagation();
      move(crop,...delta);
    };
    zoom.oninput=()=>{
      if (!draft || busy) return;
      // Zoom around the current selection, even if it was panned off centre.
      const from=overflow(crop.zoom), ratio=Number(zoom.value)/100/crop.zoom;
      crop.zoom=Number(zoom.value)/100;
      const to=overflow(crop.zoom);
      for (const axis of ["x","y"])
        crop[axis]=to[axis]>.001 ? clip(.5+(crop[axis]-.5)*from[axis]*ratio/to[axis]) : .5;
      refresh();
    };
    reset.onclick=()=>{crop=normalized();refresh();};
    cancel.onclick=()=>{
      discard();
      render();
      (image ? edit : pick).focus({preventScroll:true});
    };
    head.parentElement.addEventListener("keydown",e=>{
      if (e.key==="Escape" && draft && !busy) {
        e.preventDefault();
        e.stopPropagation();
        cancel.click();
      }
    });
    async function commitChange(next) {
      if (busy) return;
      lock(true);
      changed=true;
      DownloadDock.clearAlert("background");
      try {
        await settings({blob:next!==image && next?.blob,crop:next ? crop : null,
          remove:!next,enabled:custom && !!next});
        modified=true;
        image=next;
        if (next) Object.assign(next.crop,crop);
        discard();
      } catch {
        // The IndexedDB transaction was aborted. Restore the last committed
        // preview and keep the warning visible after the draft is discarded.
        if (draft) discard();
        report(failed);
      }
      finally {
        lock(false);
        render();
        if (!draft && !iconTab) (custom ? (image ? edit : pick) : tabs[0]).focus({preventScroll:true});
      }
    }
    edit.onclick=()=>begin(image);
    save.onclick=()=>commitChange(draft);
    remove.onclick=()=>commitChange(null);
    pick.onclick=()=>file.click();
    file.onchange=async()=>{
      const chosen=file.files[0];
      file.value="";
      if (!chosen || busy || draft) return;
      lock(true);
      DownloadDock.clearAlert("background");
      try {
        const next=await load(chosen);
        if (custom) begin(next);
      } catch(problem) { report(problem); }
      finally { lock(false); }
    };

    settings().then(async saved=>{
      if (!saved.image) return;
      const next=await load(saved.image,saved.crop);
      if (modified) return;
      image=next;
      if (!changed) custom=saved.enabled===true;
      render();
    }).catch(problem=>{
      // Disabled site storage must not prevent use of the seasonal defaults.
      if (custom) report(problem);
    });
  };
  let enabled=false;
  try { enabled=localStorage.getItem(hint)==="1"; } catch {}
  if (enabled || page==="settings" || !document.documentElement.hasAttribute("data-split-tools"))
    ensureBackdrop();
})();
