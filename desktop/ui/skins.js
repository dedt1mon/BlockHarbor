"use strict";

const Skins = (() => {
  const panel = document.querySelector("#skins");
  const dialog = document.querySelector("#skinDialog");
  const codes = {
    INVALID_SKIN: "Не удалось прочитать скин. Выбери статичный PNG либо несжатый BMP или TGA до 2048×2048.",
    SKIN_TOO_LARGE: "Размер скина больше 32 МиБ.",
    SKIN_DIMENSIONS: "Нужна развёртка скина шириной 16–2048 пикселей. Квадратная подходит для Classic и Slim, 2:1 только для Classic.",
    ANIMATED_SKIN: "Анимированный PNG не подходит. Выбери статичный скин."
  };
  const hints = {pick: "Выбери PNG, BMP или TGA…", input: "Проверяем текстуру…", profile: "Загружаем профиль Minecraft…",
    upload: "Загружаем скин в Minecraft…", reset: "Сбрасываем скин…", cape: "Обновляем плащ…"};
  const worn = () => library?.items.find(i => i.id === library.active && !i.invalid);
  let library, scope = "", running = "", fitting;
  // Native writes outlive the tab. Do not serialize unrelated local profiles.
  const writes = new Map();
  let revision = 0, limit = 16, liveKey = "";
  let session = null, room = false;
  const message = e => {
    const raw = String(e?.message || e);
    if (Object.hasOwn(codes, raw)) return codes[raw];
    if (Object.hasOwn(skinText.ru, raw)) return skinText.ru[raw];
    return raw;
  };

  function el(tag, text = "", cls = "", id = "") {
    const n = document.createElement(tag);
    if (text) n.textContent = text;
    if (cls) n.className = cls;
    if (id) n.id = "skin" + id;
    return n;
  }
  function block(cls, ...children) {
    const n = el("div", "", cls);
    n.append(...children);
    return n;
  }
  const info = text => el("p", text);
  function button(id, caption, click, icon = "", cls = "btn", disabled = false) {
    const b = el("button", "", cls, id);
    b.type = "button";
    if (icon) b.innerHTML = ic(icon);
    b.append(caption);
    b.disabled = disabled || !!running;
    b.onclick = click;
    return b;
  }
  function language(n, lang) {
    n.lang = lang;
    n.dir = lang === "ar" ? "rtl" : "ltr";
    return n;
  }
  function focus(id) {
    if (id) document.getElementById(id)?.focus({preventScroll: true});
  }
  const context = () => JSON.stringify([model.nickname, active()?.id]);
  const current = ticket => revision === ticket && page === "skins" && context() === scope;
  async function send(action, fields = {}, after = null, wearNow = false) {
    if (running) return;
    const desiredModel = wearNow ? ProfileClassic.model : null;
    const token = revision;
    const submit = dialog.open;
    const oldFocus = document.activeElement?.id;
    const op = {action, ...fields};
    if (!["status", "input", "pick"].includes(action)) op.account = library.account;
    running = action;
    DownloadDock.clearAlert("skin");
    if (submit) {
      for (const n of dialog.querySelectorAll("button,input,select")) n.disabled = true;
      dialog.querySelector("#skinConfirm").textContent = hints[action] || "Сохраняем…";
    }
    draw();
    const name = model.nickname;
    let candidate, request;
    try {
      // A cape picker deliberately releases the native wardrobe lock.
      // A read started on re-entry could otherwise return the old appearance.
      if (action === "status") {
        const pending = fitting?.done || writes.get(name);
        if (pending) {
          try { await pending; }
          catch (e) { if (current(token)) DownloadDock.warn(message(e), "skin"); }
          if (!current(token)) return;
        }
      }
      request = invoke("skins", {op});
      if (op.account) writes.set(name, request);
      const result = await request;
      if (!current(token)) return;
      if (submit) dialog.close();
      if (action === "input" || action === "pick") candidate = result;
      else library = result;
      if (library?.error) DownloadDock.warn(message(library.error),"skin");
      if (after) after(result);
    } catch (e) {
      if (!current(token)) return;
      DownloadDock.warn(message(e),"skin");
    } finally {
      if (request && writes.get(name) === request) writes.delete(name);
      if (current(token)) {
        running = "";
        if (submit && dialog.open) {
          for (const n of dialog.querySelectorAll("button,input,select")) n.disabled = false;
          const yes = dialog.querySelector("#skinConfirm");
          yes.textContent = yes.dataset.caption;
          focus(oldFocus);
        }
        draw();
        if (candidate && desiredModel) equip(candidate, desiredModel);
        else if (!dialog.open) focus(oldFocus === "resetAppearance" && $("#resetAppearance").hidden ? "pickSkin" : oldFocus);
      }
    }
  }

  function prompt(title, content, caption, commit) {
    if (dialog.open || running) return;
    language(dialog, "ru");
    const close = button("Close", "", () => { if (!running) dialog.close(); }, "close", "tool");
    close.setAttribute("aria-label", "Закрыть");
    const heading = block("skin-dialog-head", el("h2", title, "", "Prompt"), close);
    const yes = button("Confirm", caption, commit, "", "btn main");
    yes.dataset.caption = caption;
    dialog.replaceChildren(heading, content, block("skin-footer", yes));
    dialog.showModal();
    dialog.scrollTop = 0;
  }
  dialog.oncancel = e => { if (running) e.preventDefault(); };
  dialog.addEventListener("close", () => { if (!dialog.open) dialog.replaceChildren(); });

  function keep(item) {
    if (!item) return DownloadDock.warn("Сначала выбери скин игрока.","skin");
    const input = el("input", "", "field", "Name");
    input.value = "Мой скин";
    input.dir = "auto";
    input.required = true;
    input.autocomplete = "off";
    const title = el("label", "Название");
    title.append(input);
    prompt("Сохранить скин в гардероб", title, "Сохранить", () => {
      const value = input.value.trim();
      if (!value || Array.from(value).length > 48 || /[\/\\\p{Cc}]/u.test(value)) {
        DownloadDock.warn("Введи от 1 до 48 знаков без косых черт и управляющих символов.","skin");
        input.focus();
        return;
      }
      send("keep", {id:item.id, name:value}, () => notify("Скин добавлен"));
    });
    input.onkeydown = e => { if (!e.isComposing && e.key === "Enter") $("#skinConfirm").click(); };
    input.focus();
    input.select();
  }

  function equip(item, model) {
    if (!library.name) {
      $("#nick").focus();
      return;
    }
    const shape = item.legacy ? "classic" : model || item.model;
    send("wear", {png:item.detail || item.png, name:item.name, model:shape});
  }

  // Keep one write in flight. The next one, if necessary, takes only the
  // most recent choice. The confirmed library never contains optimistic data.
  function fitArms(item, model) {
    if (running === "fit") {
      fitting.desired = model;
      presentCharacter();
      return;
    }
    if (running || !item || item.legacy || (!item.standard && !library.name)) return;
    const fit = {desired:model, token:revision, account:library.account};
    fitting = fit;
    running = "fit";
    DownloadDock.clearAlert("skin");
    draw();
    fit.done = saveArms(fit, item);
  }
  async function saveArms(fit, item) {
    try {
      let confirmed = item.model, id = item.id;
      const direct=library.wearModel;
      while (confirmed !== fit.desired) {
        const model = fit.desired;
        // An HD model edit never sends the 64px fallback back to Rust.
        // Fitting a saved skin may allocate a different active row.
        const result = await invoke("skins", {op:item.standard ?
          {action:"defaultModel", account:fit.account, model} : direct ?
          {action:"wearModel", account:fit.account, id, model} :
          {action:"wear", account:fit.account, name:item.name, png:item.detail || item.png, model}});
        id=result.active;
        confirmed = model;
        if (current(fit.token)) {
          library = result;
          if (library.error) DownloadDock.warn(message(library.error),"skin");
        }
      }
    } catch (e) {
      if (current(fit.token)) DownloadDock.warn(message(e),"skin");
    } finally {
      fitting = null;
      if (current(fit.token)) {
        running = "";
        draw();
      }
    }
  }

  function exclude(cell, skin) {
    const remove = () => send("unlist", {id:skin.id});
    // A worn skin survives removal of its saved card. A different skin
    // needs confirmation, kept inline instead of a second window.
    if (!skin.invalid && library.active === skin.id) return remove();
    const cancel = button("", "Отмена", () => {
      draw();
      document.querySelector('.wardrobe-card [data-remove="' + CSS.escape(skin.id) + '"]')?.focus({preventScroll:true});
    });
    const yes = button("", "Удалить", remove, "trash", "btn danger");
    const actions = cell.querySelector(".wardrobe-actions");
    actions.replaceChildren(cancel, yes);
    actions.onkeydown = e => { if (e.key === "Escape") cancel.click(); };
    cancel.focus({preventScroll:true});
  }

  // Preserve painted thumbnails when only a button, network state or
  // the active outfit changes. Limit the pool to the current visible page.
  let portraits = new Map(), portraitQueue = Promise.resolve();
  // The model and the visible wardrobe portrait can request the same
  // detailed sheet. Share a pending request, never retain a base64 cache.
  const artwork=new Map();
  function fetchArtwork(op, identity) {
    const key=JSON.stringify([op.action,op.account,op.id,identity]);
    if (!artwork.has(key)) {
      const transfer=invoke("skins",{op}).finally(()=>artwork.delete(key));
      artwork.set(key,transfer);
    }
    return artwork.get(key);
  }
  function skinDetail(skin,account) {
    const {id,detailId}=skin;
    return fetchArtwork({action:"wardrobePreview",account,id},detailId);
  }
  function detailReaders(item,library) {
    if (!item || item.invalid) return {};
    const {account,capeDetailId}=library;
    const readers={};
    if (item.hasDetail && !item.detail)
      readers.skin=()=>skinDetail(item,account);
    if (library.hasCapeDetail && !library.capeDetail && capeDetailId)
      readers.cape=()=>fetchArtwork({action:"capePreview",account,detailId:capeDetailId},capeDetailId);
    return readers;
  }
  function wardrobePortrait(skin) {
    const {id, model, png} = skin, account = library.account;
    const node = SkinPreview.render(skin, "front");
    const record = {node, model, png, account, detailId:skin.detailId};
    const current = () => node.isConnected && portraits.get(id) === record && library?.account === account;
    if ((skin.hasDetail || skin.detail) && window.HarborImages) {
      record.stop = HarborImages.watch(node, () => {
        if (record.pending) return;
        record.pending = true;
        // Only one original texture crosses IPC at a time. Once the final
        // pixel-art crop is painted it is reusable at every scale.
        portraitQueue = portraitQueue.then(async () => {
          if (!current() || !HarborImages.isVisible(node)) return;
          // Release the observer closure (including any active HD source)
          // as soon as this one-shot decode starts.
          record.stop();
          record.stop = null;
          const detail = skin.detail || await skinDetail(skin,account);
          if (detail && current()) await SkinPreview.paintPortrait(node, detail, model);
        }).catch(() => {}).finally(() => { record.pending = false; });
      });
    }
    return record;
  }
  // Presets are read-only and identical across profiles. Never pass them to
  // wardrobe actions. Render immediately, retry unavailable assets on re-entry.
  let presetTextures, presetRequest, presetAttempt = -1;
  function requestPresets() {
    if (presetRequest || presetAttempt === revision || (presetTextures?.classic && presetTextures.slim)) return;
    presetAttempt = revision;
    presetRequest = invoke("skins", {op:{action:"standardSkins"}})
      .then(data => {
        presetTextures = data;
        if (page === "skins" && library?.defaultModel && !library.active) presentCharacter();
      })
      .catch(() => {}) // Offline, without a client JAR. Keep the model selectable.
      .finally(() => { presetRequest = null; });
  }
  function presentCharacter() {
    // Match the two 3.x panels. The main preview is the texture worn by
    // the player, never the first saved item or a previous viewer selection.
    const active = library?.items.find(i => i.id === library.active);
    const editing = running === "fit";
    const preset = library?.defaultModel && !library.active;
    if (preset) requestPresets();
    const model = editing ? fitting.desired : library?.defaultModel;
    const item = preset
      ? {standard:true, model, name:model === "slim" ? "Alex" : "Steve", png:presetTextures?.[model]}
      : editing ? {...active, model} : active;
    ProfileClassic.present({
      library, item,
      running:!!running, fitting:editing, room,
      readers:detailReaders(item,library),
      pick: () => library.wearModel
        ? send("pickWear",{model:ProfileClassic.model})
        : send("pick", {}, null, true),
      chooseCape: () => send("pickCape"),
      clearAppearance: () => send("resetAppearance"),
      edit: model => fitArms(preset ? item : active, model)
    });
  }
  function character() {
    presentCharacter();
    const item = worn();
    const previous=portraits;
    portraits=new Map();
    const gallery = block("wardrobe-grid");
    const save = button("Save", "Сохранить текущий скин", () => keep(item), "plus", "btn", !item);
    const heading = block("wardrobe-heading", el("h3", "Гардероб"), save);
    const scroll = block("wardrobe-scroll",gallery);
    scroll.tabIndex = 0;
    scroll.setAttribute("role","region");
    scroll.setAttribute("aria-label",heading.querySelector("h3").textContent);
    const wardrobe = block("panel wardrobe-panel", heading, scroll);
    panel.append(wardrobe);
    if (!library) {
      for (const entry of previous.values()) entry.stop?.();
      if (running) gallery.append(info("Открываем гардероб…"));
      return;
    }
    const saved = library.items.filter(skin => !skin.currentOnly);
    if (!saved.length) {
      const empty = el("p", "", "empty");
      empty.append(el("span","В гардеробе пока пусто."), el("span",
        item ? "Сохрани скин, чтобы быстро надеть его снова." :
          "Перетащи PNG, BMP или TGA в гардероб или выбери скин выше.", "wardrobe-guide"));
      gallery.append(empty);
    }
    for (const skin of saved.slice(0, limit)) {
      const title = el("strong", skin.name);
      title.translate = false;
      title.dir = "auto";
      const type = skin.invalid ? "Файл недоступен" : skin.model === "slim" ? "Slim" : "Classic";
      const preview = el("div", skin.invalid ? "PNG" : "", "wardrobe-picture");
      if (!skin.invalid) {
        const old=previous.get(skin.id);
        const portrait = old && old.model===skin.model && old.png===skin.png && old.account===library.account &&
          (!skin.detailId || skin.detailId===old.detailId) ? old : wardrobePortrait(skin);
        portrait.node.ariaLabel=skin.name || "Minecraft";
        portraits.set(skin.id, portrait);
        preview.append(portrait.node);
      }
      const cell = el("article", "", "wardrobe-card");
      const wear = button("", "Надеть", () => {
        send("select", {id:skin.id});
      }, "check", "btn", !library.name || !!skin.invalid);
      wear.dataset.skin = skin.id;
      const remove = button("", "Удалить", () => exclude(cell,skin), "trash", "btn danger");
      remove.dataset.remove = skin.id;
      cell.append(preview, title, el("small", type), block("wardrobe-actions", wear, remove));
      gallery.append(cell);
    }
    for (const [id,entry] of previous) if (portraits.get(id)!==entry) entry.stop?.();
    if (limit < saved.length) scroll.append(button("More", "Показать ещё", () => { limit += 16; draw(); }, "down"));

  }

  function network(state) {
    const wasOpen = room, prior = session;
    room = ["host", "guest"].includes(state.role);
    session = room ? state.skins : null;
    const key = JSON.stringify([room, session], (k, v) => k === "png" ? undefined : v);
    if (key !== liveKey) {
      liveKey = key;
      if (session?.error && session.error !== prior?.error)
        DownloadDock.warn(message(session.error),"roomSkin");
      else if (session?.renderError && session.renderError !== prior?.renderError)
        DownloadDock.warn(session.renderError,"roomSkin");
      if (page === "skins" && library && room !== wasOpen) draw();
    }
  }
  function draw() {
    if (page !== "skins") return;
    const focused = document.activeElement;
    const id = !dialog.open && (panel.contains(focused)
      || $("#characterCard").contains(focused)) ? focused.id : "";
    const previous = panel.querySelector(".wardrobe-scroll")?.scrollTop || 0;
    panel.replaceChildren();
    character();
    const scroll = panel.querySelector(".wardrobe-scroll");
    if (scroll) scroll.scrollTop = previous;
    if (!library && !running) panel.prepend(button("Retry", "Повторить", () => send("status"), "refresh"));
    focus(id);
  }

  // Desktop clients and the in-game picker share the same account index.
  // Read only a change number while visible, never poll decoded textures.
  let seenRevision, reading = false;
  if (window.__BH_DESK) setInterval(async () => {
    if (reading || running || page !== "skins" || dialog.open || document.hidden) return;
    reading = true;
    const before = revision;
    try {
      const now = await invoke("desk",{op:{kind:"wardrobeRevision"}});
      if (before !== revision || page !== "skins" || running || dialog.open || now == null) return;
      if (now !== seenRevision && library?.wardrobeRevision !== now) await send("status");
      seenRevision = now;
    } catch { /* Launcher shutdown. Reopening the profile always reads status. */ }
    finally { reading = false; }
  }, 850);
  let blocked = false;
  function sync() {
    const key = page === "skins" ? context() : "";
    if (scope !== key) {
      revision++;
      scope = key;
      running = "";
      library = null;
      limit = 16;
      panel.replaceChildren();
      for (const entry of portraits.values()) entry.stop?.();
      portraits.clear();
      ProfileClassic.clearPreview();
      if (dialog.open) dialog.close();
      if (!key) return;
      send("status");
    }
    if (key && blocked !== interfaceLocked()) {
      blocked = interfaceLocked();
      draw();
    }
  }

  // The sync module also guards window-level navigation on drops. Only
  // consume a file event targeting the active wardrobe and leave other
  // import surfaces intact.
  const allowed = cape => page === "skins" && !dialog.open && !ProfileClassic.locked() &&
    !running && library?.name;
  // A 2:1 file can be a legacy skin. Only an explicit drop on Choose Cape
  // targets the cape; the stage and wardrobe continue to accept both skins.
  const capeTarget = event => !!event.target.closest?.("#pickCape");
  const capeError = "Для плаща выбери PNG, BMP или TGA до 32 МиБ. Подходит формат 2:1 шириной 16–2048 пикселей или 22×17 с целым масштабом до 32×.";
  let dropId=0;
  for (const target of [panel, document.getElementById("characterCard")]) {
    target.addEventListener("dragover", dragover);
    target.addEventListener("dragleave", event => {
      if (!target.contains(event.relatedTarget)) target.classList.remove("skin-drag");
    });
    target.addEventListener("drop", drop);
  }
  function dragover(event) {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    event.stopPropagation();
    const ready=!!allowed(capeTarget(event));
    event.dataTransfer.dropEffect = ready ? "copy" : "none";
    event.currentTarget.classList.toggle("skin-drag", ready);
  }
  async function drop(event) {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    event.stopPropagation();
    event.currentTarget.classList.remove("skin-drag");
    const cape=capeTarget(event);
    if (!allowed(cape)) {
      if (!running && !library?.name) DownloadDock.warn("Укажи ник в профиле игрока.","nickname");
      return;
    }
    const files = event.dataTransfer.files;
    const file = files[0];
    const ticket=revision, id=++dropId;
    const active=()=>current(ticket) && id===dropId && allowed(cape);
    const warn=text=>DownloadDock.warn(text,"skin");
    if (files.length!==1 || !/\.(png|bmp|tga)$/i.test(file.name) || !file.size ||
        file.size>SkinPreview.maxBytes) {
      return warn("Перетащи один файл PNG, BMP или TGA размером до 32 МиБ.");
    }
    try {
      const bytes=new Uint8Array(await file.slice(0,54).arrayBuffer());
      if (!active()) return;
      const error=SkinPreview.header(bytes,cape,true,file.name.slice(-3).toLowerCase());
      if (error) return warn(cape ? capeError : codes[error]);
      // Read one bounded file, without building a 32 MiB intermediate
      // binary string. Rust verifies chunks, CRC, alpha and dimensions.
      const png=await new Promise((resolve,reject)=>{
        const reader=new FileReader();
        reader.onerror=reader.onabort=reject;
        reader.onload=()=>resolve(reader.result.slice(reader.result.indexOf(",")+1));
        reader.readAsDataURL(file);
      });
      if (!active()) return;
      if (cape) return send("setCape",{png});
      const name=file.name.slice(0,-4);
      if (library.wearModel) return send("dropWear",{png,name,model:ProfileClassic.model});
      return send("input",{png,name},null,true);
    } catch { if (active()) warn("Не удалось прочитать файл скина."); }
  }

  return {sync, network};
})();
