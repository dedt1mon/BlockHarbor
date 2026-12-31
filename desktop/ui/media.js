"use strict";

// The archive and the album share handlers. Bind both once when the
// library first opens, before any observer can see a deleted build.
function mountMedia() {
  ensurePanel("mediaAlbum");
  const request = op => invoke("media", {op});
  const get = id => document.getElementById("media" + id);
  const el = (tag, name, cls) => {
    const n = document.createElement(tag);
    if (name) n.textContent = name;
    if (cls) n.className = cls;
    return n;
  };
  const button = (icon, label, action) => {
    const n = el("button", null, "tool");
    n.innerHTML = ic(icon);
    n.type = "button";
    n.title = label;
    n.setAttribute("aria-label", label);
    n.onclick = action;
    return n;
  };
  const dialog = (id, html) => {
    const d = el("dialog");
    d.id = "media" + id;
    d.setAttribute("aria-labelledby", d.id + "Title");
    d.innerHTML = html;
    document.body.append(d);
    return d;
  };
  const album = get("Album"), viewer = get("Viewer");
  // Saving a file must not resize the photograph when a status appears.
  get("Canvas").append(get("Details"));
  const archive = dialog("Archive", `
    <div class="dialog-top">
      <h2 id="mediaArchiveTitle">Удалённые скриншоты</h2>
      <button class="tool" id="mediaArchiveClose" aria-label="Закрыть" autofocus>${ic("close")}</button>
    </div>
    <div id="mediaArchiveList" tabindex="0" aria-label="Удалённые скриншоты"></div>
    <div id="mediaArchivePages" hidden>
      <button class="tool" id="mediaArchivePrev" aria-label="Назад">${ic("back")}</button>
      <span id="mediaArchivePage"></span>
      <button class="tool" id="mediaArchiveNext" aria-label="Далее">${ic("arrow")}</button>
    </div>`);
  const error = value => String(value?.message || value);
  const size = n => n >= 1048576 ? (n / 1048576).toFixed(1) + " МиБ" : Math.ceil(n / 1024) + " КиБ";
  let id, number, contents, generation = 0, viewing = 0, currentIndex, returnTop;
  let visible = false, working = false;
  const selected = new Set();
  // Keep the 3.x selection when revisiting a profile, but only if the
  // corresponding files still have the exact same Rust stamps.
  const selections = new Map();
  const selectionKey = () => JSON.stringify([id,number]);
  // The slot belongs to a concrete image, never to the currently running game.
  const owner = new WeakMap();
  const stamp = image => JSON.stringify([owner.get(image),image.batch,image.name,image.token]);
  async function gallery(id,removed,page) {
    const read = async (slot,page) => {
      const data = await request({kind:"list",id,slot,removed,page});
      for (const {image} of data.items) owner.set(image,slot);
      return data;
    };
    const first = await read(0,0);
    const slots = (first.slots||[]).filter(n=>n>0);
    if (!slots.length) return page ? read(0,page) : first;
    // Merge small albums from additional game windows. Preserve server-side
    // batch boundaries for undo, without decoding images off the current page.
    const groups = [{data:first,slot:0}];
    for (const slot of slots) groups.push({data:await read(slot,0),slot});
    const pages = [];
    let total=0;
    for (const {data,slot} of groups) {
      total+=data.total;
      if (!data.total) continue;
      const previous=pages.at(-1);
      if(previous?.items && previous.items.length+data.items.length<=24)
        previous.items.push(...data.items);
      else pages.push({items:[...data.items]});
      for(let i=1;i<data.pages;i++) pages.push({slot,i});
    }
    const index=Math.max(0,Math.min(page,pages.length-1)), group=pages[index];
    const items=group?.items || (group ? (await read(group.slot,group.i)).items : []);
    items.sort((a,b)=>removed?b.deletedAt-a.deletedAt:b.modified-a.modified);
    return {items,total,page:index,pages:Math.max(1,pages.length)};
  }
  let archiveRequest = 0, archivePage = 0, archiveBusy = false;
  const date = ms => new Date(ms).toLocaleString(document.documentElement.lang || "ru",
    {dateStyle:"short", timeStyle:"short"});

  function selection() {
    const n = selected.size;
    if (contents) {
      const key = selectionKey();
      selections.delete(key);
      if (n) selections.set(key, new Set([...selected].map(i => stamp(contents.items[i].image))));
      if (selections.size > 32) selections.delete(selections.keys().next().value);
    }
    const all = get("All");
    all.disabled = working || !contents?.items.length;
    PickRows.all(all,n > 0 && n === contents?.items.length,n>0);
    get("Delete").disabled = working || !n;
    get("Status").textContent = contents?.skipped ? "Пропущено " + contents.skipped : "";
    for (const [i, node] of [...get("Grid").children].entries()) {
      PickRows.mark(node,selected.has(i),!working);
      for (const action of node.querySelectorAll(".gallery-icon")) action.disabled = working;
    }
  }
  const position = row => [...get("Grid").children].indexOf(row);
  PickRows.bind(get("Grid"), {
    grid:true, items:()=>[...get("Grid").children],
    enabled:row=>!working && viewer.hidden && !archive.open && !album.hidden,
    selected:row=>selected.has(position(row)),
    set(row,value) {
      const index=position(row);
      if (index<0) return;
      if (value) selected.add(index);
      else selected.delete(index);
    },
    sync:selection, open:row=>display(position(row))
  });

  function controls() {
    get("Listing").setAttribute("aria-busy",String(working));
    get("Toggle").disabled = working || archiveBusy || !get("Toggle").dataset.count;
    get("Prev").disabled = working || !number;
    get("Next").disabled = working || !contents || number + 1 >= contents.pages;
    get("ArchiveList").inert = get("ArchivePages").inert = working || archiveBusy;
  }

  // The card action sends the original PNG to the OS Downloads folder.
  // Choosing a different destination remains available from the preview.
  async function download(image, button) {
    if (working) return;
    const batch = generation;
    const arrival = window.DownloadArrivalUI?.capture(button);
    working = true;
    selection();
    controls();
    try {
      const result = await request({kind:"download", image, id, slot:owner.get(image)});
      if (batch !== generation) return;
      window.DownloadArrivalUI?.complete(arrival);
      notify("Копия сохранена · " + result.name);
    } catch (e) {
      if (batch === generation) report(e);
    } finally {
      working = false;
      selection();
      controls();
    }
  }

  async function save(image) {
    const batch = viewing;
    get("Export").disabled = true;
    try {
      const ok = await request({kind:"export", image, id, slot:owner.get(image)});
      if (ok) notify("Копия сохранена · " + image.name);
      if (batch === viewing) get("Details").textContent = ok ? "Копия сохранена" : "Сохранение отменено";
    } catch (e) {
      if (batch === viewing) { get("Details").textContent = error(e); report(e); }
    } finally {
      if (batch === viewing) get("Export").disabled = false;
    }
  }

  let committedIndex, fullRead;
  // An original screenshot can contain 36 MP. Let just one native decode
  // run at once and skip superseded arrow-key requests before starting.
  async function original(image,current) {
    while (fullRead && current()) await fullRead.catch(()=>{});
    if (!current()) return;
    const pending=request({kind:"preview", id, slot:owner.get(image), image, large:true});
    fullRead=pending;
    try { return await pending; }
    finally { if (fullRead===pending) fullRead=undefined; }
  }
  function closePreview(focus = false) {
    ++viewing;
    const focusIndex=committedIndex ?? currentIndex;
    committedIndex=undefined;
    get("Canvas").removeAttribute("aria-busy");
    get("Details").textContent = "";
    get("Large").removeAttribute("src");
    get("Large").alt = "";
    get("Export").onclick = null;
    viewer.hidden = true;
    get("Heading").hidden = get("Listing").hidden = false;
    album.setAttribute("aria-labelledby","mediaAlbumTitle");
    if (focus) {
      get("Body").scrollTop = returnTop;
      get("Grid").children[focusIndex]?.querySelector(".media-frame")?.focus({preventScroll:true});
    }
  }

  function navigation(index) {
    get("Older").disabled = !index;
    get("Newer").disabled = index + 1 >= contents.items.length;
  }

  function paintPhoto(img) {
    const prior=get("Large");
    img.id="mediaLarge";
    img.dataset.userText="";
    prior.replaceWith(img);
    get("ViewerTitle").textContent=img.alt;
  }

  async function display(index) {
    const item = contents?.items[index];
    if (!item || working || item.image.batch || archive.open) return;
    const opening = viewer.hidden;
    const thumb=opening && get("Grid").children[index]?.querySelector(".media-frame img");
    if (opening && !thumb?.naturalWidth) return;
    const batch = ++viewing;
    const image = item.image;
    currentIndex = index;
    if (opening) {
      returnTop = get("Body").scrollTop;
      // Reuse a decoded image from this exact card while reading the large PNG.
      // A slow first read or a fast Escape must never expose a blank stage.
      paintPhoto(thumb.cloneNode(false));
      get("Heading").hidden = get("Listing").hidden = true;
      viewer.hidden = false;
      album.setAttribute("aria-labelledby","mediaViewerTitle");
      $("main").scrollTop = 0;
    }
    get("Details").textContent = "";
    const stage=get("Canvas");
    navigation(index);
    if (!viewer.contains(document.activeElement)) get("Back").focus({preventScroll:true});
    // Reversing before a pending load has completed cancels the load without
    // rewriting the title, restarting an animation or requesting the PNG again.
    if (!opening && index===committedIndex) {
      stage.removeAttribute("aria-busy");
      get("Export").disabled = false;
      return;
    }
    stage.setAttribute("aria-busy","true");
    get("Export").disabled = true;
    const current = () => batch===viewing && !viewer.hidden && !album.hidden;
    try {
      const result = await original(image,current);
      if (!current()) return;
      const next = new Image();
      next.alt=image.name;
      next.src="data:image/png;base64,"+result.png;
      await next.decode();
      if (!current()) return;
      // Update the title and the decoded photograph together. In particular,
      // never keep an opaque outgoing image over a newer title on reversal.
      paintPhoto(next);
      if (!opening && !document.documentElement.classList.contains("reduce-fx") &&
          !matchMedia("(prefers-reduced-motion: reduce)").matches) {
        next.animate([{transform:"scale(1.008)"},{transform:"scale(1)"}],
          {duration:145,easing:"ease-out"});
      }
      committedIndex=index;
      get("Export").disabled = false;
      get("Export").onclick = () => save(image);
    } catch (e) {
      if (current()) {
        if (committedIndex!==undefined) {
          navigation(currentIndex=committedIndex);
          get("Export").disabled=false;
          get("Details").textContent = error(e);
        } else closePreview(true);
        report(e);
      }
    } finally {
      if (current()) stage.removeAttribute("aria-busy");
    }
  }

  function card({image, modified, size:bytes}) {
    const figure = el("figure", null, "gallery-card");
    const show = el("button", "", "media-frame");
    show.disabled = true;
    show.setAttribute("aria-label", "Открыть · " + image.name);
    show.onclick = () => {
      if (show.isConnected && !album.hidden) display([...get("Grid").children].indexOf(figure));
    };
    const caption = el("figcaption");
    const name = el("bdi", image.name);
    name.title = image.name;
    const info = el("small", date(modified) + " · " + size(bytes));
    const actions = el("div", null, "gallery-card-actions");
    figure.setAttribute("aria-label",image.name);
    const files = el("div", null, "gallery-file-actions");
    const action = (icon, label, handler) => {
      const btn = button(icon, label + " · " + image.name, event => {
        if (figure.isConnected && !album.hidden && viewer.hidden && !archive.open) handler(event);
      });
      btn.className = "btn gallery-icon gallery-" + icon;
      btn.append(el("span",label));
      btn.title = label;
      files.append(btn);
    };
    action("download", "Скачать", event => download(image,event.currentTarget));
    action("trash", "Удалить", () => change("trash",[image]));
    actions.append(files);
    caption.append(name, info, actions);
    figure.append(show, caption);
    return figure;
  }

  function trashButton(total) {
    const toggle = get("Toggle");
    toggle.dataset.count = total ? String(total) : "";
    toggle.querySelector("span").textContent = "Удалённые" + (total ? " · " + total : "");
    toggle.disabled = working || !total;
  }

  function archiveError(e) {
    DownloadDock.warn(e,"archive");
  }

  function batchRow(items, key) {
    const images = items.map(item => item.image);
    const row = el("section", null, "gallery-trash-batch");
    const meta = el("div"), names = el("details");
    const bytes = items.reduce((sum,item) => sum + item.size, 0);
    const count = el("small");
    count.append(el("span","Снимков"), " · " + items.length + " · ", el("span",size(bytes)));
    meta.append(el("strong", items[0].deletedAt ? date(items[0].deletedAt) : "—"), count, names);
    const list = el("ul", null, "gallery-file-list");
    names.dataset.batch = key;
    names.append(el("summary", "Имена файлов"), list);
    for (const image of images) {
      const line = el("li");
      // Archived images are never sent to the viewer or preview decoder.
      const name = el("bdi", image.name, "media-archive-file");
      line.append(name);
      list.append(line);
    }
    const actions = el("div", null, "gallery-trash-actions");
    const apply = action => {
      if (row.isConnected && archive.open && !archiveBusy) change(action,images);
    };
    const restore = button("refresh","Восстановить",() => apply("restore"));
    const erase = button("trash","Удалить",() => apply("erase"));
    restore.className = "btn";
    erase.className = "btn danger";
    restore.append("Восстановить");
    erase.append("Удалить");
    actions.append(restore,erase);
    row.append(meta,actions);
    return row;
  }

  async function openArchive(page = 0, updating = false) {
    if ((!updating && (working || archiveBusy)) || !id || (updating && !archive.open)) return;
    const requestId = ++archiveRequest;
    const batch = generation;
    const list = get("ArchiveList");
    const opening=!archive.open;
    const current = () => requestId===archiveRequest && batch===generation &&
      !album.hidden && viewer.hidden && (opening || archive.open);
    DownloadDock.clearAlert("archive");
    archiveBusy = true;
    controls();
    try {
      const data = await gallery(id,true,page);
      if (!current()) return;
      trashButton(data.total);
      const batches = new Map();
      for (const item of data.items) {
        const key = owner.get(item.image)+":"+item.image.batch;
        if (!batches.has(key)) batches.set(key,[]);
        batches.get(key).push(item);
      }
      archivePage = data.page;
      if (!data.total) {archive.close();list.replaceChildren();return;}
      const top = updating ? list.scrollTop : 0;
      const opened = new Set(updating ? [...list.querySelectorAll("details[open]")].map(d=>d.dataset.batch) : []);
      list.replaceChildren(...[...batches].map(([key,items]) => {
        const row=batchRow(items,key);
        if (opened.has(key)) row.querySelector("details").open=true;
        return row;
      }));
      list.scrollTop = top;
      get("ArchivePages").hidden = data.pages < 2;
      get("ArchivePage").textContent = (data.page+1) + " / " + data.pages;
      get("ArchivePrev").disabled = !data.page;
      get("ArchiveNext").disabled = data.page+1 >= data.pages;
      get("ArchivePrev").onclick = () => openArchive(data.page-1);
      get("ArchiveNext").onclick = () => openArchive(data.page+1);
      if (opening) archive.showModal();
    } catch (e) {
      if (current()) archiveError(e);
    } finally {
      if (requestId===archiveRequest) {
        archiveBusy=false;
        controls();
      }
    }
  }
  get("ArchiveClose").onclick = () => archive.close();

  // Slot, batch, filename and native stamp distinguish duplicate names
  // across game windows. Never retain full-size screenshots in the cache.
  const renditions=new Map(), watching=new Map(), quality=new WeakMap();
  let bytes=0;
  function remember(key,src) {
    if (renditions.has(key)) bytes-=renditions.get(key).length;
    renditions.delete(key);
    renditions.set(key,src);
    bytes+=src.length;
    while (bytes>12*1024*1024 || renditions.size>72) {
      const first=renditions.keys().next().value;
      bytes-=renditions.get(first).length;
      renditions.delete(first);
    }
  }
  function stopThumbnails() {
    for (const dispose of watching.values()) dispose();
    watching.clear();
  }
  function forgetThumbnails() {
    stopThumbnails();
    renditions.clear();
    bytes=0;
  }
  async function thumbnail(show,image,current,edge) {
    const state=quality.get(show);
    if (state?.edge>=edge && show.firstElementChild?.naturalWidth) return;
    const key=JSON.stringify([id,stamp(image),edge]);
    try {
      let src=renditions.get(key);
      if (src) remember(key,src);
      else {
        const result=await request({kind:"preview", id, slot:owner.get(image), image, large:false, edge});
        if (!current()) return;
        src="data:image/png;base64,"+result.png;
        // Old cores cannot confirm the requested rendition.
        if (result.previewWidth && result.previewHeight) remember(key,src);
      }
      if (!current()) return;
      const img = new Image();
      img.alt = image.name;
      img.draggable = false;
      img.dataset.userText = "";
      img.src = src;
      await img.decode();
      if (!current() || quality.get(show)?.edge>=edge) return;
      quality.set(show,{edge});
      show.replaceChildren(img);
      show.removeAttribute("aria-description");
      show.disabled = false;
    } catch (e) {
      if (!current() || show.firstElementChild?.naturalWidth) return;
      show.textContent = "Нет превью";
      show.setAttribute("aria-description",error(e));
    }
  }

  function fillThumbnails(rows,data,prepared,current) {
    // Only visible cards get DPR-sized upgrades. Finish the rest of the page
    // with small previews in the background. Scrolling promotes a pending job.
    const visibleJobs=new Map(), tail=new Map(), pending=new Set();
    let running=0;
    function pump() {
      while (current() && running<2 && (visibleJobs.size || tail.size)) {
        const queue=visibleJobs.size ? visibleJobs : tail;
        const [show,{image,edge}]=queue.entries().next().value;
        if (pending.has(show)) return;
        queue.delete(show);
        if (!show.isConnected) continue;
        pending.add(show);
        running++;
        thumbnail(show,image,current,edge).finally(()=>{
          pending.delete(show);
          running--;
          pump();
        });
      }
    }
    const initialCount=visibleSlots(get("Grid"),false);
    for (const [i,{image}] of data.items.entries()) {
      const show=rows[i].querySelector(".media-frame");
      if (!prepared.has(show)) {
        if (i<initialCount) {
          visibleJobs.set(show,{image,edge:HarborImages.tier(show.getBoundingClientRect().width)});
        } else tail.set(show,{image,edge:320});
      }
      watching.set(show, HarborImages.watch(show,edge=>{
        if (!current() || quality.get(show)?.edge>=edge) return;
        tail.delete(show);
        visibleJobs.set(show,{image,edge});
        pump();
      }));
    }
    pump();
  }

  // Predict the visible rows at the destination scroll position. Use only
  // the fixed parts of the card as a lower bound: old filenames may wrap
  // onto more lines than the new ones, even in a grid of identical width.
  function visibleSlots(grid,paging) {
    const viewport=get("Body"), style=getComputedStyle(grid);
    const columns=style.gridTemplateColumns.split(" ").length;
    const top=grid.getBoundingClientRect().top+(paging ? viewport.scrollTop : 0);
    const visible=viewport.getBoundingClientRect().bottom-top;
    const gap=parseFloat(style.columnGap) || 0;
    const width=(grid.clientWidth-(columns-1)*gap)/columns;
    const caption=grid.querySelector("figcaption");
    const padding=caption ? parseFloat(getComputedStyle(caption).paddingTop) : 0;
    const actions=grid.querySelector(".gallery-card-actions")?.offsetHeight || 0;
    const step=Math.max(1,Math.floor((width-2)*9/16)+padding*2+actions+gap);
    return columns*Math.max(1,Math.ceil(visible/step));
  }

  async function reload(retain = false, target = number) {
    if (album.hidden) return;
    const batch = ++generation;
    const grid = get("Grid");
    const previous = new Map();
    const paging=retain && target!==number;
    if (retain && contents) {
      // Keep surviving nodes and already decoded PNGs in place. A replaced
      // file, a different game window or a different build never shares one.
      contents.items.forEach(({image},i)=>previous.set(stamp(image),grid.children[i]));
    } else {
      if (archive.open) archive.close();
      closePreview();
      contents = undefined;
      selected.clear();
      grid.replaceChildren();
      get("Pages").hidden = true;
      get("Empty").hidden = !!id;
      get("Empty").textContent = id ? "" : "У вас пока нет скриншотов";
      album.querySelector(".gallery-controls").hidden = !id;
      trashButton(0);
      selection();
      controls();
    }
    if (!id) return;
    const current = () => batch === generation && !album.hidden;
    try {
      const data = await readInventory(gallery(id,false,target), () => {
        if (current() && !contents) {
          get("Empty").textContent = "Читаем снимки…";
          get("Empty").hidden = false;
        }
      });
      if (!current()) return;
      const rows = data.items.map(item => previous.get(stamp(item.image)) || card(item));
      // Reveal the new page atomically, including its lower visible rows.
      // Bound concurrent decodes; the offscreen tail loads after the swap.
      const prepared=new Set();
      if (retain && rows.length) {
        const end=Math.min(rows.length,visibleSlots(grid,paging));
        const prior=grid.querySelector(".media-frame");
        const edge=HarborImages.tier(prior?.getBoundingClientRect().width || 320);
        let cursor=0;
        const prepare=async ()=>{
          while (cursor<end && current()) {
            const i=cursor++, frame=rows[i].querySelector(".media-frame");
            await thumbnail(frame,data.items[i].image,current,edge);
            prepared.add(frame);
          }
        };
        await Promise.all(Array.from({length:Math.min(2,end)},prepare));
        if (!current()) return;
      }
      const viewport=get("Body"), top=viewport.scrollTop;
      contents = data;
      number = data.page;
      selected.clear();
      const remembered = selections.get(selectionKey());
      if (remembered) data.items.forEach(({image}, i) => {
        if (remembered.has(stamp(image))) selected.add(i);
      });
      get("Empty").hidden = !!data.items.length;
      get("Empty").textContent = "Снимков пока нет. В Minecraft нажми F2.";
      const keep = new Set(rows);
      for (const node of previous.values()) if (node && !keep.has(node)) node.remove();
      rows.forEach((node,i) => {
        if (grid.children[i]!==node) grid.insertBefore(node,grid.children[i] || null);
      });
      get("Pages").hidden = data.pages < 2;
      get("Page").textContent = (number + 1) + " / " + data.pages;
      selection();
      controls();
      if (retain) viewport.scrollTop=paging ? 0 : top;
      if (!archive.open) {
        gallery(id,true,0).then(trash => {
          if (current()) trashButton(trash.total);
        }).catch(e => { if (current()) report(e); });
      }
      stopThumbnails();
      fillThumbnails(rows,data,prepared,current);
    } catch (e) {
      if (current()) {
        controls();
        if (!contents) {
          get("Empty").hidden = false;
          get("Empty").textContent = error(e);
        }
        report(e);
      }
    }
  }

  // Reversible moves retain Rust's exact stamp and single-use plan validation
  // without interrupting the gallery with an extra confirmation dialog.
  async function change(action, images) {
    if (working || !images.length) return;
    const batch = generation;
    let committed = false;
    working = true;
    selection();
    controls();
    try {
      const groups = new Map(), profile=id;
      for(const image of images) {
        const slot=owner.get(image);
        if(!groups.has(slot)) groups.set(slot,[]);
        groups.get(slot).push(image);
      }
      for(const [slot,files] of groups) {
        if(batch!==generation) return;
        const p=await request({kind:"planImages",action,id:profile,slot,images:files});
        if(batch!==generation) {
          await request({kind:"discard",token:p.token});
          return;
        }
        await request({kind:"confirm",token:p.token,name:""});
        committed = true;
        if (action==="trash") { renditions.clear(); bytes=0; }
      }
      if(batch===generation) {
        notify((action==="erase" ? "Снимки удалены навсегда" : action==="restore" ? "Снимки восстановлены" : "Снимки перемещены в удалённые") + " · " + (images.length===1 ? images[0].name : images.length));
        // Erasing never touches the visible gallery. Restoring updates it
        // behind the same open dialog, without a close/open transition.
        if (action!=="erase") await reload(true);
        if (album.hidden || id!==profile) return;
        if (archive.open) await openArchive(archivePage,true);
        else if (action==="erase") {
          const trash=await gallery(id,true,0);
          if (batch===generation) trashButton(trash.total);
        }
      }
    } catch (e) {
      if (batch === generation) {
        // Slots commit independently. Keep only surviving shots selected
        // for retry when a later slot fails to move its files.
        if (committed && action==="trash") {
          await reload(true);
          if (generation!==batch+1 || album.hidden) return;
        }
        if (archive.open) archiveError(e);
        else report(e);
      }
    } finally {
      working = false;
      selection();
      controls();
    }
  }

  async function purgeRow(row,name) {
    if (working || interfaceLocked() || !row.isConnected) return;
    const profile=row.dataset.profile;
    const target=model.deleted.find(p=>p.id===profile && p.name===name);
    if(!target) return;
    working=true;
    row.inert=true;
    try {
      const plan=await request({kind:"planBuild",id:profile,backups:false});
      if(!row.isConnected || plan.name!==name || !plan.token || interfaceLocked()) {
        await request({kind:"discard",token:plan.token});
        return;
      }
      await request({kind:"confirm",token:plan.token,name});
      await BuildCovers.forget(profile);
      await update();
      notify("Сборка удалена навсегда · " + name);
    } catch(e) {report(e);}
    finally {working=false;row.inert=false;}
  }
  get("All").onclick = () => {
    if (!contents || working) return;
    const pick=selected.size!==contents.items.length;
    selected.clear();
    if (pick) contents.items.forEach((_,i) => selected.add(i));
    selection();
  };
  get("Back").onclick = () => closePreview(true);
  get("Older").onclick = () => display(currentIndex-1);
  get("Newer").onclick = () => display(currentIndex+1);
  document.addEventListener("keydown", event => {
    if (album.hidden || document.querySelector("dialog[open]") || event.defaultPrevented ||
        event.altKey || event.ctrlKey || event.metaKey || event.target.closest("select,input,textarea")) return;
    if (event.key === "Escape") {
      if (!viewer.hidden) closePreview(true);
      else back();
    } else if (!viewer.hidden && ["ArrowRight","ArrowLeft"].includes(event.key)) {
      const rtl = document.documentElement.dir === "rtl";
      display(currentIndex + ((event.key === "ArrowRight") !== rtl ? 1 : -1));
    } else return;
    event.preventDefault();
  });
  const firstPage = () => { get("Body").scrollTop = 0; number = 0; reload(); };
  async function pageTo(target) {
    if (working || !contents || target<0 || target>=contents.pages) return;
    working=true;
    selection();
    controls();
    try { await reload(true,target); }
    finally {
      working=false;
      selection();
      controls();
    }
  }
  get("Prev").onclick = () => pageTo(number-1);
  get("Next").onclick = () => pageTo(number+1);
  get("Toggle").onclick = () => openArchive();
  const chosen = () => [...selected].map(i => contents.items[i].image);
  get("Delete").onclick = () => change("trash",chosen());

  function render() {
    if (album.hidden) {
      if (visible) {
        ++generation;
        ++archiveRequest;
        archiveBusy=false;
        if (archive.open) archive.close();
        closePreview();
        contents = undefined;
        selected.clear();
        forgetThumbnails();
        get("Grid").replaceChildren();
        visible = false;
      }
      return;
    }
    const profile = model.profiles.find(p=>p.id===id);
    if(!profile){show("builds");return;}
    get("AlbumTitle").dataset.profile=profile.name;
    if(!visible){visible=true;firstPage();}
    controls();
  }
  function open(profile) {
    if(!model.profiles.some(p=>p.id===profile)) return;
    id=profile;
    visible=false;
    show("mediaAlbum");
  }
  function back(){
    const profile=id;
    show("builds");
    BuildsClassic.focusRow(profile,".image");
  }
  get("Mine").onclick=back;

  const trash = document.getElementById("deleted");
  const addPurge = () => {
    for (const row of trash.querySelectorAll(".build-row[data-profile]")) {
      if (row.querySelector(".media-purge")) continue;
      const name = row.querySelector("strong")?.textContent || "";
      const purge = button("trash","Удалить навсегда · " + name, () => purgeRow(row,name));
      purge.classList.add("trash","media-purge");
      purge.disabled = interfaceLocked();
      row.append(purge);
    }
  };
  new MutationObserver(addPurge).observe(trash,{childList:true});
  addPurge();
  return {render,open};
}
let gallery;
window.MediaGallery={
  render(){
    if (page==="builds" || page==="mediaAlbum") gallery ??= mountMedia();
    gallery?.render();
  },
  open(id){ (gallery ??= mountMedia()).open(id); }
};
document.addEventListener("click", e=>{
  if(e.target.closest("[data-open-media]") && active()) MediaGallery.open(active().id);
});

