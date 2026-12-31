"use strict";

// Only a profile ID and a slot number cross IPC. The native manager resolves
// all directories, checks process ownership and requests graceful close.
function createSessions() {
  const memoryLabel = mb => (mb / 1024) + " ГиБ";
  const byId = name => document.getElementById(name);
  const dialog = document.createElement("dialog");
  dialog.id = "sessionDialog";
  dialog.setAttribute("aria-labelledby", "sessionHeading");
  dialog.innerHTML = '<div class="dialog-top"><div><h2 id="sessionHeading">Окна игры</h2>' +
    '<p id="sessionTarget" dir="auto" data-user-text></p></div><button class="tool" id="sessionDismiss" aria-label="Закрыть" autofocus>' +
    ic("close") + '</button></div><p id="sessionSummary" role="status"></p><ul id="sessionList"></ul>' +
    '<p id="sessionHint"></p>' +
    '<div class="dialog-actions"><button class="btn" id="sessionCancel" hidden>Отменить подготовку</button>' +
    '<button class="btn" id="sessionRetry" hidden>' + ic("refresh") +
    'Повторить</button></div>';
  document.body.append(dialog);
  const list = byId("sessionList");
  const retry = byId("sessionRetry");
  const cancel = byId("sessionCancel");
  const canRun = id => job?.playing && job.kind === "launch" && !!gameFor(id) && active()?.id === id;
  const target = () => dialog.dataset.profile;
  let generation = 0, pending = null, quick = null, stopping = false, pollTimer, data, confirmation, lastView;
  const firstFree = value => value.slots.find(s => !s.preparing && !s.playing && !s.error);
  const waiting = () => !!(quick || pending || data?.preparing || job?.preparingWindow);
  function freeSlot(state) {
    const free = firstFree(state);
    if (!free) throw new Error("Нет свободного окна. Выбери папку вручную или закрой игру.");
    return free.slot;
  }
  function text(id, value) {
    if (id==="sessionError") return DownloadDock.warn(value,"session");
    const node = byId(id);
    node.hidden = !value;
    if (node.dataset.lastText !== String(value)) {
      node.dataset.lastText = value;
      node.textContent = value || "";
    }
  }
  function sync(profile) {
    const id = profile?.id;
    const playing = !!id && canRun(id);
    const blocked = busy() && !playing;
    if (dialog.open && target() !== id) dialog.close();
    for (const [name, visible] of [
      ["sessionTask", playing],
    ]) {
      const button = byId(name);
      if (!button) continue;
      button.hidden = !visible;
      button.disabled = blocked || !!(pending || quick);
      if (name === "sessionTask") {
        const cancelQuick = playing && quick?.owner === job && quick?.slot != null && job.preparingWindow;
        const label = cancelQuick ? (quick.stopping ? "Отмена…" : "Отменить подготовку") : "Окна игры";
        if (button.dataset.label !== label) {
          button.dataset.label = label;
          button.textContent = label;
          if (cancelQuick) button.removeAttribute("aria-haspopup");
          else button.setAttribute("aria-haspopup", "dialog");
        }
        if (cancelQuick) button.disabled = quick.stopping;
      }
    }
    if (dialog.open) render();
  }
  function item(tag, label) {
    const node = document.createElement(tag);
    if (label) node.textContent = label;
    return node;
  }
  function action(label, op, slot, disabled) {
    const button = item("button", label);
    button.type = "button";
    button.className = "btn";
    button.dataset.operation = op;
    button.dataset.slot = String(slot);
    button.disabled = disabled;
    return button;
  }
  function render() {
    if (!data || !dialog.open) return;
    const runnable = !!canRun(target());
    const next = firstFree(data);
    const count = data.slots.filter(s => s.playing).length;
    const blocked = waiting() || !runnable;
    const preparing = data.preparing || pending === "launch";
    cancel.hidden = !runnable || !job.preparingWindow || !data.preparing;
    cancel.disabled = stopping;
    text("sessionSummary", preparing ? (stopping ? "Отмена…" : "Подготовка окна…") : count ? "Открыто окон · " + count : "Игра не запущена");
    text("sessionHint", runnable
      ? "У каждого дополнительного окна свои миры и настройки. Для каждого понадобится ещё " + memoryLabel(model.memoryMb) + " памяти."
      : "Для запуска первого окна нажми «Играть» на главной.");
    const key = JSON.stringify([data, confirmation, blocked, runnable]);
    if (lastView === key) return;
    lastView = key;
    const focused = list.contains(document.activeElement) && document.activeElement.dataset;
    const rows = [];
    for (const s of data.slots) {
      if (s.slot && !s.exists && !s.playing && !s.preparing && !s.error && (!runnable || s !== next)) continue;
      const row = item("li");
      row.dataset.slot = String(s.slot);
      const info = item("div");
      info.append(item("strong", s.slot ? "Окно " + (s.slot + 1) : "Основное окно"));
      const details = [];
      if (s.slot) details.push("slot-" + s.slot);
      if (s.preparing) details.push("Подготовка…");
      else if (s.playing) details.push("В игре", "PID " + s.pid);
      else if (s.exists || !s.slot) details.push("Закрыто");
      else details.push("Новая папка");
      info.append(item("small", details.join(" · ")));
      if (s.error) info.append(item("p", s.error));
      row.append(info);
      if (s.playing && confirmation?.slot === s.slot && confirmation.pid === s.pid) {
        info.append(item("p", "Сохрани мир перед закрытием этого окна."));
        row.append(action("Отмена", "keep", s.slot, !!pending), action("Закрыть игру", "close", s.slot, blocked));
      } else if (s.playing) {
        row.append(action("Закрыть", "confirm", s.slot, blocked));
      } else if (runnable && !s.preparing) {
        row.append(action("Запустить", "launch", s.slot, blocked));
      }
      rows.push(row);
    }
    list.replaceChildren(...rows);
    if (focused) {
      const same = [...list.querySelectorAll("button")].find(b =>
        b.dataset.slot === focused.slot && b.dataset.operation === focused.operation);
      same?.focus({preventScroll: true});
    }
  }
  function schedule() {
    clearTimeout(pollTimer);
    if (!window.LauncherActivity.hidden && dialog.open && (data?.preparing || data?.slots.some(s => s.playing) || canRun(target()))) {
      pollTimer = setTimeout(() => refresh(), 1500);
    }
  }
  window.addEventListener("bh-activity", ({detail:hidden})=>{
    clearTimeout(pollTimer);
    if (!hidden && dialog.open && !pending) refresh();
  });
  function accept(result) {
    data = result;
    active().extraGameFolders = result.slots.some(s => s.slot && s.exists);
    if (!result.preparing) stopping = false;
    if (confirmation && !result.slots.some(s => s.slot === confirmation.slot && s.pid === confirmation.pid && s.playing)) {
      confirmation = null;
    }
  }
  function operation(id, kind, slot) {
    return invoke("sessions", {id, op: slot == null ? {kind} : {kind, slot}});
  }
  // Classic Play starts the next window directly. Leave explicit selection,
  // folder access and closing windows in the user-opened manager.
  async function launchNext(id) {
    const request = quick = {id, owner:job, stopping:false};
    const current = () => quick === request && job === request.owner && canRun(id);
    renderControls();
    try {
      const state = await operation(id, "list");
      if (!current() || state.preparing) return;
      request.slot = freeSlot(state);
      const result = await operation(id, "launch", request.slot);
      if (current()) active().extraGameFolders = result.slots.some(s => s.slot && s.exists);
    } catch (error) {
      if (!current()) return;
      if (request.stopping && /отмен/i.test(String(error))) notify("Запуск отменён");
      else report(error);
    } finally {
      if (quick === request) {
        quick = null;
        renderControls();
      }
    }
  }
  async function cancelNext(request) {
    const current = () => quick === request && request.owner === job && canRun(request.id) && job.preparingWindow;
    if (request.stopping || request.slot == null || !current()) return;
    request.stopping = true;
    renderControls();
    try {
      // Re-read before cancelling so we never stop a subsequent task.
      const state = await operation(request.id, "list");
      if (current() && state.slots.some(s => s.slot === request.slot && s.preparing)) await invoke("cancel");
    } catch (error) {
      if (current()) {
        request.stopping = false;
        report(error);
        renderControls();
      }
    }
  }
  // Launch IPC waits for the Java process. A separate read while it is
  // starting lets us offer cancellation only for a verified pending slot.
  async function preparation() {
    if (!dialog.open || pending !== "launch" || !job?.preparingWindow || data?.preparing) return;
    const id = target(), ticket = generation;
    try {
      const state = await operation(id, "list");
      if (ticket === generation && pending === "launch" && dialog.open && canRun(id)) {
        accept(state);
        render();
      }
    } catch { /* The owning request reports any error. */ }
  }
  async function refresh(kind = "list", slot) {
    const id = target(), ticket = ++generation;
    const valid = () => dialog.open && ticket === generation && target() === id && active()?.id === id;
    if (!valid()) return;
    clearTimeout(pollTimer);
    const write = kind !== "list";
    const hadFolders = !!active().extraGameFolders;
    if (write) {
      retry.hidden = true;
      text("sessionError", "");
      pending = kind === "more" ? "launch" : kind;
      renderControls();
    }
    try {
      if (kind === "more" || kind === "close") {
        acceptIfCurrent(await operation(id, "list"));
        if (!valid()) return;
        if (kind === "more") {
          if (data.preparing || !canRun(id)) return;
          slot = freeSlot(data);
          kind = "launch";
        } else if (confirmation?.slot !== slot) return;
      }
      if (["launch", "close"].includes(kind) && !canRun(id)) return;
      if (write) render();
      const result = await operation(id, kind, slot);
      if (!valid()) return;
      acceptIfCurrent(result);
      if (write) confirmation = null;
      retry.hidden = true;
      text("sessionError", "");
    } catch (error) {
      if (!valid()) return;
      if (kind === "launch") {
        try { acceptIfCurrent(await operation(id, "list")); } catch { /* Retry reads the list. */ }
        if (!valid()) return;
      }
      text("sessionError", error?.message || error);
      text("sessionSummary", "");
      retry.hidden = false;
    } finally {
      if (valid()) {
        pending = null;
        render();
        if (write || hadFolders !== active().extraGameFolders) renderControls();
        if (retry.hidden) schedule();
      }
    }
    function acceptIfCurrent(result) {
      if (valid()) accept(result);
    }
  }
  function open(more) {
    if (dialog.open || !active() || busy() && !canRun(active().id)) return;
    dialog.dataset.profile = active().id;
    text("sessionTarget", active().name);
    text("sessionSummary", more ? "Подготовка окна…" : "Проверяем окна…");
    text("sessionHint", "");
    text("sessionError", "");
    retry.hidden = true;
    cancel.hidden = true;
    stopping = false;
    list.replaceChildren();
    lastView = data = confirmation = null;
    dialog.showModal();
    refresh(more ? "more" : "list");
  }
  dialog.onclose = () => {
    if (dialog.open) return;
    ++generation;
    clearTimeout(pollTimer);
    pending = null;
    data = confirmation = null;
    renderControls();
  };
  byId("sessionDismiss").onclick = () => dialog.close();
  list.onclick = event => {
    const button = event.target.closest("button");
    if (!button || button.disabled || pending || !dialog.open) return;
    const kind = button.dataset.operation;
    const slot = Number(button.dataset.slot);
    if (kind === "keep" || kind === "confirm") {
      const match = data.slots.find(s => s.slot === slot && s.playing);
      confirmation = kind === "confirm" && match ? {slot, pid: match.pid} : null;
      render();
      list.querySelector('[data-slot="' + slot + '"] button')?.focus();
      return;
    }
    refresh(kind, slot);
  };
  retry.onclick = () => refresh();
  cancel.onclick = async () => {
    const id = target();
    if (stopping || !canRun(id) || !job.preparingWindow || !data?.preparing) return;
    stopping = true;
    render();
    try { await invoke("cancel"); }
    catch (error) {
      if (dialog.open && target() === id) {
        stopping = false;
        text("sessionError", error?.message || error);
        render();
      }
    }
  };
  byId("sessionTask").onclick = () => quick ? cancelNext(quick) : open(false);
  return {sync, waiting, preparation, minimize: () => true, more: id => {
    if (!canRun(id) || waiting() || dialog.open) return;
    return launchNext(id);
  }};
}
// A fresh Home with no JVM needs neither the dialog nor any of its listeners.
let sessionPanel;
const Sessions = {
  sync(p) {
    if (job?.playing && job.kind==="launch") sessionPanel ??= createSessions();
    sessionPanel?.sync(p);
  },
  waiting:()=>sessionPanel?.waiting() ?? !!job?.preparingWindow,
  preparation:()=> (sessionPanel ??= createSessions()).preparation(),
  more:id=> (sessionPanel ??= createSessions()).more(id),
  minimize:()=>true
};
