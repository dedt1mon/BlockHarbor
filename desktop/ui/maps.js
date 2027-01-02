"use strict";

// Catalog records and local saves travel through the existing worlds IPC.
// No path, download address or loader parameter comes from the page.
const Maps = (() => {
  const call = (id,action,fields={}) => invoke("worlds",{id,op:{action,...fields}});
  const visible = id => !!id && page==="maps" && active()?.id===id;
  const tr = key => window.BlockHarborLanguage?.text(key) || key;
  const category = item => item.category || (item.project==="OneBlock" ? "survival" : "parkour");
  const genre = item => ({survival:"Выживание", parkour:"Паркур", adventure:"Приключения"})[category(item)];
  const pending = new Set();
  const pageSize=20;
  let current, data, browsing=false, catalogPage=0;
  let started=false, refreshing=false, managedOpened=false, interacted=false;
  const hidden=()=>window.LauncherActivity?.hidden ?? document.hidden;
  let refreshTimer, nextCheck=0;
  function node(tag,css,text) {
    const out=document.createElement(tag);
    if (css) out.className=css;
    if (text) out.textContent=text;
    return out;
  }
  // The Rust catalog supplies validated PNGs, never a remote image URL.
  // A bundled avatar remains available when a release has no thumbnail.
  const artwork = item => {
    if (typeof item.icon==="string" && item.icon.startsWith("data:image/png;base64,")) return item.icon;
    if (!browsing) return null;
    if (Number.isSafeInteger(item.curseProject) && item.curseProject>0) {
      const ext=({71671:"jpg",307740:"gif",674973:"gif",872580:"jpg",
        1205928:"jpg",1598798:"jpg",1606883:"gif"})[item.curseProject] || "png";
      return "map-cf-"+item.curseProject+"."+ext;
    }
    if (["Parkour Paradise","Parkour Pyramid","Parkour Spiral","Dimension Parkour"].includes(item.project))
      return "map-"+item.project.toLowerCase().replace(" ","-")+".png";
    return null;
  };
  function terrain(item) {
    return ({"Simple and Basic SkyBlock":"island","OneBlock":"island","Parkour Spiral":"tower","Parkour Pyramid":"sand",
      "Parkour Paradise":"hill","Dimension Parkour":"gate"})[item.project || item.folder] || "hill";
  }
  function symbol(item,owner) {
    const badge=node("span","map-symbol");
    badge.setAttribute("aria-hidden","true");
    const fallback=(target=badge)=>{
      const currentItem=target.currentMap || (owner ? owner() : item);
      target.dataset.terrain=terrain(currentItem);
      target.replaceChildren(node("span"));
    };
    const src=artwork(item);
    if (src) {
      const image=node("img");
      image.alt="";
      image.decoding="async";
      image.onerror=()=>{
        // A queued error must not replace the next page's valid cover.
        // Reused images can move between fixed badges. The original
        // owner may already be showing a different, valid picture.
        if (image.complete && !image.naturalWidth && image.parentElement)
          fallback(image.parentElement);
      };
      image.src=src;
      badge.append(image);
    } else fallback();
    return badge;
  }
  // A world may have a large icon.png. Ask Rust for at most one visible
  // batch at a time and update the badge alone, never a focused rename field.
  const observers=new Set(), waiting=new Map(), previews=new Map();
  const watch={disconnect(){ for (const stop of observers) stop(); observers.clear(); }};
  let loadingIcons=false;
  function saveBadge(item) {
    const prior=previews.get(item);
    const badge=symbol(prior?.src?{...item,icon:prior.src}:item);
    if (!item.icon) observers.add(HarborImages.watch(badge,size=>{
      const edge=Math.min(256,size);
      if ((previews.get(item)?.edge || 0)>=edge) return;
      waiting.set(badge,{item,edge});
      queueMicrotask(paintIcons);
    },true));
    return badge;
  }
  async function paintIcons() {
    if (loadingIcons || hidden() || browsing || !visible(current)) return;
    loadingIcons=true;
    try {
      while (waiting.size && !hidden() && !browsing && visible(current)) {
        const id=current, rows=data.worlds, targets=[];
        let edge;
        for (const [badge,job] of waiting) {
          if (!HarborImages.isVisible(badge)) { waiting.delete(badge); continue; }
          edge??=job.edge;
          if (job.edge!==edge) continue;
          waiting.delete(badge);
          targets.push([badge,job.item]);
          if (targets.length===(edge>96?6:pageSize)) break;
        }
        if (!targets.length) break;
        const worlds=targets.map(([,item])=>item.folder);
        let icons;
        try { icons=(await call(id,"mapIcons",{worlds,edge}))?.icons; }
        catch { continue; }
        if (!icons || data?.worlds!==rows || browsing || !visible(id)) continue;
        await Promise.all(targets.map(async ([badge,item])=>{
          if (!HarborImages.isVisible(badge) || (waiting.get(badge)?.edge||0)>edge) return;
          const src=icons[item.folder];
          if (typeof src!=="string" || src.length>512*1024 || !src.startsWith("data:image/png;base64,")) return;
          if (previews.get(item)?.src!==src) {
            if (!await HarborImages.swap(badge,src)) return;
            delete badge.dataset.terrain;
          }
          if (data?.worlds!==rows) return;
          previews.delete(item);
          previews.set(item,{edge,src});
          let total=0;
          for (const row of previews.values()) total+=row.src.length;
          while (previews.size>64 || total>8*1024*1024) {
            const key=previews.keys().next().value;
            total-=previews.get(key).src.length;
            previews.delete(key);
          }
        }));
      }
    } finally { loadingIcons=false; }
  }
  let number, locale, edit;
  // A save is a playable world. Only unlocked worlds can be picked, and
  // the only group edit is a reversible move to the native world trash.
  const removed=new Map(), writing=new Set(), picked=new Set();
  const editable=item=>!item.locked && !writing.has(current);
  function mapSelection(shown) {
    const items=shown.map(({folder,locked})=>({file:folder,locked}));
    addonSelection("map",items,picked,{editable});
  }
  function action(label,op,style="") {
    const btn=node("button","btn "+style,label);
    btn.type="button";
    btn.onclick=op;
    return btn;
  }
  async function moveWorlds(id,op,items) {
    // Keep every successful move's opaque token, including partial batches.
    // An occupied name during recovery leaves its token available for retry.
    const history=removed.get(id)||[], batch=op==="trash"?new Map():history.at(-1);
    let error, changed=false;
    for (const {folder,name,token} of items) {
      if (job?.cancelling) break;
      try {
        if (op==="trash") {
          const {restore}=await call(id,"trash",{world:folder});
          if (!batch.size) {
            history.push(batch);
            removed.set(id,history);
          }
          batch.set(restore,{name,folder,token:restore});
        } else {
          await call(id,"recover",{token});
          batch.delete(token);
          if (!batch.size) {
            history.pop();
            if (!history.length) removed.delete(id);
          }
        }
        changed=true;
      } catch(e) { error??=e; }
    }
    // Datapacks live inside saves. Even a partly successful batch changes
    // their total. The open Worlds view refreshes it in reloadTargets().
    if (changed && page!=="worlds") {
      if (visible(id)) window.Classic?.refreshDatapacks(id);
      else window.Classic?.refreshCounts(id,"maps","datapacks");
    }
    if (error) throw error;
    return true;
  }
  async function change(id,op,items) {
    if (!visible(id) || browsing || !items.length || writing.has(id) || items.some(item=>item.locked)) return;
    writing.add(id);
    picked.clear();
    render();
    try {
      await queueAddon(id,["manageMap"],async()=>{
        const stage=op==="trash"?"Удалить мир":"Восстановить";
        const done=await foreground("worlds",id,stage,()=>moveWorlds(id,op,items));
        if (visible(id)) {
          if (!browsing && op!=="trash" && done) $("#mapSearch").value="";
          await loadWorlds(id);
        } else if (page==="worlds" && active()?.id===id) await Worlds.reloadTargets(id);
      });
    } finally {
      writing.delete(id);
      if (visible(id)) render();
    }
  }
  // Keep one disclosure inside its save's row. A detached row, changed
  // profile, search or newer request invalidates every old callback.
  let shelf;
  function backupsButton(id,item,card) {
    const world=item.folder;
    const toggle=action("",show,"map-backups");
    toggle.append(Authors.glyph("backup"),node("span","",tr("Резервные копии")));
    toggle.setAttribute("aria-label",tr("Резервные копии"));
    toggle.setAttribute("aria-expanded","false");
    toggle.disabled=writing.has(id);
    async function show() {
      if (shelf?.toggle===toggle) { shelf.close(); return; }
      if (!card.isConnected || browsing || !visible(id) || writing.has(id)) return;
      edit?.cancel(false);
      shelf?.close();
      const panel=node("div","world-copies");
      panel.setAttribute("role","gridcell");
      const status=node("p","","");
      status.setAttribute("role","status");
      const header=node("div","copy-head");
      const create=action(tr("Создать копию"),event=>run(event,"backup"),"copy-create");
      create.prepend(Authors.glyph("backup"));
      const dismiss=action("",()=>close(true),"copy-close");
      dismiss.append(Authors.glyph("close"));
      dismiss.setAttribute("aria-label",tr("Закрыть"));
      const rows=node("div","copy-list");
      header.append(create,dismiss);
      toggle.hidden=true;
      toggle.after(header);
      panel.append(status,rows);
      card.append(panel);
      toggle.setAttribute("aria-expanded","true");
      const state=shelf={world,toggle,close,sync,gameChanged};
      const live=()=>shelf===state && panel.isConnected && visible(id) && !browsing;
      let locked=true,processing=false,observingGame=!!gameFor(id),generation=0;
      const playing=()=>locked || !!gameFor(id);
      function sync() {
        dismiss.disabled=processing;
        create.disabled=processing || playing() || writing.has(id);
        for (const button of rows.querySelectorAll("button")) button.disabled=create.disabled;
      }
      function gameChanged(){
        const now=!!gameFor(id);
        if (now===observingGame) return;
        observingGame=now;
        if (!now && !processing) read();
        else sync();
      }
      const dates=new Intl.DateTimeFormat(document.documentElement.lang || "ru",
        {dateStyle:"medium",timeStyle:"medium"});
      const stamp=entry=>[dates.format(entry.created),entry.bytes>0?size(entry.bytes):"",
        entry.kind==="restore"?tr("Перед восстановлением"):
        entry.kind==="live"?tr("Во время игры"):
        entry.kind==="manual"?tr("Ручная копия"):""].filter(Boolean).join(" · ");
      function close(focus=false) {
        if (shelf!==state) return;
        shelf=null;
        panel.remove();
        header.remove();
        toggle.hidden=false;
        toggle.setAttribute("aria-expanded","false");
        if (focus) toggle.focus({preventScroll:true});
      }
      header.onkeydown=panel.onkeydown=event=>{
        if (event.key!=="Escape" || processing || !live()) return;
        event.preventDefault();
        event.stopPropagation();
        close(true);
      };
      function line(entry) {
        const row=node("div","copy-line");
        const actions=node("div","copy-actions");
        const label=stamp(entry);
        const choose=action(tr("Восстановить"),event=>run(event,"restoreWorld",entry),"copy-choose");
        choose.prepend(Authors.glyph("restore"));
        choose.setAttribute("aria-label",tr("Восстановить")+" · "+label);
        const remove=action("",event=>run(event,"removeBackup",entry),"copy-remove danger");
        remove.append(Authors.glyph("trash"));
        remove.setAttribute("aria-label",tr("Удалить копию")+" · "+label);
        actions.append(choose,remove);
        row.append(node("span","",label),actions);
        return row;
      }
      async function read() {
        const currentRead=++generation;
        locked=true;
        sync();
        status.textContent="";
        try {
          const result=await call(id,"worldBackups",{world});
          if (!live() || currentRead!==generation) return;
          const copies=result.backups.filter(entry=>entry.world===world);
          rows.replaceChildren(...copies.map(line));
          if (!copies.length) status.textContent=tr("Для этого мира пока нет копий.");
          locked=!!result.locked;
          sync();
        } catch(error) {
          if (live() && currentRead===generation) status.textContent=error?.message || String(error);
        }
      }
      async function run(event,op,entry) {
        if (!live() || !event.currentTarget.isConnected || event.detail>1 || processing || writing.has(id)) return;
        // Never queue a replacement to run after a game or another task ends.
        if (playing()) { sync(); return; }
        if (busy() || dispatching || pendingWork.length) {
          status.textContent=tr("Дождись завершения текущей операции.");
          return;
        }
        processing=true;
        writing.add(id);
        syncLocks();
        const stage=op==="removeBackup"?"Удаление":
          entry?"Восстановление из копии":"Создаём резервную копию…";
        status.textContent="";
        let ok;
        try {
          ok=await submitWork(id,JSON.stringify(["save",world]),()=>live() && !gameFor(id) &&
            foreground("worlds",id,stage,()=>call(id,op,entry?{world,backup:entry.id}:{world,live:false})));
        } finally {
          processing=false;
          writing.delete(id);
          if (visible(id)) syncLocks();
        }
        if (ok && op==="restoreWorld") {
          AddonInventory.reset();
          if (visible(id)) {
            await loadWorlds(id,state);
            window.Classic?.refreshDatapacks(id);
          } else if (page==="worlds" && active()?.id===id) await Worlds.reloadTargets(id);
          else window.Classic?.refreshCounts(id,"maps","datapacks");
        } else if (live()) {
          await read();
          if (live() && document.activeElement===document.body) dismiss.focus({preventScroll:true});
        }
      }
      dismiss.focus({preventScroll:true});
      await read();
      if (live() && card.offsetHeight<=$("#mapRows").clientHeight) card.scrollIntoView({block:"nearest"});
    }
    return toggle;
  }
  // Rename only changes LevelName. The folder, artwork, last-played order and
  // selection keys stay valid. Do not re-scan saves or replace the list.
  function controls(item,card,copy) {
    const id=current, world=item.folder, title=copy.firstElementChild;
    const group=node("div","map-controls");
    const rename=action("",begin), remove=action("",()=>change(id,"trash",[item]));
    function icon(button,glyph,label,style) {
      button.className="tool "+style;
      button.replaceChildren(Authors.glyph(glyph));
      button.setAttribute("aria-label",tr(label));
    }
    function actions() {
      icon(rename,"pencil","Переименовать","pencil map-edit");
      icon(remove,"trash","Удалить","trash danger");
    }
    actions();
    group.append(backupsButton(id,item,card),rename,remove);
    if (!editable(item)) rename.disabled=remove.disabled=true;
    card.append(saveBadge(item),copy,group);
    function begin() {
      if (!card.isConnected || !visible(id) || browsing || !editable(item)) return;
      edit?.cancel(false);
      shelf?.close();
      const field=node("input","map-name");
      field.value=item.name || world;
      field.setAttribute("aria-label",tr("Название мира"));
      field.dir="auto";
      field.autocomplete="off";
      field.spellcheck=false;
      const draft=edit={cancel};
      title.replaceChildren(field);
      icon(rename,"check","Сохранить","map-save");
      icon(remove,"close","Отмена","map-cancel");
      rename.onclick=save;
      remove.onclick=()=>cancel(true);
      function cancel(focus=true) {
        if (draft!==edit) return;
        edit=null;
        title.textContent=item.name || world;
        actions();
        rename.onclick=begin;
        remove.onclick=()=>change(id,"trash",[item]);
        rename.disabled=remove.disabled=!editable(item);
        if (focus) rename.focus({preventScroll:true});
      }
      function validate() {
        const name=field.value.trim();
        const invalid=!name || [...name].length>64 || /[\p{Cc}\u202a-\u202e\u2066-\u2069]/u.test(name);
        rename.disabled=!editable(item) || invalid;
        field.setAttribute("aria-invalid",String(invalid));
      }
      async function save() {
        if (draft!==edit || !visible(id) || browsing || !editable(item)) return;
        validate();
        if (rename.disabled) return;
        const name=field.value.trim();
        if (name===item.name) { cancel(); return; }
        writing.add(id);
        field.readOnly=true;
        syncLocks();
        let done;
        try {
          done=await queueAddon(id,["manageMap"],()=>foreground("worlds",id,"Переименовать мир",
            ()=>call(id,"rename",{world,name})));
        } finally {
          writing.delete(id);
          if (visible(id)) {
            const target=data.worlds?.find(entry=>entry.folder===world);
            if (done && target) {
              target.name=name;
              const shown=data.shown?.indexOf(target)??-1;
              // A search or language change can replace this row mid-write.
              if (!browsing && shown>=0) {
                const targetCopy=$("#mapRows").children[shown].querySelector(".map-copy");
                targetCopy.firstElementChild.textContent=name;
                targetCopy.querySelector("p").textContent=details(target);
              }
            }
            syncLocks();
            if (draft===edit) {
              if (done) cancel(!document.activeElement || [field,document.body].includes(document.activeElement));
              else {
                field.readOnly=false;
                validate();
                if (document.activeElement===document.body) field.focus({preventScroll:true});
              }
            }
          } else if (done && page==="worlds" && active()?.id===id) await Worlds.reloadTargets(id);
        }
      }
      field.oninput=validate;
      field.onkeydown=e=>{
        if (e.isComposing || (e.key!=="Escape" && e.key!=="Enter")) return;
        e.preventDefault();
        e.stopPropagation();
        if (field.readOnly) return;
        if (e.key==="Escape") cancel();
        else rename.click();
      };
      validate();
      field.focus({preventScroll:true});
      field.select();
    }
  }
  function syncLocks() {
    if (browsing || !data?.shown) return;
    const rows=$("#mapRows").children;
    data.shown.forEach((item,i)=>{
      for (const button of rows[i].querySelectorAll(".map-controls button")) {
        if (button.closest(".copy-head")) continue;
        button.disabled=button.classList.contains("map-backups") ? writing.has(current) : !editable(item);
      }
    });
    shelf?.sync();
    const restore=$("#mapUndo button");
    if (restore) restore.disabled=writing.has(current);
    mapSelection(data.shown);
  }
  function undo() {
    const box=$("#mapUndo"), id=current, last=removed.get(id)?.at(-1);
    box.replaceChildren();
    box.hidden=browsing || !last;
    if (box.hidden) return;
    const items=[...last.values()];
    const title=node("bdi","",items.length>1?tr("Карты")+" · "+Authors.count.format(items.length):items[0].name || items[0].folder);
    title.dataset.userText="";
    const restore=action("Восстановить",()=>change(id,"recover",items));
    restore.disabled=writing.has(id);
    box.append(title,restore);
  }
  function size(bytes) {
    const lang=document.documentElement.lang;
    if (locale!==lang) {
      number=new Intl.NumberFormat(lang,{maximumFractionDigits:1});
      locale=lang;
    }
    if (bytes<104858) return number.format(bytes/1024)+(lang==="ru"?" КиБ":" KiB");
    return number.format(bytes/1048576)+(lang==="ru"?" МиБ":" MiB");
  }
  const details=item=>[item.version,item.name!==item.folder ? item.folder : ""].filter(Boolean).join(" · ");
  function row(item) {
    const card=node("article","map-entry map-local"), copy=node("div","map-copy");
    const title=node("strong","",item.project || item.name || item.folder);
    title.dataset.userText="";
    title.dir="auto";
    copy.append(title);
    const meta=node("p","",details(item));
    meta.dataset.userText="";
    copy.append(meta);
    controls(item,card,copy);
    return card;
  }
  // A catalog response belongs to one instance, language and game version.
  // Filter once per user edit. Page clicks then touch at most 20 records.
  const searchText=text=>text.toLowerCase().replace(/[’‘]/g,"'");
  function selection(list,query,kind) {
    const {version,loader}=active(), lang=document.documentElement.lang;
    let index=data.index;
    if (!index || index.list!==list || index.version!==version || index.loader!==loader || index.lang!==lang) {
      const labels=new Map();
      const rows=list.map(item=>{
        const key=genre(item);
        if (!labels.has(key)) labels.set(key,tr(key));
        const label=labels.get(key);
        return {item,kind:category(item),genre:label,
          text:searchText([item.project,item.author,item.requiresMod,label,version,
            item.curseProject?"CurseForge":""].filter(Boolean).join(" "))};
      });
      index=data.index={list,version,loader,lang,rows,icons:new Map(),artIds:Object.create(null),artCount:0,
        install:tr("Установить"),loading:tr("Загрузка…"),mods:tr("Моды")};
    }
    if (index.query!==query || index.kind!==kind) {
      index.pages=[];
      index.query=query;
      index.kind=kind;
      index.matches=!kind && !query ? index.rows :
        index.rows.filter(row=>(!kind || row.kind===kind) && (!query || row.text.includes(query)));
    }
    return index;
  }
  // Keep a single, stable list. No parked buttons or inert subtrees are
  // attached to the document while a page is out of view.
  const sheets=new WeakMap();
  let warmFrame=0, warmTask=0, idleTask=0;

  function createCard() {
    const element=node("article","map-entry map-catalog");
    const copy=node("div","map-copy"), title=node("strong");
    const meta=node("p"), author=node("span");
    author.dataset.userText="";
    const save=node("button","btn main");
    save.type="button";
    // Genre is already localized by selection(). Keep the author and
    // project verbatim, even if they happen to match a translated phrase.
    title.dataset.userText=meta.dataset.userText="";
    // The stylesheet uses unicode-bidi:plaintext for project names. An
    // inherited dir=auto would re-evaluate ancestors after every text edit.
    copy.append(Authors.addonHeading(title,author),meta);
    element.append(copy,save);
    const slot={element,title,author,meta,save,generation:0};
    // A page turn or a keyboard filter can rebind the same button between
    // pointer-down and click. Never apply that gesture to a different map.
    let pressed,space;
    save.onpointerdown=()=>{pressed=slot.generation;};
    save.onpointercancel=()=>{pressed=null;};
    // Native Space activation occurs at key-up, after a possible rebind.
    save.onkeydown=event=>{
      if (event.key===" " && !event.repeat) space=slot.generation;
    };
    save.onkeyup=event=>{
      if (event.key!==" ") return;
      if (space && space!==slot.generation) event.preventDefault();
      space=null;
    };
    save.onblur=()=>{space=null;};
    save.onclick=event=>{
      const original=pressed;
      pressed=null;
      if (event.detail && original && original!==slot.generation) return;
      const root=element.parentElement;
      if (!root || root.id!=="mapRows" || !root.isConnected || root.inert || save.disabled ||
          !browsing || !visible(slot.id) || slot.id!==current || online.visible() ||
          slot.index!==data?.index ||
          slot.index.matches[catalogPage*pageSize+slot.offset]?.item!==slot.item) return;
      install(slot.item.project,slot.item.key);
    };
    return slot;
  }
  function updateText(el,value) {
    if (!el.firstChild) el.append(document.createTextNode(value));
    else if (el.firstChild.data!==value) el.firstChild.data=value;
  }
  // Keep the same 20 image elements even when the next page reuses the
  // same covers in a different order. The button always stays in its row.
  function bindArtwork(slot,item,src,artId) {
    const old=slot.badge;
    if (old) {
      old.currentMap=item;
      if (artId && slot.artId===artId && old.firstElementChild?.tagName==="IMG") return;
    }
    slot.artId=artId;
    const image=old?.firstElementChild;
    if (!src && old && !slot.src) {
      const next=terrain(item);
      if (old.dataset.terrain!==next) old.dataset.terrain=next;
      return;
    }
    if (src && image?.tagName==="IMG") {
      // The page index has already established distinct artwork IDs.
      // Avoid comparing long, similarly prefixed PNG URLs again.
      slot.src=src;
      image.src=src;
      return;
    }
    let badge;
    badge=symbol(item,()=>badge?.currentMap || item);
    badge.currentMap=item;
    if (old) old.replaceWith(badge);
    else slot.element.prepend(badge);
    slot.src=src;
    slot.badge=badge;
  }
  // The same record can appear in several searches. Prepare it once per
  // catalog revision, locale and game version, without creating a hidden row.
  function describe(index,record) {
    if (record.details) return;
    const {item}=record;
    const required=item.requiresMod ? " · "+index.mods+" ("+item.requiresMod+")" : "";
    record.details=[item.description || item.summary, record.genre+required, size(item.size)].filter(Boolean).join(" · ");
    const src=record.art=artwork(item);
    // The same PNG may appear in many records. Intern within this catalogue
    // only, so that a turn never compares long data URLs pairwise.
    record.artId=src ? (index.artIds[src] ??= ++index.artCount) : 0;
  }
  function bind(slot,index,record,offset) {
    const {item}=record;
    const busy=pending.size>0 && pending.has(current+"|"+item.project);
    slot.offset=offset;
    slot.id=current;
    if (slot.item!==item || slot.index!==index) {
      slot.generation++;
      slot.item=item;
      slot.index=index;
      describe(index,record);
      updateText(slot.title,item.project || item.name || item.folder || "");
      updateText(slot.author,item.author || "");
      updateText(slot.meta,record.details);
      bindArtwork(slot,item,record.art,record.artId);
    }
    const saved=item.key && data.keys.has(item.key.toLowerCase());
    const label=saved ? index.installed : busy ? index.loading : index.install;
    if (slot.label!==label || slot.present!==!!saved || slot.save.disabled!==!!(busy||saved)) {
      Authors.installLabel(slot.save,saved,busy,busy ? index.loading : index.install);
      slot.label=label;
      slot.present=!!saved;
    }
  }
  // A descriptor belongs to one filtered list. Its two neighbours reuse
  // a fixed correspondence of artwork, never a DOM node or a button.
  function pageAt(index,pos) {
    const pages=index.pages;
    if (pages[pos]) return pages[pos];
    const start=pos*pageSize;
    const rows=index.matches.slice(start,start+pageSize);
    // Intern the cover once per record. Navigation and look-ahead compare
    // small integer keys even when a page contains many identical data URIs.
    const sources=new Map();
    for (const row of rows) {
      describe(index,row);
      if (row.artId && !sources.has(row.artId)) sources.set(row.artId,row.art);
    }
    return pages[pos]={rows,pos,sources};
  }
  // A reversible permutation within the common prefix also works on the
  // short final page. Leave the extra rows outside the permutation so they
  // already have their original covers when the user reverses direction.
  function planTurn(previous,next) {
    if (previous===next || Math.abs(previous.pos-next.pos)!==1) return null;
    const forward=previous.pos<next.pos;
    const side=forward?"forward":"backward";
    if (previous[side]!==undefined) return previous[side];
    const from=previous.rows,to=next.rows;
    const count=Math.min(from.length,to.length);
    const available=new Map(),spare=[],moves=[];
    for (let i=0;i<count;i++) {
      const a=from[i].artId,b=to[i].artId;
      if (!a || !b || a===b) continue;
      let bucket=available.get(a);
      if (!bucket) available.set(a,bucket=[]);
      bucket.push(i);
    }
    for (let i=0;i<count;i++) {
      const a=from[i].artId,b=to[i].artId;
      if (!a || !b || a===b) continue;
      const src=available.get(b)?.pop();
      if (src===undefined) spare.push(i);
      else moves.push([src,i]);
    }
    let result=null;
    // Sparse matches cost more in browser reparenting than they save.
    if (moves.length && moves.length>=2*spare.length) {
      for (const bucket of available.values()) for (const src of bucket) {
        const dst=spare.pop();
        if (src!==dst) moves.push([src,dst]);
      }
      result=moves;
    }
    next[forward?"backward":"forward"]=result && result.map(([src,dst])=>[dst,src]);
    return previous[side]=result;
  }
  function reuseArtwork(slots,next) {
    const previous=slots.page;
    slots.page=next;
    if (!previous || !slots[0]?.element.moveBefore) return;
    const moves=planTurn(previous,next);
    if (!moves) return;
    // Do not move a fallback, detached node or partially decoded cover.
    // No mutation until the complete permutation has been validated.
    const images=slots.scratch ||= [];
    for (const [src,dst] of moves) {
      const slot=slots[src];
      const image=slot.badge?.firstElementChild;
      if (!image?.naturalWidth ||
          slot.artId!==previous.rows[src].artId || !slot.element.isConnected) return;
      images[dst]=image;
    }
    for (const [src,dst] of moves) {
      const slot=slots[dst];
      // The badge has strict containment, and its image is absolutely
      // positioned. Only the image moves. Keep the title, button and
      // keyboard focus in their original slots.
      slot.badge.moveBefore(images[dst],null);
      slot.src=previous.rows[src].art;
      slot.artId=previous.rows[src].artId;
    }
    images.length=0;
  }
  function fill(sheet,index,pos) {
    let slots=sheets.get(sheet);
    if (!slots) {
      slots=[];
      sheets.set(sheet,slots);
      if (sheet.firstChild) sheet.replaceChildren();
    }
    const next=pageAt(index,pos), count=next.rows.length;
    if (slots.list!==index.matches) {
      slots.list=index.matches;
      slots.page=null;
    }
    reuseArtwork(slots,next);
    // The short last page may appear many times. Reattach its saved
    // tail in one operation on return, including keyboard focus guards.
    const restore=slots.tail && count===slots.length &&
      sheet.childElementCount+slots.tail.childElementCount===count;
    // Bind the returning rows while still detached. A bulk append below
    // commits the entire tail once and cannot expose stale text to observers.
    let added;
    for (let n=0;n<count;n++) {
      const fresh=n>=slots.length;
      const slot=fresh?createCard():slots[n];
      const record=next.rows[n];
      bind(slot,index,record,n);
      if (fresh) slots.push(slot);
      if (!restore && slot.element.parentNode!==sheet) (added ||= document.createDocumentFragment()).append(slot.element);
    }
    if (restore) {
      sheet.append(slots.tail);
      slots.tail=null;
    } else if (added) sheet.append(added);
    // Keep the tail detached while a filter is narrowed. Backspacing
    // can reuse those nodes. Detached controls cannot fire an install.
    if (sheet.childElementCount>count) {
      const tail=document.createRange();
      tail.setStart(sheet,count);
      tail.setEnd(sheet,sheet.childNodes.length);
      // Successive narrowing (20 -> 10 -> 1) must keep both portions,
      // including the rows detached by an earlier filter.
      const extra=tail.extractContents();
      if (slots.tail) extra.append(slots.tail);
      slots.tail=extra;
    }
  }
  // Separate pinned sources from speculative decode work. An idle job can
  // request the same cover twenty times on a single page. Decode it once
  // and leave the renderer free to handle the visible page first.
  const decodeQueue=[];
  let decoding=0;
  function pumpWarm() {
    while (decoding<4 && decodeQueue.length) {
      const token=decodeQueue.shift();
      if (!token.valid || !token.pending) continue;
      const {image,src}=token.pending;
      token.pending=null;
      decoding++;
      image.src=src;
      image.decode().catch(()=>{ token.valid=false; })
        .finally(()=>{ decoding--; pumpWarm(); });
    }
  }
  function cancelWarm() {
    decodeQueue.length=0;
    if (warmFrame) cancelAnimationFrame(warmFrame);
    if (warmTask) clearTimeout(warmTask);
    if (idleTask) cancelIdleCallback(idleTask);
    idleTask=warmFrame=warmTask=0;
  }
  // Native mapCatalog already contains the whole collection. Prepare the
  // filtered descriptors, both forward turns, the return trip and the covers
  // together. Retain at most four pages of still images per current index.
  function prepare(index,step) {
    cancelWarm();
    const matches=index.matches, pos=catalogPage;
    if (matches.length<=pageSize || hidden()) return;
    const warm=()=>{
      idleTask=warmTask=0;
      if (!browsing || !visible(current) || hidden() || online.visible() ||
          data?.index!==index || index.matches!==matches || pos!==catalogPage ||
          index.lang!==document.documentElement.lang) return;
      const page=pageAt(index,pos), sources=new Set();
      const turns=step<0 ? [-1,1,2] : [1,-1,2];
      for (const delta of turns) {
        const target=pos+delta;
        if (target<0 || target*pageSize>=matches.length) continue;
        const ahead=pageAt(index,target);
        planTurn(delta===2 ? pageAt(index,pos+1) : page,ahead);
        for (const [id,src] of ahead.sources) {
          // Reuse the visible covers and never animate an off-screen GIF.
          if (!page.sources.has(id) && !src.endsWith(".gif")) sources.add(src);
        }
      }
      const {icons}=index;
      // Drop other filters and older turns without evicting any image
      // shared by the new window. Reversing a turn preserves decoded art.
      for (const [src,entry] of icons) {
        if (sources.has(src) || page.sources.has(index.artIds[src])) continue;
        entry.token.valid=false;
        entry.token.pending=null;
        icons.delete(src);
      }
      for (const src of sources) {
        let entry=icons.get(src);
        if (!entry) {
          const image=new Image();
          image.decoding="async";
          image.fetchPriority="low";
          const token={valid:true,pending:{image,src}};
          icons.set(src,entry={image,token});
        }
        if (entry.token.pending) decodeQueue.push(entry.token);
      }
      pumpWarm();
    };
    warmFrame=requestAnimationFrame(()=>{
      warmFrame=0;
      if (typeof requestIdleCallback==="function" && typeof cancelIdleCallback==="function")
        idleTask=requestIdleCallback(warm,{timeout:16});
      else warmTask=setTimeout(warm,0);
    });
  }
  // Writing scrollTop forces a synchronous layout even if it is already 0.
  // Reset before rebinding a scrolled page so the browser prioritizes the
  // first rows. Repeated filters and turns at the top need no layout read.
  let mayHaveScrolled=true;
  function resetScroll(root) {
    if (!mayHaveScrolled) return;
    root.scrollTop=0;
    mayHaveScrolled=false;
  }
  function showCatalog(list,root,query,kind,step=0) {
    const prior=data.index, previous=prior?.matches;
    const index=selection(list,query,kind);
    if (previous!==index.matches) {
      resetScroll(root);
      cancelWarm();
      // Search and category changes keep the list. Never recycle
      // an old instance, source revision or locale into a different index.
      if (prior!==index) sheets.delete(root);
      step=0;
    }
    return paintPage(root,index,step);
  }
  function paintPage(root,index,step) {
    const {matches}=index;
    const pages=Math.max(1,Math.ceil(matches.length/pageSize));
    catalogPage=Math.min(catalogPage,pages-1);
    const pager=index.pager ||= {
      root:$("#cfPager"), page:$("#cfPage"), back:$("#cfBack"), next:$("#cfNext")
    };
    if (pager.root.hidden!==(pages===1)) pager.root.hidden=pages===1;
    updateText(pager.page,(catalogPage+1)+" / "+pages);
    if (pager.back.disabled!==(catalogPage===0)) pager.back.disabled=catalogPage===0;
    if (pager.next.disabled!==(catalogPage===pages-1)) pager.next.disabled=catalogPage===pages-1;
    fill(root,index,catalogPage);
    prepare(index,step || 1);
    return matches.length;
  }
  function render() {
    if (!visible(current)) return;
    shelf?.close();
    cancelWarm();
    watch.disconnect();
    waiting.clear();
    if (browsing && online.visible()) return;
    const query=$("#mapSearch").value.trim().toLowerCase();
    const kind=$("#mapFilter").value;
    const list=(browsing?data?.catalog:data?.worlds)||[];
    const root=$("#mapRows");
    let count;
    if (browsing) count=showCatalog(list,root,searchText(query),kind);
    else {
      const shown=list.filter(item=>!query || [item.folder,item.name,item.version].join(" ").toLowerCase().includes(query));
      sheets.delete(root);
      edit=null;
      data.shown=shown;
      root.replaceChildren(...shown.map(row));
      mapSelection(shown);
      count=shown.length;
    }
    undo();
    const message=browsing?data.catalogMessage:data.worldMessage;
    const awaitingList=!(browsing?data.catalog:data.worlds) && !message;
    $("#mapStatus").hidden=!!count || awaitingList;
    $("#mapStatus p").textContent=count || awaitingList?"":message || (list.length || query || kind?"Ничего не найдено.":
      browsing?"Для этой версии Minecraft пока нет карт в каталоге. Можно добавить карту из ZIP.":
        "В сборке пока нет карт. Выбери карту в каталоге или перетащи сюда ZIP-архив мира.");
    $("#mapAdd").disabled=pending.has(current+"|");
  }
  function managed() {
    const enabled=browsing && data?.managed===true;
    $("#mapCurse").hidden=!enabled;
    if (enabled && !managedOpened) {
      managedOpened=true;
      // The readiness probe may fail or be superseded by local input.
      // Keep warming the visible collection until onSourceChange actually
      // switches catalogs. Cancelling here lost the initial page's warmup
      // when the remote service was unavailable.
      online.enter(current);
      // A filter entered while the initial local shelf was loading wins.
      if (interacted) online.interact();
    }
  }
  function toggle(next) {
    edit=null;
    picked.clear();
    $("#mapBatch").hidden=true;
    cancelWarm();
    online.close();
    interacted=managedOpened=false;
    catalogPage=0;
    browsing=next;
    resetScroll($("#mapRows"));
    const root=$("#mapRows");
    if(next) {
      root.removeAttribute("role");
      root.removeAttribute("aria-multiselectable");
    } else {
      root.setAttribute("role","grid");
      root.setAttribute("aria-multiselectable","true");
    }
    const section=$("#maps");
    section.parentElement.classList.toggle("map-browser",next);
    $("#mapFilter").hidden=$("#mapCatalogHeading").hidden=!next;
    if (next) section.setAttribute("aria-labelledby","mapCatalogTitle");
    else section.removeAttribute("aria-labelledby");
    $("#mapAdd").hidden=$("#mapBrowse").hidden=next;
    const input=$("#mapSearch");
    input.value=$("#mapFilter").value="";
    input.placeholder=next?"Найти карту":"Найти мир";
    input.setAttribute("aria-label",input.placeholder);
    if (!browsing && data.dirty) {
      data.worlds=null;
      data.worldMessage="";
      loadWorlds(current);
    }
    render();
    managed();
  }
  // The catalogue has a separate request lifetime and no dependency on
  // installed worlds. Late replies from a previous visit cannot change it.
  async function loadCatalog(id,background=false) {
    const snapshot=data, stamp=++snapshot.shelf;
    // The startup refresh can overlap the initial disk read. Only a newer
    // successful response supersedes that read, never a failed request.
    const valid=()=>snapshot===data && stamp>snapshot.committed && visible(id);
    try {
      const result=await readInventory(call(id,"mapCatalog"),()=>{
        if (valid() && !data.catalog && !background) {
          data.catalogMessage="Загрузка…";
          if (browsing) render();
        }
      });
      if (!valid()) return;
      snapshot.committed=stamp;
      data.catalog=result.catalog;
      data.managed=result.managed;
      data.catalogMessage="";
      managed();
    } catch(e) {
      if (!valid() || background) return;
      data.catalogMessage=e?.message || String(e);
      report(e);
    }
    if (browsing) render();
  }
  // Directory names are user-editable. These receipts are supplied by the
  // native inventory only for worlds still bound to their directory identity.
  function remember(world) {
    if (world.mapKey) data.keys.add(world.mapKey.toLowerCase());
    if (!world.curseFile || !world.curseProject) return;
    const project=String(world.curseProject);
    if (!data.files.has(project)) data.files.set(project,new Set());
    data.files.get(project).add(world.curseFile);
  }
  function hasMap(project,file) {
    const files=data?.files.get(String(project));
    return !!files && (!file || files.has(file));
  }
  function setCount(id) {
    if (!data.worlds) return;
    const folders=new Set(data.worlds.map(item=>item.folder));
    for (const folder of data.added) folders.add(folder);
    $("#mapCount").textContent=Authors.count.format(folders.size);
    window.Classic?.inventoryCount(id,"maps",folders.size);
  }
  AddonInventory.listen((id,changes)=>{
    if (!visible(id) || !changes.has("worlds")) return;
    if (edit || shelf || writing.has(id)) return false;
    loadWorlds(id,null,true);
  });
  async function loadWorlds(id,keepShelf,entering=false) {
    const snapshot=data, stamp=++snapshot.saves;
    const valid=()=>snapshot===data && stamp===snapshot.saves && visible(id);
    data.dirty=false;
    data.added.clear();
    data.recent.clear();
    try {
      const result=await readInventory(entering ? AddonInventory.read(id,"worlds") : call(id,"installedWorlds"),()=>{
        if (valid() && !data.worlds) {
          data.worldMessage="Загружаем миры…";
          if (!browsing) render();
        }
      });
      if (!valid()) return;
      data.worlds=result.worlds;
      data.keys.clear();
      data.files.clear();
      data.worlds.forEach(remember);
      data.recent.forEach(remember);
      if (browsing) {
        if (online.visible()) online.refresh();
        else render();
      }
      picked.clear();
      data.worldMessage="";
      setCount(id);
    } catch(e) {
      if (!valid()) return;
      data.worldMessage=e?.message || String(e);
      report(e);
    }
    if (!browsing) {
      const reopen=keepShelf && keepShelf===shelf && shelf.world;
      render();
      if (reopen) {
        const index=data.shown.findIndex(item=>item.folder===reopen);
        $("#mapRows").children[index]?.querySelector(".map-backups")?.click();
      }
    }
  }
  // The index is shared by all instances. Rust handles the update interval,
  // validation and last-known-good cache. A late reply must re-read the
  // currently visible instance instead of publishing the initiating one.
  function scheduleCheck() {
    clearTimeout(refreshTimer);
    if (!started || hidden()) return;
    refreshTimer=setTimeout(()=>{
      if (hidden()) return;
      nextCheck=Date.now()+15*60*1000;
      scheduleCheck();
      refresh(active()?.id);
    },Math.max(0,nextCheck-Date.now()));
  }
  function activityChanged() {
    scheduleCheck();
    online.activity();
    if (hidden()) { cancelWarm(); return; }
    paintIcons();
    if (browsing && visible(current) && !online.visible() && data?.index) prepare(data.index,1);
  }
  async function refresh(id) {
    if (!id || refreshing) return;
    if (hidden()) { nextCheck=Date.now(); return; }
    refreshing=true;
    try {
      const update=await call(id,"refreshMaps");
      if (update?.changed && visible(current)) await loadCatalog(current,true);
    } catch { /* Keep the current catalog when offline. */ }
    finally { refreshing=false; }
  }
  async function installed(id, result, upload) {
    if (!result?.folder) return;
    notify(tr("Карта установлена")+" · "+result.folder);
    if (visible(id)) {
      if (browsing) {
        // Successful installs never overwrite a world. Keep counts immediate,
        // coalescing multiple installs into one scan on returning to the list.
        data.added.add(result.folder);
        data.recent.set(result.folder,result);
        remember(result);
        data.dirty=true;
        setCount(id);
      } else {
        if (!upload) $("#mapSearch").value="";
        await loadWorlds(id);
      }
      // A world installed from the catalogue or file picker can contain
      // datapacks just like a dropped ZIP. Keep the active filter intact.
      window.Classic?.refreshDatapacks(id);
    } else if (page==="worlds" && active()?.id===id) {
      await Worlds.reloadTargets(id);
    } else window.Classic?.refreshCounts(id,"maps","datapacks");
  }
  async function install(project="",releaseKey,upload) {
    const id=upload?.id??current,key=id+"|"+(upload ? "drop-"+upload.serial : project);
    if (!visible(id) || pending.has(key) || (releaseKey && data.keys.has(releaseKey.toLowerCase()))) return;
    interacted=true;
    online.interact();
    pending.add(key);
    if (!upload) render();
    try {
      await queueAddon(id,["worldMap",project,upload?.serial],async()=>{
        // Bind the queued request to the exact version the user clicked,
        // even if a newer catalog is downloaded before the queue drains.
        const result=await foreground("worlds",id,project?"Скачиваем карту":"Проверяем карту",()=>{
          if (upload) return LocalTransfer.consume(upload);
          if (!project) return call(id,"importMap");
          if (releaseKey) return call(id,"downloadCatalogMap",{project,key:releaseKey});
          return call(id,"downloadMap",{project});
        });
        await installed(id,releaseKey && result?.folder ? {...result,mapKey:result.mapKey || releaseKey} : result,upload);
      },upload);
    } finally {
      pending.delete(key);
      if (visible(id) && !upload) render();
    }
  }
  function sync() {
    if (!started && active()?.id) {
      started=true;
      nextCheck=Date.now()+300;
      scheduleCheck();
    }
    const id=page==="maps" ? active()?.id : null;
    if (!id) {
      if (current) {
        cancelWarm();
        sheets.delete($("#mapRows"));
        online.close();
        watch.disconnect();
        waiting.clear();
        $("#maps").parentElement.classList.remove("map-browser");
        current=null;
        shelf?.close();
        edit=null;
        data=null;
        $("#mapRows").replaceChildren();
      }
      return;
    }
    const profile=active();
    if (current===id && data?.version===profile.version && data.loader===profile.loader) {
      shelf?.gameChanged();
      return;
    }
    // A same-ID game/loader edit invalidates both local and managed pages.
    // Old reads still belong to the old data object and cannot publish.
    sheets.delete($("#mapRows"));
    cancelWarm();
    current=id;
    $("#mapCount").textContent="";
    data={version:profile.version,loader:profile.loader,shelf:0,committed:0,saves:0,keys:new Set(),files:new Map(),recent:new Map(),added:new Set(),worldMessage:"",catalogMessage:""};
    toggle(false);
    loadCatalog(id);
    loadWorlds(id,null,true);
    refresh(id);
  }
  function closeCatalog() {
    if (!browsing) return false;
    toggle(false);
    return true;
  }
  const online = CurseMaps({call,node,action,size,symbol,installed,hasMap,render,resetScroll,onSourceChange:()=>{cancelWarm();sheets.delete($("#mapRows"));},
    here:id=>browsing && visible(id) && id===current});
  function connect() {
    online.connect();
    $("#mapRows").addEventListener("scroll",()=>{mayHaveScrolled=true;});
    window.addEventListener("bh-activity",activityChanged);
    document.addEventListener("visibilitychange",activityChanged);
    $("#mapAdd").onclick=()=>install();
    $("#mapBrowse").onclick=()=>toggle(true);
    $("#mapManage").onclick=closeCatalog;
    $("#mapRemove").onclick=()=>{
      const items=(data?.worlds||[]).filter(item=>editable(item) && picked.has(item.folder));
      change(current,"trash",items);
    };
    const localFilter=()=>{
      if (!browsing) resetScroll($("#mapRows"));
      picked.clear();
      catalogPage=0;
      interacted=true;
      online.interact();
      render();
    };
    // The managed source and the local list share the same footer. Its
    // remote handlers are already guarded by online.visible().
    for (const [selector,step] of [["#cfBack",-1],["#cfNext",1]]) {
      const button=$(selector);
      button.addEventListener("click",()=>{
        if (!visible(current) || !browsing || !data?.catalog || online.visible() || button.disabled) return;
        if (!interacted) {
          interacted=true;
          online.interact();
        }
        const root=$("#mapRows"), index=data.index;
        resetScroll(root);
        catalogPage+=step;
        // Input/change events rebuild the selection synchronously. A page
        // click only consumes it while the source and locale still match.
        if (index && index.list===data.catalog && index.lang===document.documentElement.lang &&
            index.version===active().version && index.loader===active().loader) paintPage(root,index,step);
        else showCatalog(data.catalog,root,searchText($("#mapSearch").value.trim()),$("#mapFilter").value,step);
      });
    }
    $("#mapFilter").onchange=localFilter;
    $("#mapSearch").oninput=()=>online.visible()?online.search():localFilter();
    window.addEventListener("bhLanguage",()=>online.visible()?online.language():render());
    // The deferred build-tools bundle may finish after the initial render.
    // Start the same background check even if no new render is necessary.
    sync();
  }
  function refreshRequirements(id) {
    if (data && current===id && visible(id)) return loadCatalog(id, true);
  }
  return {drop:upload=>install("",null,upload),sync,connect,closeCatalog,refreshRequirements};
})();

