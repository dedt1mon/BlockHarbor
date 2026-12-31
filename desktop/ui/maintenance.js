"use strict";

// The core owns downloads, signatures, staging and activation on restart.
const Maintenance = (() => {
  const node = id => document.getElementById("maint" + id);
  const automatic = node("Automatic");
  let activeTab = false, running = false, lock = "", state;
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
  }
  async function send(action, fields = {}) {
    if ((lock && action!=="status") || running || !activeTab) return;
    running = true;
    draw();
    try {
      state = await invoke("maintenance", {op: {action, ...fields}});
      ReleaseNews.sync(state);
    } catch (e) {
      report(String(e?.message || e));
    } finally {
      running = false;
      draw();
    }
  }
  function embed(slot) {
    if (activeTab === !!slot) return;
    activeTab = !!slot;
    TransferHistory.embed(activeTab);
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
    draw();
  }
  return {sync, embed, receive};
})();
