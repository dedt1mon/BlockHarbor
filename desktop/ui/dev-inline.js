"use strict";

// One in-flow listbox. It owns no paths or installation commands. The editor
// commits to its existing form controls; a card can only remember a release ID.
const InlineVersions = (() => {
  const element=(name, cls, label)=>{
    const node=document.createElement(name);
    if (cls) node.className=cls;
    if (label) node.textContent=label;
    return node;
  };
  const t=value=>window.BlockHarborLanguage?.text(value) || value;
  const channels={release:"Релиз",beta:"Бета",alpha:"Альфа"};
  let turn;
  function close(focus=false, within=null) {
    const old=turn;
    if (!old || (within && !within.contains(old.trigger))) return;
    turn=null;
    old.observe?.disconnect();
    old.trigger.setAttribute("aria-expanded","false");
    old.trigger.removeAttribute("aria-controls");
    old.frame.remove();
    old.slot.classList.remove("choosing-version");
    if (focus && old.trigger.isConnected) old.trigger.focus({preventScroll:true});
  }
  function start(trigger,slot,editor=false) {
    const same=turn?.trigger===trigger;
    close();
    if (same) return;
    const box=element("div","inline-versions");
    box.id=editor ? "editorChoices" : "catalogChoices";
    box.dataset.userText="";
    box.tabIndex=0;
    box.setAttribute("role","listbox");
    box.setAttribute("aria-label",trigger.getAttribute("aria-label") ||
      trigger.labels?.[0]?.firstChild?.textContent.trim() || trigger.textContent || trigger.id);
    trigger.setAttribute("aria-controls",box.id);
    trigger.setAttribute("aria-expanded","true");
    slot.classList.add("choosing-version");
    const frame=editor ? box : element("div","version-frame");
    if (editor) slot.after(box);
    else {
      frame.append(box);
      slot.append(frame);
    }
    return turn={trigger,slot,box,editor,frame};
  }
  function paint(panel,items,selected,commit,autoFocus) {
    const {box}=panel;
    const rows=document.createDocumentFragment();
    const options=items.map((v,i)=>{
      const item=element("div","inline-version");
      item.id=box.id+"-"+i;
      item.dataset.index=i;
      item.dataset.version=v.id;
      if (v.channel) item.dataset.type=v.channel;
      if (v.recommended) item.dataset.recommended="";
      item.setAttribute("role","option");
      item.setAttribute("aria-selected",String(v.id===selected));
      if (v.disabled) item.setAttribute("aria-disabled","true");
      const label=element("bdi","",panel.editor ? v.name : "");
      if (!panel.editor) {
        if (v.recommended) item.append(element("i","recommend-star","★"));
        label.append(element("span","release-label",v.name));
      }
      item.append(label);
      if (v.tag) item.append(element("span","",v.tag));
      if (v.note) item.title=v.note;
      rows.append(item);
      return item;
    });
    box.replaceChildren(rows);
    let index=-1, search="", time=0;
    function move(i,step=1) {
      while (items[i]?.disabled) i+=step;
      const row=options[i];
      if (!row) return;
      options[index]?.removeAttribute("data-current");
      row.dataset.current="";
      box.setAttribute("aria-activedescendant",row.id);
      index=i;
      // Scroll only this box. scrollIntoView would also move the gallery.
      const inset=panel.editor ? parseFloat(getComputedStyle(box).paddingTop) : 0;
      const y=row.offsetTop-inset;
      if (y<box.scrollTop) box.scrollTop=y;
      else if (y+row.offsetHeight+2*inset>box.scrollTop+box.clientHeight)
        box.scrollTop=y+row.offsetHeight+2*inset-box.clientHeight;
    }
    function choose(i) {
      if (turn===panel && items[i] && !items[i].disabled) commit(items[i]);
    }
    box.onpointermove=()=>box.removeAttribute("data-keyboard");
    box.onclick=event=>{
      const row=event.target.closest("[role=option]");
      if (row) choose(Number(row.dataset.index));
    };
    box.onkeydown=event=>{
      const key=event.key;
      if (event.isComposing || event.ctrlKey || event.metaKey) return;
      const typing=key.length===1 && key!==" " && !event.altKey;
      if (!typing && !["Enter"," ","ArrowUp","ArrowDown","Home","End","PageDown","PageUp","F4"].includes(key)) return;
      event.preventDefault();
      event.stopPropagation();
      if (key==="F4" || (key==="ArrowUp" && event.altKey)) return close(true);
      if (key==="Enter" || key===" ") return choose(index);
      box.setAttribute("data-keyboard","");
      if (typing) {
        search=(event.timeStamp-time>800?"":search)+key.toLocaleLowerCase();
        time=event.timeStamp;
        return move(items.findIndex(v=>!v.disabled && v.name.toLocaleLowerCase().startsWith(search)));
      }
      const last=items.length-1;
      if (key==="Home") return move(0);
      if (key==="End") return move(last,-1);
      const step=key.endsWith("Up") ? -1 : 1;
      const jump=key.startsWith("Page") ? Math.max(1,Math.floor(box.clientHeight/options[0].offsetHeight)) : 1;
      move(Math.min(last,Math.max(0,index+step*jump)),step);
    };
    if (autoFocus) box.focus({preventScroll:true});
    move(Math.max(0,items.findIndex(v=>v.id===selected)));
  }

  const editor=document.getElementById("editor");
  const versions=document.getElementById("versions");
  const fieldOf=node=>node.closest?.("#editor.classic-create .pair select");
  function editorMenu(field) {
    if (!editor.open || field.disabled) return;
    field.focus({preventScroll:true}); // Finish deferred Minecraft options.
    const panel=start(field,versions,true);
    if (!panel) return;
    function populate() {
      if (turn!==panel) return;
      if (field.disabled || field.closest("[hidden]") || !field.options.length) return close();
      const options=Array.from(field.options).filter(o=>!o.hidden).map(o=>({
        id:o.value,name:o.dataset.type ? o.value : o.label,tag:o.dataset.label,channel:o.dataset.type,
        disabled:o.disabled || !o.value,option:o
      }));
      if (!options.some(v=>!v.disabled)) return close();
      paint(panel,options,field.value,v=>{
        const option=v.option;
        if (field.disabled || option.disabled || field.options[option.index]!==option) return;
        close(true);
        if (field.selectedIndex===option.index) return;
        field.selectedIndex=option.index;
        for (const name of ["input","change"]) field.dispatchEvent(new Event(name,{bubbles:true}));
      },true);
    }
    panel.observe=new MutationObserver(populate);
    panel.observe.observe(field,{subtree:true,childList:true,characterData:true,
      attributes:true,attributeFilter:["disabled","hidden","label","selected"]});
    populate();
  }
  // Intercept the press BEFORE Chromium's default base-select or legacy
  // WebView picker. Open after release, so resizing never changes click target.
  for (const name of ["pointerdown","mousedown"]) editor.addEventListener(name,event=>{
    if (event.button!==0 || !fieldOf(event.target)) return;
    event.preventDefault();
    event.stopPropagation();
  },true);
  editor.addEventListener("click",event=>{
    const field=fieldOf(event.target);
    if (!field) return;
    event.preventDefault();
    event.stopPropagation();
    editorMenu(field);
  },true);
  editor.addEventListener("keydown",event=>{
    const field=fieldOf(event.target);
    if (!field || event.isComposing || event.ctrlKey || event.metaKey ||
        !["Enter"," ","ArrowDown","ArrowUp","F4","Home","End","PageUp","PageDown"].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    editorMenu(field);
    if (turn?.editor && ["Home","End","PageUp","PageDown"].includes(event.key)) turn.box.onkeydown(event);
  },true);
  editor.addEventListener("close",()=>close(false,editor));
  editor.addEventListener("cancel",event=>{
    if (turn?.editor) {event.preventDefault(); close(true);}
  });
  editor.addEventListener("change",event=>{ if (fieldOf(event.target)) close(false,editor); });
  document.addEventListener("keydown",event=>{
    if (!turn || event.isComposing || event.key!=="Escape") return;
    event.preventDefault();
    event.stopPropagation();
    close(true);
  },true);
  document.addEventListener("click",event=>{
    if (turn && !turn.frame.contains(event.target) && !turn.trigger.contains(event.target)) close();
  },true);
  document.addEventListener("focusin",event=>{
    // A mouse press on the submit button must not move it out of the way.
    if (turn && !turn.editor && !turn.frame.contains(event.target) && !turn.trigger.contains(event.target)) close();
  });
  editor.addEventListener("keydown",event=>{
    if (turn?.editor && event.key==="Tab") {
      close(true);
      // Native Tab now advances from the originating control.
    }
  });

  // Native list records can omit dimensions already checked in Rust (mods,
  // ZIPs). Rich cached and publisher records must satisfy every declaration
  // on the same ID, never by combining two versions of a project.
  function compatible(v,target) {
    if (!v || typeof v.id!=="string" || !v.id || !Object.hasOwn(channels,v.kind)) return false;
    const {kind,game,loader}=target;
    if (v.projectType && v.projectType!==kind) return false;
    if (kind==="modpack" || v.games!=null) {
      if (!Array.isArray(v.games) || !v.games.length || (game && !v.games.includes(game))) return false;
    }
    if (v.loaders==null && (kind==="mod" || kind==="datapack")) return true;
    if (!Array.isArray(v.loaders)) return false;
    if (loader) return v.loaders.includes(loader);
    const allowed={
      modpack:["fabric","forge","neoforge","minecraft","vanilla"],
      resourcepack:["minecraft"],shader:["iris","optifine","canvas","vanilla"],
      datapack:["datapack"]
    };
    return v.loaders.some(id=>allowed[kind]?.includes(id));
  }
  function choices(rows,target) {
    const ids=new Set();
    const list=rows.filter(v=>compatible(v,target) && !ids.has(v.id) && ids.add(v.id));
    if (target.kind==="modpack")
      list.sort((a,b)=>(Date.parse(b.date)||0)-(Date.parse(a.date)||0) ||
        Number(b.kind==="release")-Number(a.kind==="release"));
    return list;
  }
  function showPin(slot,summary,note) {
    let pin=slot.querySelector(".inline-pin");
    if (!pin) {
      pin=element("div","inline-pin");
      pin.dataset.userText="";
      slot.append(pin);
    }
    pin.replaceChildren(element("bdi","","✓ "+summary));
    pin.title=note;
  }
  // File-based providers return one bounded page at a time. Page traversal
  // never submits a file. Escape and focus belong to the same global panel.
  function files(trigger,slot,{read,valid,choose,selected,offset}) {
    if (!valid() || interfaceLocked() || trigger.disabled) return;
    const panel=start(trigger,slot);
    if (!panel) return;
    const {box}=panel;
    const current=()=>turn===panel && valid();
    box.focus({preventScroll:true});
    async function page(at) {
      if (!current()) return;
      box.onclick=box.onkeydown=null;
      box.removeAttribute("aria-activedescendant");
      box.setAttribute("aria-busy","true");
      box.replaceChildren(element("div","version-message",t("Загружаем список версий…")));
      const entries=await read(at);
      if (!current()) return;
      box.removeAttribute("aria-busy");
      if (!entries.length) {
        box.replaceChildren(element("div","version-message",t("Совместимых версий нет.")));
        return;
      }
      box.scrollTop=0;
      const available=entries.filter(v=>v.file);
      const recommended=at===0 && (available.find(v=>v.channel==="release") ||
        available.find(v=>v.channel==="beta") || available[0]);
      if (recommended) recommended.recommended=true;
      paint(panel,entries,selected?.id || recommended?.id,item=>{
        if (!current()) return;
        if (item.page!=null) return page(item.page);
        close(true);
        showPin(slot,item.name+" · "+item.tag,item.note);
        choose(item,at);
      },false);
    }
    page(offset);
  }
  const controllers=new WeakMap();
  // Use the same cache and request as manual selection. Only warm visible tiles
  // with a bounded number of pending readers. An entirely local result may be
  // shown before the API returns, but is never authorization to install it.
  let observer, reading=0;
  const waiting=new Set();
  function warmNext() {
    while (reading<3 && waiting.size) {
      const row=waiting.values().next().value;
      waiting.delete(row);
      const card=controllers.get(row);
      if (!card?.current() || card.chosen) continue;
      reading++;
      card.initial().catch(()=>{}).finally(()=>{ reading--; warmNext(); });
    }
  }
  function watch(row) {
    observer ??= new IntersectionObserver(entries=>{
      for (const {isIntersecting,target} of entries) {
        if (isIntersecting) waiting.add(target);
        else waiting.delete(target);
      }
      warmNext();
    });
    observer.observe(row);
  }
  // Project membership is a hint to resolve the same default release as
  // install(). It cannot by itself disable a different release of this project.
  const installing=new WeakSet();
  function status(row,button,items,locked=false) {
    const card=controllers.get(row);
    const lookup=card && !card.chosen && !card.checked && Authors.installedProject(items,row.dataset.project);
    if (lookup && !card.checking) {
      card.checking=true;
      watch(row);
    }
    const local=card?.installed?.(card.chosen);
    Authors.installLabel(button,local,locked || !!lookup || installing.has(row));
    return local;
  }
  function bind(row,trigger,load,target,{valid,onPick,installed,seed}) {
    const slot=trigger.parentElement;
    const label=trigger.getAttribute("aria-label");
    const tile=target.kind==="modpack";
    let selected, suggested, authoritative=false, saved=0;
    const current=()=>row.isConnected && !row.closest("[hidden],[inert]") && valid();
    function option(v,recommended) {
      const subtitle=tile ?
        [target.game || v.games[0],v.loaders.map(id=>loaders[id] || id).join(", ")] :
        [v.loaders?.join(", "),Authors.date(v.date)];
      const channel=t(channels[v.kind]);
      const name=v.number || v.name || v.id;
      const note=[v.name,...subtitle,channel].filter(Boolean).join(" · ");
      const extras=tile ? subtitle : [];
      return {id:v.id,channel:v.kind,recommended:v.id===recommended?.id,name:[name,...extras].filter(Boolean).join(" · "),
        tag:(installed?.(v) ? t("Установлен")+" · " : "")+channel,note,version:v};
    }
    function pick(item) {
      if (!current() || !compatible(item.version,target)) return;
      selected=item.version;
      row.dataset.picked=item.id;
      const summary=item.name+" · "+(tile ? item.tag : t(channels[item.channel]));
      trigger.setAttribute("aria-label",label+" · "+summary);
      if (!tile) {
        showPin(slot,summary,item.note);
      }
      close(true);
      onPick(item.version,summary,item.recommended);
    }
    function latest(list) {
      return list.find(v=>v.kind==="release") || list.find(v=>v.kind==="beta");
    }
    function preferred(list) {
      return latest(list) || list[0];
    }
    function suggest(rows,live=false) {
      if (selected || !tile || (!live && authoritative)) return;
      const next=preferred(choices(rows,target));
      if (!next) return;
      authoritative=live;
      if (next.id===suggested?.id && next.kind===suggested.kind && next.number===suggested.number) return;
      suggested=next;
      const summary=option(next,next);
      trigger.setAttribute("aria-label",label+" · ★ "+summary.name+" · "+summary.tag);
      onPick(next,summary.name,true);
    }
    function message(panel,value) {
      panel.box.removeAttribute("aria-busy");
      panel.box.replaceChildren(element("div","version-message",value));
    }
    async function open(response) {
      if (trigger.disabled || !current() || interfaceLocked()) return;
      const panel=start(trigger,slot);
      if (!panel) return;
      panel.box.setAttribute("aria-busy","true");
      panel.box.focus({preventScroll:true});
      const progress=setTimeout(()=>{
        if (turn===panel) message(panel,t("Загружаем список версий…"));
      },90);
      try {
        const result=response || await load();
        if (turn!==panel || !current()) return;
        const list=choices(result.versions,target);
        if (!list.length) return message(panel,t("Совместимых версий нет."));
        panel.box.removeAttribute("aria-busy");
        const recommended=preferred(list);
        if (!tile && !selected) {
          suggested=latest(list);
          card.checked=true;
          if (installed) onPick();
        }
        paint(panel,list.map(v=>option(v,recommended)),selected?.id || recommended?.id,pick,false);
      } catch (e) {
        if (turn===panel) message(panel,e?.message || String(e));
      } finally { clearTimeout(progress); }
    }
    trigger.onclick=()=>open();
    trigger.onkeydown=event=>{
      if (event.key==="ArrowDown" || event.key==="ArrowUp") {
        event.preventDefault();
        open();
      }
    };
    async function resolve() {
      if (!current() || interfaceLocked()) return;
      const chosen=selected, pin=chosen || (tile && suggested), stamp=++saved;
      const result=await load(true);
      if (stamp!==saved || !current() || chosen!==selected || interfaceLocked()) return;
      const list=choices(result.versions,target);
      const exact=pin ? list.find(v=>v.id===pin.id && v.kind===pin.kind) : latest(list);
      // A withdrawn pin must never turn into the new automatic candidate.
      // Keep an alpha opt-in (only an explicit user selection allows it).
      if (!exact || !chosen && exact.kind==="alpha") {
        if (!turn) await open(result);
        return;
      }
      if (!tile && !chosen) suggested=exact;
      if (installed?.(exact)) return;
      return exact;
    }
    const card={resolve,current,suggest,installed,get chosen(){return selected || (!tile && suggested);},
      async initial() {
        if (!tile) {
          try {
            const result=await load(true);
            if (current() && !selected) suggested=latest(choices(result.versions,target));
          } finally {
            observer.unobserve(row);
            card.checking=false;
            card.checked=true;
            if (installed && current()) onPick();
          }
          return;
        }
        try {
          const result=await load("preview");
          if (!current()) return;
          if (result?.versions?.length) suggest(result.versions);
          if (!selected && !suggested) {
            const fresh=await load(true);
            if (current()) suggest(fresh.versions,true);
          }
        } finally {
          if (suggested || selected || !row.isConnected) observer.unobserve(row);
        }
      }
    };
    controllers.set(row,card);
    if (tile) {
      if (Array.isArray(seed)) suggest(seed);
      if (!suggested) watch(row);
    }
  }
  function reset(row) {
    close(false,row);
    observer?.unobserve(row);
    waiting.delete(row);
    row.querySelector(".inline-pin")?.remove();
    controllers.delete(row);
  }
  async function install(row,control,run,refresh) {
    if (control.disabled || installing.has(row)) return;
    installing.add(row);
    control.disabled=true;
    try {
      const version=await controllers.get(row)?.resolve();
      if (version) await run(version);
    } catch(error) {
      if (row.isConnected) DownloadDock.warn(error,"packVersion");
    } finally {
      installing.delete(row);
      if (row.isConnected) refresh(row);
    }
  }
  return {close,bind,reset,choices,install,status,files,
    suggest(row,rows) {
      const card=controllers.get(row);
      if (card?.current()) card.suggest(rows,true);
    },
    chosen:row=>controllers.get(row)?.chosen,
    resolve:row=>controllers.get(row)?.resolve(),
    active:root=>!!turn && root.contains(turn.trigger)};
})();
