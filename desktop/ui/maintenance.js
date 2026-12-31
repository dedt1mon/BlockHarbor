"use strict";

// The core persists the switch, verifies signed packages in its own inbox
// and applies a staged build on restart. The renderer never chooses a file.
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
    text("Notice", !running && !error && state?.notice);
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
  return {sync, embed};
})();
