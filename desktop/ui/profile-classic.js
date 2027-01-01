"use strict";

// Keep the character form mounted across wardrobe reads and preview changes.
// A nickname change switches the local UUID in Rust, so never edit the old
// wardrobe until the new selection is known.
window.ProfileClassic = (() => {
  const panel = $("#characterCard"), nick = $("#nick"), request = $("#pickSkin");
  const shapes = [$("#skinClassic"), $("#skinSlim")], note = $("#profileSaveStatus");
  const preview = $("#characterPreview");
  let lastHint = "";
  const walk = $("#skinWalk"), layer = $("#skinLayer");
  const pickCape = $("#pickCape"), resetAppearance = $("#resetAppearance");
  let preview3d, currentCape = null, capeBlocked = true;
  function clearPreview() {
    preview3d?.dispose();
    preview3d = null;
    currentCape = null;
    previewKey = "";
    preview.replaceChildren();
    walk.parentElement.hidden = true;
  }
  const active = () => page === "skins";
  let timer, pending = false, writing = false, savingName = "", nameAtStart, queued = false;
  let blocked = false, pickerBlocked = true, frozenModel = false;
  let previewKey = "", selectedModel = "classic", account = "";
  const invalidNick = "Ник должен содержать от 3 до 16 латинских букв, цифр или знаков подчёркивания.";
  const locked = () => pending || writing;

  function status(text = "", failed = false) {
    const saving = text === "Сохраняем…";
    note.hidden = !saving;
    note.textContent = saving ? text : "";
    if (text && !saving) DownloadDock.warn(text,"nickname");
    else DownloadDock.clearAlert("nickname");
    const invalid = failed && !nick.validity.valid;
    nick.setAttribute("aria-invalid", String(invalid));
    nick.toggleAttribute("data-field-warning", invalid);
    if (invalid) nick.setAttribute("aria-errormessage", "importIssue");
    else nick.removeAttribute("aria-errormessage");
  }
  function promptName() {
    if (!nick.validity.valid)
      status(nick.value ? invalidNick : "Укажи ник в профиле игрока.", true);
    nick.focus();
  }
  function controls() {
    nick.disabled = interfaceLocked() || blocked;
    request.disabled = locked() || pickerBlocked;
    pickCape.disabled = locked() || capeBlocked;
    resetAppearance.disabled = pickCape.disabled || resetAppearance.hidden;
    for (const button of shapes) {
      button.disabled = locked() || frozenModel;
      button.setAttribute("aria-pressed", String(selectedModel === button.value));
    }
    $("#skins").inert = locked() && !panel.hidden && active();
  }
  function reset() {
    clearTimeout(timer);
    pending = false;
    nameAtStart = model.nickname;
    nick.value = model.nickname || "";
    status();
    controls();
  }
  async function save() {
    clearTimeout(timer);
    if (!pending) return;
    // The local disk can be slower than the debounce interval. Coalesce
    // a second edit and send it as soon as the first commit completes.
    if (writing) {
      queued = true;
      return;
    }
    if (nameAtStart !== model.nickname) return reset();
    if (!nick.validity.valid) {
      status(invalidNick, true);
      controls();
      return;
    }
    if (nick.value === model.nickname) return reset();
    if (interfaceLocked() || blocked) {
      status("Дождись завершения операции.", true);
      controls();
      return;
    }
    pending = false;
    queued = false;
    writing = true;
    savingName = nick.value;
    status("Сохраняем…");
    controls();
    try {
      await commit("preferences", {nickname:savingName, memoryMb:model.autoMemory ? 0 : model.memoryMb});
      nameAtStart = model.nickname;
      if (!pending) status();
    } catch (e) {
      if (!pending) {
        pending = true;
        status(e?.message || String(e), true);
      }
    } finally {
      writing = false;
      controls();
      if (queued && pending) save();
    }
  }
  function change() {
    clearTimeout(timer);
    queued = false;
    pending = nick.value !== (writing ? savingName : model.nickname);
    // Validate the entire value, including a pasted suffix beyond column 16.
    // An invalid input must never switch wardrobes or schedule a disk write.
    if (!nick.validity.valid) {
      status(invalidNick, true);
      controls();
      return;
    }
    status(pending && model.nickname
      ? "Персональный гардероб связан с ником. При смене ника откроется другой гардероб." : "");
    controls();
    if (pending) timer = setTimeout(save, 900);
  }
  nick.oninput = change;
  nick.onchange = save;
  nick.onkeydown = e => {
    if (e.isComposing) return;
    if (e.key === "Enter") { e.preventDefault(); save(); }
    if (e.key === "Escape" && !writing) reset();
  };

  function render() {
    if (!model) return;
    if (!active()) {
      $("#skins").inert = false;
      return;
    }
    if (nameAtStart === undefined || !writing && nameAtStart !== model.nickname) reset();
    else if (!pending && !writing && nick.value !== model.nickname) nick.value = model.nickname || "";
    controls();
  }
  function present({library, item, running, fitting, room, pick, edit, chooseCape, clearAppearance, readers}) {
    panel.hidden = false;
    blocked = room;
    render();
    const full = library && library.items.length >= 128 && !item?.currentOnly;
    pickerBlocked = !library || running || full;
    capeBlocked = !library?.name || running;
    pickCape.onclick = () => { if (!locked() && !capeBlocked) chooseCape(); };
    resetAppearance.hidden = !(library?.active || library?.cape);
    resetAppearance.onclick = () => {
      if (!resetAppearance.disabled) clearAppearance();
    };
    frozenModel = !library || (running && !fitting) || !!item?.invalid || !!item?.legacy;
    const selectable = item && !item.invalid;
    const valid = selectable && !!item.png;
    const sameAccount=library && account === library.account;
    if (library && !sameAccount) {
      account = library.account;
      selectedModel = "classic";
    }
    if (item || previewKey) selectedModel = selectable && !item.legacy ? item.model : "classic";
    for (const button of shapes) {
      button.onclick = () => {
        if (locked() || frozenModel || selectedModel === button.value) return;
        if (selectable) edit(button.value);
        else {
          selectedModel = button.value;
          controls();
        }
      };
    }
    request.onclick = () => {
      if (locked() || pickerBlocked) return;
      if (!library.name) {
        DownloadDock.warn("Укажи ник в профиле игрока.","nickname");
        nick.focus();
        return;
      }
      pick();
    };
    $("#characterEmpty").hidden = !!valid;
    $("#characterEmpty small").textContent = item?.standard ? item.name : "Предпросмотр скина";
    preview.hidden = !valid;
    // An arm edit may allocate a new wardrobe id for the same texture.
    // Keep the camera, walking cycle and layer controls on the same canvas.
    const key = valid ? item.detailId || item.detail || item.png : "";
    const cape = library?.capeDetail || library?.cape || null;
    const capeKey=library?.capeDetailId || cape;
    if (previewKey !== key || currentCape !== capeKey || (valid && !sameAccount)) {
      const oldCanvas = valid && sameAccount ? preview3d?.canvas : null;
      const pose = oldCanvas ? preview3d.poseFor(item) : undefined;
      clearPreview();
      previewKey = key;
      currentCape = capeKey;
      if (valid) {
        preview3d = SkinPreview.interactive(item, cape, walk, layer, pose, oldCanvas, library?.cape, readers);
        preview.replaceChildren(preview3d.canvas);
        walk.parentElement.hidden = false;
      }
    } else if (valid) preview3d.setModel(selectedModel);
    // Re-renders while a game is running must not extend the five-second
    // timer. Only a new warning or a new character can start it again.
    const hint = item?.invalid ? "Этот PNG повреждён или отсутствует. Удали запись и добавь файл снова." :
      library?.renderError || (full ? "В гардеробе уже 128 скинов." :
      item?.legacy ? "Для формата 64 × 32 доступна только классическая модель." :
      valid && library.renderAvailable === false && model.profiles.find(p=>p.id === model.active)?.loader === "vanilla"
        ? "Для этой версии Vanilla локальный скин недоступен." : "");
    if (hint !== lastHint) {
      lastHint = hint;
      DownloadDock.warn(hint, "skinHint");
    }
    controls();
  }
  return {render, present, locked, clearPreview, promptName, get model() { return selectedModel; }};
})();
