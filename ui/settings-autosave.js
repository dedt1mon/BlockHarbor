/* Settings belong to this window. Only edited fields enter each ordered write. */
(() => {
  const fields = {mode: "mode", ram: "memory", clientId: "clientId",
    privacySteam: "steamAutoStart", privacySkin: "skinSharingEnabled", privacyPrivateMods: "allowPrivateMods"};
  const privacyFields = ["steamAutoStart", "skinSharingEnabled", "allowPrivateMods"];
  const canEditPrivacy = name => name === "allowPrivateMods" ? state.buildProfile === "development"
    : state.buildProfile === "stable" && state.privacyControls === true;
  const draft = {}, versions = {}, badInput = {};
  let editRevision = 0, acknowledgedRevision = 0, saver = null, validation = {};
  let saveStatus = {state: "saved"};
  const session = window.crypto?.randomUUID?.()
    || Date.now().toString(16).padStart(12, "0") + Math.random().toString(16).slice(2, 22).padEnd(20, "0");

  function values() {
    return {mode: state.mode || "local", clientId: state.clientId || "",
      memory: state.autoMemory ? "auto" : String(state.memory ?? "auto"),
      ...Object.fromEntries(privacyFields.filter(canEditPrivacy).map(name => [name, state[name] === true])), ...draft};
  }
  function clientId(value) {
    let text = String(value).trim().replace(/^urn:uuid:/i, "");
    if (text.startsWith("{") && text.endsWith("}")) text = text.slice(1, -1);
    if (!text) return "";
    if (!/^(?:[a-f\d]{32}|[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12})$/i.test(text)) return null;
    const raw = text.replaceAll("-", "").toLowerCase();
    return [raw.slice(0, 8), raw.slice(8, 12), raw.slice(12, 16), raw.slice(16, 20), raw.slice(20)].join("-");
  }
  function pendingSnapshot(requireClient = false) {
    const current = values(), patch = {}, revisions = {};
    validation = {};
    const include = (name, value) => { patch[name] = value; revisions[name] = versions[name] || 0; };
    if (Object.hasOwn(draft, "memory")) {
      const text = String(current.memory).trim(), number = Number(text);
      if (!badInput.memory && text === "auto") include("memory", "auto");
      else if (!badInput.memory && /^\d+$/.test(text) && Number.isSafeInteger(number) && number >= 1024 && number <= 32768)
        include("memory", String(number));
      else validation.ram = bhAppText("Можно выделить от 1024 до 32768 МБ памяти.");
    }
    if (Object.hasOwn(draft, "mode") || Object.hasOwn(draft, "clientId")) {
      const client = clientId(current.clientId);
      if (current.mode === "direct" && !client) {
        // Opening the developer fields isn't a failed sign-in. Do not shift
        // the form for an untouched empty ID, but require it before committing.
        if (requireClient || Object.hasOwn(draft, "clientId")) {
          validation.clientId = client === null ? bhAppText("Client ID должен быть в формате UUID.")
            : bhAppText("Введи Client ID для входа через собственное приложение Microsoft.");
        }
      } else {
        // A direct-mode transition and its ID are one atomic preferences edit.
        // An unfinished hidden ID must not block switching back to local/Prism.
        if (Object.hasOwn(draft, "mode")) include("mode", current.mode);
        if (client !== null && Object.hasOwn(draft, "clientId")) include("clientId", client);
        if (current.mode === "direct") { include("mode", "direct"); include("clientId", client); }
      }
    }
    for (const name of privacyFields)
      if (canEditPrivacy(name) && Object.hasOwn(draft, name)) include(name, current[name]);
    return {values: patch, versions: revisions};
  }
  function showStatus() {
    const error = Object.values(validation)[0]
      || (saveStatus.state === "error" ? bhAppText("Не удалось сохранить настройки.") : "");
    const status = document.getElementById("settingsSaveStatus");
    if (status) { status.hidden = !error; status.textContent = error; }
    const retry = document.getElementById("settingsSaveRetry");
    if (retry) retry.hidden = saveStatus.state !== "error";
    for (const id of ["ram", "clientId"]) {
      const control = document.getElementById(id);
      if (control) {
        control.setCustomValidity?.(validation[id] || "");
        control.setAttribute?.("aria-invalid", String(Boolean(validation[id])));
        if (validation[id]) control.setAttribute?.("aria-describedby", "settingsSaveStatus");
        else control.removeAttribute?.("aria-describedby");
      }
    }
  }
  function applySaved(entry, result, revision) {
    if (result.settingsRevision > revision || revision < acknowledgedRevision) return;
    acknowledgedRevision = revision;
    const saved = result.settings || entry.values;
    const acknowledged = {};
    for (const [name, value] of Object.entries(saved)) {
      if (!Object.hasOwn(entry.values, name)) continue;
      if (name === "memory") {
        acknowledged.autoMemory = value === "auto";
        acknowledged.memory = value === "auto" ? state.recommendedMemory : Number(value);
      } else acknowledged[name] = value;
      if (versions[name] === entry.versions[name]) { delete draft[name]; delete versions[name]; delete badInput[name]; }
    }
    if (Object.hasOwn(saved, "clientId") && saved.clientId !== state.clientId) {
      acknowledged.account = null;
      const auth = document.getElementById("authAction");
      if (auth) auth.innerHTML = btn("signin", bhAppText("Войти в Microsoft"), "user");
    }
    // Never apply a settings response as a full state/job snapshot.
    appliedAppSequence = ++appRequestSequence;
    state = {...state, ...acknowledged};
    if ("mode" in acknowledged || "clientId" in acknowledged) updateTopUser();
  }
  function queue() {
    if (!saver) saver = window.AppearanceColors.createAutoSave({
      delay: 350,
      async save(entry, {revision}) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        try {
          const result = await api("/api/action", {method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({action: "settings", ...entry.values,
              settingsSession: session, settingsRevision: revision}), keepalive: true, signal: controller.signal});
          applySaved(entry, result, revision);
        } finally { clearTimeout(timeout); }
      },
      onStatus(status) { saveStatus = status; showStatus(); },
    });
    return saver;
  }
  function enqueue(immediate = false) {
    const snapshot = pendingSnapshot();
    if (Object.keys(snapshot.values).length) queue().queue(snapshot);
    showStatus();
    if (immediate) return saver?.flush();
  }
  function edit(control, immediate) {
    const name = fields[control.id];
    const privacy = privacyFields.includes(name);
    if (!name || (privacy && !canEditPrivacy(name))) return;
    const value = privacy ? control.checked : name === "memory" ? (control.value || "auto") : control.value;
    const invalid = control.validity?.badInput === true;
    if (values()[name] !== value || Boolean(badInput[name]) !== invalid) {
      draft[name] = value; versions[name] = ++editRevision; badInput[name] = invalid;
    }
    return enqueue(immediate);
  }
  function capture() {
    if (view !== "settings" || settingsSection !== "general") return;
    for (const id of Object.keys(fields)) {
      // Browser form restoration or a stale tab must never grant permission.
      // The checkbox writes only on an explicit change.
      if (id === "privacyPrivateMods") continue;
      const control = document.getElementById(id);
      // A browser may expose an unfinished number such as '1e' as an empty
      // value, then clear badInput when language switching rebuilds the DOM.
      // Only a real input/change may turn that retained invalid edit into Auto.
      if (control && badInput[fields[id]] && control.value === "" && !control.validity?.badInput) continue;
      if (control) edit(control, false);
    }
  }
  async function flushSettings() {
    capture();
    let timeout;
    try {
      if (saver) await Promise.race([saver.flush(), new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error(bhAppText("Не удалось сохранить настройки."))), 5000);
      })]);
      pendingSnapshot(true);
      showStatus();
      if (Object.keys(validation).length || saveStatus.state !== "saved")
        throw Error(Object.values(validation)[0] || bhAppText("Не удалось сохранить настройки."));
    } finally { clearTimeout(timeout); }
  }
  document.addEventListener("input", event => {
    if (["ram", "clientId"].includes(event.target.id) && !event.isComposing) edit(event.target, false);
  });
  document.addEventListener("change", event => {
    if (Object.hasOwn(fields, event.target.id)) edit(event.target, true);
  });
  window.addEventListener?.("pagehide", () => { capture(); saver?.checkpoint(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") { capture(); saver?.flush(); }
  });
  window.SettingsUI = {values, flushSettings,
    flushPending() { capture(); saver?.flush(); },
    retry() { capture(); return saver?.retry(); },
    mount() { pendingSnapshot(); showStatus(); },
  };
})();
