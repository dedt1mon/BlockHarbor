/* Desktop controls and loopback recovery. Never replay a mutation after a lost reply. */
(() => {
  "use strict";
  const bar = document.querySelector("#windowBar");
  let marker = "", native = false;
  function connection(lost) {
    const panel = document.querySelector("#connectionState");
    if (panel) panel.hidden = !lost || Boolean(window.BlockHarborClosing);
  }
  function pause(milliseconds, signal) {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) return reject(signal.reason);
      const abort = () => {
        clearTimeout(timer);
        signal.removeEventListener("abort", abort);
        reject(signal.reason);
      };
      const timer = setTimeout(() => {
        signal?.removeEventListener("abort", abort);
        resolve();
      }, milliseconds);
      signal?.addEventListener("abort", abort, {once: true});
    });
  }
  async function request(path, options = {}, consume = null) {
    const read = ["GET", "HEAD"].includes((options.method || "GET").toUpperCase());
    const parent = options.signal;
    for (let attempt = 0; attempt < (read ? 3 : 1); attempt++) {
      if (parent?.aborted) throw parent.reason;
      const controller = new AbortController();
      const abort = () => controller.abort(parent.reason);
      if (parent?.aborted) abort();
      else parent?.addEventListener("abort", abort, {once: true});
      const timeout = read && /^\/api\/(?:job|state)(?:\?|$)/.test(path)
        ? setTimeout(() => controller.abort(), 15000) : null;
      try {
        const response = await fetch(path, {...options, signal: controller.signal});
        // Parsing belongs to the same request lifetime: headers can arrive
        // before a stalled or truncated body, and caller cancellation must keep
        // aborting that body until its consumer has finished.
        const result = consume ? await consume(response) : response;
        connection(false);
        return result;
      } catch (error) {
        if (parent?.aborted) throw error;
        connection(true);
        if (!read || attempt === 2 || window.BlockHarborClosing) {
          const failure = Error(read ? "Нет ответа от приложения. Повторяем подключение…"
            : "Ответ от приложения не получен. Проверь результат операции после восстановления связи.");
          failure.connection = true;
          throw failure;
        }
      } finally {
        if (timeout !== null) clearTimeout(timeout);
        parent?.removeEventListener("abort", abort);
      }
      await pause(200 * (attempt + 1), parent);
    }
  }
  function relocate() {
    if (!bar || !native) return;
    const dialogs = [...document.querySelectorAll("dialog[open]")];
    const parent = dialogs.at(-1) || document.body;
    if (bar.parentElement !== parent) {
      if (bar.matches(":popover-open")) bar.hidePopover();
      parent.append(bar);
    }
    if (typeof bar.showPopover === "function" && !bar.matches(":popover-open")) bar.showPopover();
  }
  async function control(command) {
    if (command !== "downloads" && !native) return;
    const token = location.hash.slice(1) || sessionStorage.getItem("blockharbor-key");
    if (command === "close") window.BlockHarborClosing = true;
    try {
      const {response, result} = await request("/api/action", {method: "POST",
        headers: {Authorization: "Bearer " + token, "Content-Type": "application/json"},
        body: JSON.stringify({action: "windowControl", command, marker})},
        async response => ({response, result: await response.json()}));
      if (!response.ok) throw Error(result.error || "Не удалось изменить окно.");
      const maximize = bar?.querySelector('[data-native-window="maximize"]');
      if (maximize && typeof result.maximized === "boolean") {
        maximize.title = result.maximized ? "Восстановить окно" : "Развернуть";
        maximize.setAttribute("aria-label", maximize.title);
      }
    } catch (error) {
      window.BlockHarborClosing = false;
      if (typeof notice === "function") notice(error.message, true);
    }
  }
  if (bar) {
    bar.addEventListener("click", event => {
      const button = event.target.closest("[data-native-window]");
      if (button) control(button.dataset.nativeWindow);
    });
    bar.addEventListener("mousedown", event => {
      if (event.button === 0 && !event.target.closest("button")) {
        event.preventDefault();
        control("move");
      }
    });
    bar.addEventListener("dblclick", event => {
      if (!event.target.closest("button")) control("maximize");
    });
    document.addEventListener("close", relocate, true);
    new MutationObserver(relocate).observe(document.body, {subtree: true, attributes: true, attributeFilter: ["open"]});
  }
  window.addEventListener("wheel", event => {
    if (event.ctrlKey || event.metaKey) event.preventDefault();
  }, {passive: false, capture: true});
  window.addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && ["+", "=", "-", "_", "0", "p", "s", "r"].includes(event.key.toLowerCase())
        || event.key === "F5") event.preventDefault();
  }, true);
  window.DesktopUI = {request, connection, control, relocate,
    attach(result) {
      if (!bar || !result.attached || !result.customChrome) return;
      marker = result.marker;
      native = true;
      document.body.classList.add("native-window");
      bar.hidden = false;
      relocate();
    },
  };
})();
