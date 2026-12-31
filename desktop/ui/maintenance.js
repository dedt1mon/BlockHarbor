"use strict";

// The core owns downloads, signatures, staging and activation on restart.
const Maintenance = (() => {
  const node = id => document.getElementById("maint" + id);
  const automatic = node("Automatic");
  let activeTab = false, running = false, lock = "", error = "", state;
  function text(id, value) {
    const n = node(id);
    n.textContent = value || "";
    n.hidden = !value;
  }
  function draw() {
    if (activeTab) TransferHistory.show(state);
    automatic.disabled = running || !!lock || !state || !!state.pending;
    if (!running && state) automatic.checked = !!state.automatic;
    node("Retry").hidden = !!state || running || !!lock;
    node("Content").hidden = !state;

    text("Status", !state && running ? "Читаем настройки обновлений…" : "");
    // The transfer row already shows the pending version and restart timing.
    const notice = state?.pending && state.notice === "Автообновление подготовлено. Новая версия откроется при следующем запуске."
      ? "" : state?.notice === "Обновление применено." ? "Обновление установлено" : state?.notice;
    text("Notice", !running && !error && notice);
  }
  async function send(action, fields = {}) {
    if ((lock && action!=="status") || running || !activeTab) return;
    running = true;
    error = "";
    draw();
    try {
      state = await invoke("maintenance", {op: {action, ...fields}});
      ReleaseNews.sync(state);
    } catch (e) {
      error = String(e?.message || e);
      report(error);
    } finally {
      running = false;
      draw();
    }
  }
  function embed(slot) {
    if (activeTab === !!slot) return;
    activeTab = !!slot;
    if (!activeTab) return;
    if (!running) send("status");
    else draw();
  }
  function sync() {
    // Changing the preference is safe during play. Applying a launcher
    // update is still restricted to an idle native session.
    const reason = interfaceLocked() ? "Дождись завершения текущей операции." : "";
    if (reason === lock) return;
    lock = reason;
    if (lock && activeTab) DownloadDock.warn(lock, "maintenance");
    if (activeTab) {
      if (!lock && !state && !running) send("status");
      else draw();
    }
  }
  automatic.onchange = () => {
    if (!state || state.pending || lock || running) return draw();
    send("settings", {channel:state.channel, automatic:automatic.checked});
  };
  node("Retry").onclick = () => send("status");
  function receive(next) {
    // A user preference change or an explicit tab read takes precedence.
    if (!activeTab || running || !next || JSON.stringify(state) === JSON.stringify(next)) return;
    state = next;
    error = "";
    draw();
  }
  return {sync, embed, receive};
})();
