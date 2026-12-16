/* Player edits are partial, ordered writes; Minecraft jobs remain independent. */
(() => {
  const fields = {nick: "nickname", realName: "realName", skinModel: "model"};
  const session = window.crypto?.randomUUID?.()
    || Date.now().toString(16).padStart(12, "0") + Math.random().toString(16).slice(2, 22).padEnd(20, "0");
  let saver = null, acknowledgedRevision = 0, fileRevision = 0, selectionRevision = 0;
  let checkingFile = null, failedSelection = null, selectionError = "", validation = {}, paused = 0;
  let saveStatus = {state: "saved"};
  let exclusiveTail = Promise.resolve(), exclusivePending = 0;
  const blocked = () => paused || (typeof profileJob !== "undefined" && profileJob)
    || (typeof profileSubmission !== "undefined" && profileSubmission);

  function snapshot() {
    const draft = characterDraft(), values = {}, revisions = {};
    validation = {};
    for (const [id, name] of Object.entries(fields)) {
      if (!draft.dirty[name]) continue;
      const value = String(draft[name] ?? "").trim();
      const valid = name === "model" ? ["classic", "slim"].includes(value)
        : (name === "realName" && !value) || /^[A-Za-z0-9_]{3,16}$/.test(value);
      if (valid) { values[name] = value; revisions[name] = draft.revisions[name]; }
      else validation[id] = bhAppText("Ник должен содержать от 3 до 16 латинских букв, цифр или знаков подчёркивания.");
    }
    if (draft.file) {
      values.model = draft.model;
      revisions.model = draft.revisions.model;
    }
    return {values, revisions, file: draft.file, fileRevision};
  }
  function capture() {
    if (view === "profile") captureCharacterFields();
  }
  function showStatus() {
    const error = Object.values(validation)[0] || selectionError
      || (saveStatus.state === "error" ? saveStatus.error?.message || bhAppText("Не удалось сохранить параметры персонажа.") : "");
    const status = document.getElementById("profileSaveStatus");
    if (status) { status.hidden = !error; status.textContent = error; }
    const retry = document.getElementById("profileSaveRetry");
    if (retry) retry.hidden = saveStatus.state !== "error" && !failedSelection;
    for (const id of ["nick", "realName"]) {
      const control = document.getElementById(id);
      if (!control) continue;
      control.setCustomValidity?.(validation[id] || "");
      control.setAttribute?.("aria-invalid", String(Boolean(validation[id])));
      if (validation[id]) control.setAttribute?.("aria-describedby", "profileSaveStatus");
      else control.removeAttribute?.("aria-describedby");
    }
  }
  function applySaved(entry, result, revision) {
    if (result.profileRevision > revision || revision < acknowledgedRevision) return;
    acknowledgedRevision = revision;
    const saved = result.profile || entry.values, acknowledged = {};
    const draft = characterDraft();
    for (const name of Object.keys(entry.values)) {
      if (!Object.hasOwn(saved, name)) continue;
      acknowledged[name] = saved[name];
      if (draft.revisions[name] === entry.revisions[name]) {
        draft[name] = saved[name];
        draft.dirty[name] = false;
      }
    }
    if (typeof saved.skin === "boolean") acknowledged.skin = saved.skin;
    if (entry.file && saved.skin === true) {
      if (draft.file === entry.file && fileRevision === entry.fileRevision) draft.file = null;
    }
    if (Object.hasOwn(acknowledged, "nickname") && acknowledged.nickname !== state.nickname) {
      // A service diagnostic for the previous name is not a diagnostic for the new one.
      acknowledged.skinSharing = null;
      const sharing = document.getElementById("skinSharingStatus");
      if (sharing) sharing.hidden = true;
    }
    // A pre-save state request must never restore an older identity or skin.
    appliedAppSequence = ++appRequestSequence;
    state = {...state, ...acknowledged};
    const top = document.getElementById("topUser");
    if (top && state.mode === "local") top.textContent = state.nickname || "Player";
    // Preserve focus/caret and newer drafts: acknowledging a save does not render.
    const filename = document.getElementById("profileSkinFilename");
    if (filename && !draft.file) { filename.hidden = true; filename.textContent = ""; }
  }
  // A disconnected POST may have committed before the response was lost.
  // Auto-retries for that revision only read its receipt, never resend a PNG.
  let unconfirmedRevision = 0, missingRevision = 0;
  async function recoverSave(entry, revision) {
    const query = new URLSearchParams({profileSession: session, profileRevision: String(revision)});
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 1500);
    try {
      const receipt = await api("/api/profile-receipt?" + query, {signal: controller.signal});
      if (revision === unconfirmedRevision) missingRevision = receipt?.ok === false ? revision : 0;
      if (receipt?.ok !== true || receipt.profileSession !== session || receipt.profileRevision !== revision
          || !receipt.profile || Object.keys(entry.values).some(name => receipt.profile[name] !== entry.values[name])
          || (entry.file && receipt.profile.skin !== true))
        throw Error(bhAppText("Не удалось сохранить параметры персонажа."));
      applySaved(entry, receipt, revision);
    } catch {
      throw Error(bhAppText("Не удалось сохранить параметры персонажа."));
    } finally { clearTimeout(timeout); }
  }
  function queue() {
    if (!saver) saver = window.AppearanceColors.createAutoSave({
      delay: 350,
      async save(entry, {revision}) {
        if (unconfirmedRevision === revision) return recoverSave(entry, revision);
        const query = new URLSearchParams({skinDestination: "profile", profileSession: session,
          profileRevision: String(revision), ...entry.values});
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        try {
          const result = await api("/api/profile?" + query, {method: "POST",
            headers: {"Content-Type": "application/octet-stream"}, body: entry.file,
            // Chromium can reject keepalive with a disk-backed File before a
            // single byte reaches the server, even for a very small skin.
            // File writes flush immediately and native Close awaits their receipt.
            keepalive: !entry.file, signal: controller.signal});
          if (result.ok !== true || !Number.isSafeInteger(result.profileRevision) || result.profileRevision < revision
              || !result.profile || typeof result.profile !== "object")
            throw Error(bhAppText("Не удалось сохранить параметры персонажа."));
          // If the interrupted POST eventually landed, only its exact receipt
          // can acknowledge a duplicate. Another skin may now be active.
          if (result.ignored && result.profileRevision === revision) {
            unconfirmedRevision = Math.max(unconfirmedRevision, revision);
            return recoverSave(entry, revision);
          }
          applySaved(entry, result, revision);
        } catch (error) {
          if (!error.connection && error.name !== "AbortError") throw error;
          unconfirmedRevision = Math.max(unconfirmedRevision, revision);
          return recoverSave(entry, revision);
        } finally { clearTimeout(timeout); }
      },
      onStatus(status) { saveStatus = status; showStatus(); },
    });
    return saver;
  }
  function enqueue(immediate = false) {
    const entry = snapshot();
    if (!blocked() && (Object.keys(entry.values).length || entry.file)) queue().queue(entry);
    showStatus();
    if (immediate && !blocked()) return saver?.flush();
  }
  async function pickFile(file, modelRevision = characterDraft().revisions.model) {
    const revision = ++selectionRevision;
    failedSelection = null;
    selectionError = "";
    showStatus();
    const checked = (async () => {
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 8000);
      try {
        if (file.size > 1024 * 1024) throw Error(bhAppText("Файл скина превышает 1 МБ."));
        // Validate the actual PNG before replacing a previously valid draft.
        const preview = await api("/api/skin-preview?model=" + encodeURIComponent(characterDraft().model), {
          method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file, signal: controller.signal,
        }, {withHeaders: true});
        if (revision !== selectionRevision) return;
        capture();
        const draft = characterDraft();
        // Guess only on import. A newer explicit selection, even during a
        // delayed validation or retry, wins over the original PNG layout.
        const inferred = preview.headers?.get?.("X-BlockHarbor-Skin-Model");
        if (draft.revisions.model === modelRevision && (inferred === "classic" || inferred === "slim")) {
          draft.model = inferred;
          const control = document.getElementById("skinModel");
          if (control) control.value = inferred;
        }
        // The PNG and its arm width form one edit. Even an unchanged width
        // must survive an older save receipt or a wardrobe selection.
        draft.dirty.model = true;
        draft.revisions.model++;
        draft.file = file;
        fileRevision++;
        enqueue(true);
        if (view === "profile") render();
      } catch (error) {
        if (revision === selectionRevision) {
          failedSelection = error.connection || error.name === "AbortError" ? {file, modelRevision} : null;
          selectionError = error.name === "AbortError" ? bhAppText("Не удалось сохранить параметры персонажа.") : error.message;
          showStatus();
        }
      } finally { clearTimeout(timeout); }
    })();
    checkingFile = checked;
    try { await checked; } finally { if (checkingFile === checked) checkingFile = null; }
  }
  async function flushEdits() {
    let timeout;
    try {
      await Promise.race([(async () => {
        // Another picker selection can supersede a PNG that is still validating.
        while (checkingFile) await checkingFile;
        capture();
        enqueue();
        if (saver) await saver.flush();
        const pending = snapshot();
        showStatus();
        if (failedSelection || Object.keys(validation).length || Object.keys(pending.values).length || pending.file || saveStatus.state !== "saved")
          throw Error(Object.values(validation)[0] || (failedSelection ? selectionError : "") || saveStatus.error?.message || bhAppText("Не удалось сохранить параметры персонажа."));
      })(), new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error(bhAppText("Не удалось сохранить параметры персонажа."))), 10000);
      })]);
    } finally { clearTimeout(timeout); }
  }
  async function flushProfile() {
    let timeout;
    try {
      return await Promise.race([(async () => {
        while (exclusivePending) await exclusiveTail;
        return flushEdits();
      })(), new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error(bhAppText("Не удалось сохранить параметры персонажа."))), 10000);
      })]);
    } finally { clearTimeout(timeout); }
  }
  async function withSavedProfile(action) {
    const previous = exclusiveTail;
    let release;
    exclusiveTail = new Promise(resolve => { release = resolve; });
    exclusivePending++;
    try {
      await previous;
      await flushEdits();
      paused++;
      try { return await action(); }
      finally { paused--; enqueue(true); }
    } finally { exclusivePending--; release(); }
  }
  function flushPending() { capture(); return enqueue(true); }
  document.addEventListener("input", event => {
    if (["nick", "realName"].includes(event.target.id) && !event.isComposing) enqueue();
  });
  document.addEventListener("change", event => {
    if (Object.hasOwn(fields, event.target.id)) { capture(); enqueue(true); }
  });
  document.addEventListener("compositionend", event => {
    if (["nick", "realName"].includes(event.target.id)) { capture(); enqueue(); }
  });
  window.addEventListener?.("pagehide", () => { capture(); enqueue(); if (!blocked()) saver?.checkpoint(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flushPending();
  });
  window.ProfileUI = {pickFile, flushProfile, flushPending, withSavedProfile,
    retry() {
      if (failedSelection) return pickFile(failedSelection.file, failedSelection.modelRevision);
      // An explicit retry may replay a missing write with the same session
      // and revision. Automatic retries still only check the receipt.
      if (saveStatus.state === "error" && saveStatus.revision === missingRevision
          && unconfirmedRevision === missingRevision) {
        unconfirmedRevision = missingRevision = 0;
      }
      capture(); enqueue(); return saver?.retry();
    },
    mount() { snapshot(); showStatus(); },
  };
})();
