// Translate only these source literals; interpolated/user values stay unchanged.
function bhUpdatesText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhUpdatesHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}
/* Release and transfer UI. Loaded after app.js, using the shared API and theme. */
(() => {
  "use strict";
  let data = null;
  let timer = 0;
  let fetching = false;
  let lastTransferMarkup = "";
  let lastReleaseMarkup = "";
  let transferHistoryExpanded = false;
  let savingAutomatic = false;
  let progressData = null;
  let completedCheck = null;
  const activeTransfers = new Set(["queued", "downloading", "verifying"]);
  const recentTransferLimit = 4;
  const labels = {
    get queued() { return (bhUpdatesText("В очереди")); }, get downloading() { return (bhUpdatesText("Загрузка")); }, get verifying() { return (bhUpdatesText("Проверка")); },
    get completed() { return (bhUpdatesText("Готово")); }, get cancelled() { return (bhUpdatesText("Отменено")); }, get failed() { return (bhUpdatesText("Ошибка")); }, get interrupted() { return (bhUpdatesText("Прервано")); },
  };
  const button = (action, text, icon, extra = "", disabled = false) =>
    `<button class="btn ${extra}" type="button" data-updates-action="${esc(action)}" ${disabled ? "disabled" : ""}>${ic(icon)}${esc(text)}</button>`;
  const formatDate = (seconds) => seconds ? new Date(seconds * 1000).toLocaleString(globalThis.BlockHarborI18n?.locale || "ru-RU", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" }) : (bhUpdatesText("Ещё не проверяли"));

  function updateNotice(snapshot) {
    const pending = snapshot.pending;
    const version = pending?.version || snapshot.release?.version || "";
    const label = "BlockHarbor" + (version ? " " + version : "");
    if (pending && ["preparing", "launching"].includes(pending.stage)) {
      return {
        id: `install:${version}:${pending.stage}`, busy: true,
        message: pending.stage === "preparing"
          ? (bhUpdatesHtml)`Готовим обновление ${label}: проверяем установщик и сохраняем предыдущую версию…`
          : pending.automatic
            ? (bhUpdatesHtml)`Устанавливаем ${label}. Лаунчер ненадолго закроется и откроется после обновления.`
            : (bhUpdatesHtml)`Открываем установщик ${label}. Лаунчер закроется для установки.`,
      };
    }
    const tasks = snapshot.transfers?.tasks || [];
    const matchesVersion = (task) => !version || task.title?.endsWith(version);
    const transfer = tasks.find((task) => activeTransfers.has(task.state) && matchesVersion(task))
      || tasks.find((task) => activeTransfers.has(task.state));
    if (transfer) {
      const total = Math.max(0, Number(transfer.total) || 0);
      const bytes = Math.max(0, Number(transfer.bytes) || 0);
      const amount = total ? ` — ${Math.min(100, Math.floor(bytes / total * 100))}% · ${fmt(bytes)} / ${fmt(total)}` : bytes ? ` — ${fmt(bytes)}` : "";
      const title = transfer.title || label;
      return {
        id: `download:${transfer.id}:${transfer.attempt || 0}:${transfer.state}`, busy: true,
        message: transfer.state === "verifying" ? (bhUpdatesHtml)`Проверяем загруженный файл ${title}…`
          : transfer.state === "queued" ? (bhUpdatesHtml)`${title}: загрузка ожидает своей очереди…`
            : (bhUpdatesHtml)`Скачиваем ${title}${amount}`,
      };
    }
    if (snapshot.autoChecking) return {id: "checking", busy: true, message: (bhUpdatesText("Проверяем обновления BlockHarbor…"))};
    if (snapshot.error) return {
      id: `error:${snapshot.checkStatus?.retryAt || snapshot.checkedAt || 0}:${snapshot.error}`,
      message: snapshot.error, bad: true,
    };
    if (pending) return {
      id: `queued:${version}:${Boolean(pending.automatic)}`,
      message: pending.automatic
        ? (bhUpdatesHtml)`${label} готов к установке. Обновление начнётся после завершения игр, операций и закрытия остальных окон лаунчера.`
        : (bhUpdatesHtml)`Установка ${label} запланирована. После завершения игр и операций откроется установщик.`,
    };
    if (snapshot.ready && snapshot.available) return {
      id: `ready:${version}`, message: (bhUpdatesHtml)`${label} скачан и проверен. Обновление готово к установке.`,
    };
    const recent = tasks.find(matchesVersion);
    if (recent && ["failed", "interrupted", "cancelled"].includes(recent.state)) return {
      id: `download:${recent.id}:${recent.attempt || 0}:${recent.state}`,
      message: recent.message || (recent.state === "cancelled" ? (bhUpdatesText("Загрузка обновления отменена.")) : (bhUpdatesText("Не удалось скачать обновление BlockHarbor. Повтори загрузку в настройках."))),
      bad: recent.state !== "cancelled",
    };
    if (snapshot.available) return {
      id: `available:${snapshot.channel}:${version}`,
      message: snapshot.release?.compatible === false
        ? (bhUpdatesHtml)`${label} использует другой формат данных. Автоматическая установка недоступна.`
        : (bhUpdatesHtml)`Доступен ${label}. Подробности — в «Настройки → Загрузки и обновления».`,
    };
    return completedCheck;
  }

  function observe(snapshot) {
    if (!snapshot) return;
    if (snapshot.autoChecking) completedCheck = null;
    else if (progressData?.autoChecking && snapshot.checkedAt > (progressData.checkedAt || 0)
      && !snapshot.error && !snapshot.available) {
      completedCheck = {id: `checked:${snapshot.checkedAt}`, message: (bhUpdatesText("У тебя актуальная версия BlockHarbor."))};
    }
    progressData = snapshot;
    const result = snapshot.startupResult;
    backgroundNotice("update-result", result ? {...result, bad: !result.ok, persist: true} : null);
    backgroundNotice("updater", updateNotice(snapshot));
  }

  function isActive() {
    return Boolean(progressData?.autoChecking
      || ["preparing", "launching"].includes(progressData?.pending?.stage)
      || progressData?.transfers?.tasks.some((task) => activeTransfers.has(task.state)));
  }

  function render({embedded = false} = {}) {
    const heading = embedded
      ? (bhUpdatesText('<div class="settings-updates-head"><div><h2>Загрузки и обновления</h2></div></div>'))
      : head((bhUpdatesText("Загрузки и обновления")), "", (bhUpdatesText("Версии лаунчера, очередь файлов и результаты проверки.")));
    return heading +
      (bhUpdatesHtml)`<div id="updatesScreen"><section class="panel updater-automatic">
        <label class="updater-auto-control" for="automaticUpdates"><span><strong>Автоматически обновлять BlockHarbor</strong></span><input type="checkbox" id="automaticUpdates" role="switch" ${data?.autoEnabled ? "checked" : ""} ${data ? "" : "disabled"}></label>
        <p id="automaticUpdateStatus" class="updater-auto-status" role="status" hidden></p>
        <div id="updateRelease" class="updater-details" aria-live="polite">${releaseMarkup()}</div>
      </section><section class="panel transfer-panel"><div class="transfer-heading"><div><h2>Загрузки</h2></div><div class="actions transfer-history-actions">${historyToggleMarkup()}${button("transferClear", (bhUpdatesText("Очистить историю")), "trash")}</div></div><div id="transferList">${data ? transfersMarkup() : (bhUpdatesText('<p class="muted">Загружаем очередь…</p>'))}</div></section></div>`;
  }

  function releaseMarkup() {
    const check = button("updateCheck", data?.autoChecking ? (bhUpdatesText("Проверяем обновления")) : (bhUpdatesText("Проверить обновления")), "refresh", "", Boolean(data?.autoChecking));
    if (!data) return (bhUpdatesHtml)`<p class="muted">Получаем состояние обновлений…</p><div class="updater-actions"><div class="actions">${check}</div></div>`;
    if (data.managedUpdate) {
      const managed = data.managedUpdate;
      return `<h3>${esc(managed.title)}</h3><p class="muted">${esc(managed.message)}</p>` +
        (managed.command ? `<p><code>${esc(managed.command)}</code></p>` : "");
    }
    const release = data.release;
    const tasks = (data.transfers?.tasks || []).filter(task => task.category === "launcher-update");
    const download = tasks.find(task => activeTransfers.has(task.state));
    const recent = tasks.find(task => !release?.version || task.title?.endsWith(release.version));
    const busy = Boolean(download);
    let actions = check;
    let heading = "";
    let body = (bhUpdatesHtml)`<p class="muted">Последняя проверка: ${esc(formatDate(data.checkedAt))}.</p>`;
    if (data.checkStatus?.message) body += `<p class="muted">${esc(data.checkStatus.message)}</p>`;
    if (data.checkStatus?.retryAt > Date.now() / 1000) body += (bhUpdatesHtml)`<p class="muted">Повторная сетевая проверка доступна с: ${esc(formatDate(data.checkStatus.retryAt))}.</p>`;
    if (data.available && release) {
      heading = (bhUpdatesHtml)`<h3 class="update-release-heading">Доступен BlockHarbor ${esc(release.version)}</h3>`;
      body += `<div class="tags"><span class="pill">${release.prerelease ? (bhUpdatesText("Тестовая версия")) : (bhUpdatesText("Стабильная версия"))}</span><span class="pill">${fmt(release.size)}</span><span class="pill">${release.compatible ? (bhUpdatesText("Формат данных совместим")) : (bhUpdatesText("Нужна миграция данных"))}</span></div>`;
      if (!release.compatible) body += (bhUpdatesText('<p class="update-problem">Эта версия использует другой формат данных. Автоматическая установка недоступна.</p>'));
      else if (data.ready) {
        body += (bhUpdatesText('<p class="update-ready">Установщик скачан и проверен. Предыдущий исполняемый файл и копия настроек сохраняются перед установкой.</p>'));
        if (!data.pending) actions += button("installDialog", (bhUpdatesText("Установить обновление")), "download", "main", !data.windows);
      } else {
        actions += button("updateDownload", busy ? (bhUpdatesText("Загрузка выполняется")) : (bhUpdatesText("Скачать обновление")), "download", "main", busy);
      }
      body += (bhUpdatesHtml)`<details class="update-notes"><summary>Что изменилось</summary><div>${esc(release.notes)}</div><a href="${esc(release.url)}" target="_blank" rel="noopener noreferrer">Релиз на GitHub ${ic("link")}</a></details>`;
    } else if (release) {
      body += (bhUpdatesText('<p class="update-ready">Более новая версия не найдена.</p>'));
    }
    if (download) {
      const total = Math.max(0, Number(download.total) || 0);
      const bytes = Math.max(0, Number(download.bytes) || 0);
      const amount = total ? `${fmt(bytes)} / ${fmt(total)}` : bytes ? fmt(bytes) : "";
      body += (bhUpdatesHtml)`<div class="update-download-progress" aria-live="off"><div><strong>${esc(labels[download.state])}</strong><span>${esc(amount)}</span></div><progress ${total ? `max="${total}" value="${Math.min(bytes, total)}"` : ""} aria-label="Загрузка обновления BlockHarbor"></progress>${download.message ? `<p class="muted">${esc(download.message)}</p>` : ""}</div>`;
    } else if (!data.ready && recent && ["failed", "interrupted", "cancelled"].includes(recent.state)) {
      body += `<p class="${recent.state === "cancelled" ? "muted" : "update-problem"}">${esc(recent.message || (recent.state === "cancelled" ? (bhUpdatesText("Загрузка обновления отменена.")) : (bhUpdatesText("Не удалось скачать обновление. Повтори загрузку."))))}</p>`;
    }
    if (data.pending) {
      const stage = data.pending.stage;
      const automatic = data.pending.automatic;
      body += `<div class="update-pending" role="status">${ic("refresh")}<div><strong>${stage === "queued" ? automatic ? (bhUpdatesText("Автоматическое обновление готово")) : (bhUpdatesText("Установка запланирована")) : stage === "preparing" ? (bhUpdatesText("Сохраняем предыдущую версию")) : automatic ? (bhUpdatesText("Устанавливаем обновление")) : (bhUpdatesText("Открываем установщик"))}</strong><p>${stage === "queued" ? automatic ? (bhUpdatesText("Закрой другие окна BlockHarbor. После завершения игр, загрузок и операций приложение обновится и откроется снова.")) : (bhUpdatesText("Закрой другие окна BlockHarbor. После выхода из всех игр и завершения операций откроется установщик.")) : automatic ? (bhUpdatesText("BlockHarbor ненадолго закроется и автоматически откроется после успешной установки.")) : (bhUpdatesText("BlockHarbor закроется после подготовки помощника установки."))}</p></div></div>`;
      if (stage !== "launching") actions += button("updateCancelInstall", automatic ? (bhUpdatesText("Отложить до следующего запуска")) : (bhUpdatesText("Отменить установку")), "close");
    }
    if (!data.windows) body += (bhUpdatesText('<p class="muted">Автоматическая установка .exe выполняется в Windows. Сейчас открыт запуск для разработки.</p>'));
    if (data.error) body += `<p class="update-problem" role="alert">${esc(data.error)}</p>`;
    return `${heading}${body}<div class="updater-actions"><div class="actions">${actions}</div></div>`;
  }

  function historyToggleMarkup() {
    const count = Math.max(0, (data?.transfers?.tasks?.length || 0) - recentTransferLimit);
    return `<button class="btn transfer-history-toggle" type="button" data-transfer-history aria-expanded="${transferHistoryExpanded}" aria-controls="transferHistory" ${count ? "" : "disabled"}>${ic("down")}<span>${transferHistoryExpanded ? (bhUpdatesText("Скрыть историю")) : (bhUpdatesText("Показать историю"))}${count ? ` (${count})` : ""}</span></button>`;
  }

  function transfersMarkup() {
    const tasks = data?.transfers?.tasks || [];
    const job = state?.job;
    const liveJob = job?.busy ? (bhUpdatesHtml)`<div class="transfer-stage"><span class="transfer-spinner">${ic("refresh")}</span><div><strong>Текущая операция</strong><p>${esc(job.message)}</p></div></div>` : "";
    if (!tasks.length) return liveJob + (bhUpdatesText('<div class="empty">Здесь появятся скачиваемые файлы и результаты их проверки.</div><div id="transferHistory" hidden></div>'));
    const row = (task) => {
      const running = ["queued", "downloading", "verifying"].includes(task.state);
      const total = Number(task.total);
      const bytes = Number(task.bytes) || 0;
      const progress = running ? (bhUpdatesHtml)`<progress ${total > 0 ? `max="${total}" value="${Math.min(bytes, total)}"` : ""} aria-label="Загрузка ${esc(task.title)}"></progress>` : "";
      const amount = total > 0 ? `${fmt(bytes)} / ${fmt(total)}` : bytes ? fmt(bytes) : "";
      const speed = task.state === "downloading" && task.rate > 0 ? (bhUpdatesHtml)`${fmt(task.rate)}/с` : "";
      const actions = running ? (bhUpdatesHtml)`<button class="icon-button" data-transfer-cancel="${esc(task.id)}" aria-label="Отменить загрузку ${esc(task.title)}">${ic("close")}</button>` : task.retryable && task.state !== "completed" ? (bhUpdatesHtml)`<button class="btn" data-transfer-retry="${esc(task.id)}">${ic("refresh")}Повторить</button>` : "";
      return `<article class="transfer-row transfer-${esc(task.state)}"><div class="transfer-icon">${ic(task.state === "completed" ? "check" : task.state === "failed" ? "close" : "download")}</div><div class="transfer-info"><div class="transfer-title"><strong>${esc(task.title)}</strong><span class="pill">${esc(labels[task.state] || task.state)}</span></div>${progress}<div class="transfer-metrics"><span>${esc(amount)}${speed ? " · " + esc(speed) : ""}${task.resumed ? (bhUpdatesText(" · продолжена")) : ""}</span><span>${esc(task.host || "")}</span></div><p class="transfer-message">${esc(task.message || "")}${!running && !task.retryable && ["failed", "cancelled", "interrupted"].includes(task.state) ? (bhUpdatesText(" Повтори установку из исходного окна.")) : ""}</p></div><div class="transfer-actions">${actions}</div></article>`;
    };
    const recent = tasks.slice(0, recentTransferLimit).map(row).join("");
    const older = tasks.slice(recentTransferLimit);
    if (!older.length) return liveJob + recent + '<div id="transferHistory" hidden></div>';
    return liveJob + recent +
      `<div id="transferHistory" ${transferHistoryExpanded ? "" : "hidden"}>${transferHistoryExpanded ? older.map(row).join("") : ""}</div>`;
  }

  function paint() {
    const screen = document.querySelector("#updatesScreen");
    if (!screen || !data) return;
    const automatic = document.querySelector("#automaticUpdates");
    if (automatic && !savingAutomatic) {
      automatic.checked = Boolean(data.autoEnabled);
      automatic.disabled = Boolean(data.managedUpdate);
      const label = automatic.closest("label");
      if (label) label.hidden = Boolean(data.managedUpdate);
    }
    const automaticStatus = document.querySelector("#automaticUpdateStatus");
    if (automaticStatus) {
      automaticStatus.textContent = data.managedUpdate || !data.autoEnabled ? ""
      : data.autoFailure && data.autoFailure.version === data.release?.version
        ? (bhUpdatesHtml)`Автоустановка версии ${data.autoFailure.version} приостановлена после ошибки. Повторить можно кнопкой «Установить обновление».`
        : data.autoSnoozed && data.autoSnoozed === data.release?.version
          ? (bhUpdatesHtml)`Обновление до ${data.autoSnoozed} отложено до следующего запуска.`
          : data.autoChecking ? (bhUpdatesText("Проверяем обновление BlockHarbor…")) : "";
      automaticStatus.hidden = !automaticStatus.textContent;
    }
    const release = releaseMarkup();
    if (release !== lastReleaseMarkup) {
      const host = document.querySelector("#updateRelease");
      const notes = host.querySelector(".update-notes");
      const open = notes?.open, notesScroll = notes?.querySelector("div")?.scrollTop || 0;
      const focused = host.contains(document.activeElement) ? document.activeElement : null;
      const action = focused?.closest("[data-updates-action]")?.dataset.updatesAction;
      const focusSelector = action ? `[data-updates-action="${CSS.escape(action)}"]:not(:disabled)`
        : focused?.matches(".update-notes > summary") ? ".update-notes > summary"
          : focused?.matches(".update-notes > a") ? ".update-notes > a" : null;
      host.innerHTML = release;
      const currentNotes = host.querySelector(".update-notes");
      if (open && currentNotes) {
        currentNotes.open = true;
        currentNotes.querySelector("div").scrollTop = notesScroll;
      }
      if (focusSelector) {
        const replacement = host.querySelector(focusSelector)
          || host.querySelector('[data-updates-action="updateCheck"]:not(:disabled)');
        replacement?.focus({preventScroll: true});
      }
      lastReleaseMarkup = release;
    }
    const historyToggle = document.querySelector("[data-transfer-history]");
    if (historyToggle) {
      const olderCount = Math.max(0, (data.transfers?.tasks?.length || 0) - recentTransferLimit);
      if (!olderCount) transferHistoryExpanded = false;
      historyToggle.disabled = !olderCount;
      historyToggle.setAttribute("aria-expanded", String(transferHistoryExpanded));
      historyToggle.querySelector("span").textContent = (transferHistoryExpanded ? (bhUpdatesText("Скрыть историю")) : (bhUpdatesText("Показать историю"))) + (olderCount ? ` (${olderCount})` : "");
    }
    const transfers = transfersMarkup();
    if (transfers !== lastTransferMarkup) {
      const focus = document.activeElement?.closest("[data-transfer-cancel], [data-transfer-retry], [data-transfer-history]");
      const focusedId = focus?.dataset.transferCancel || focus?.dataset.transferRetry;
      const focusKind = focus?.dataset.transferCancel ? "cancel" : "retry";
      const historyFocused = focus?.hasAttribute("data-transfer-history");
      document.querySelector("#transferList").innerHTML = transfers;
      const restoreFocus = focusedId
        ? document.querySelector(`[data-transfer-${focusKind}="${CSS.escape(focusedId)}"]`) || document.querySelector("[data-transfer-history]")
        : historyFocused ? document.querySelector("[data-transfer-history]") : null;
      restoreFocus?.focus({ preventScroll: true });
      lastTransferMarkup = transfers;
    }
  }

  async function load(silent = false) {
    if (fetching || !document.querySelector("#updatesScreen")) return;
    fetching = true;
    try {
      data = await api("/api/feature?action=updateState");
      paint();
    } catch (error) {
      if (!silent) notice(error.message, true);
    } finally {
      fetching = false;
      clearTimeout(timer);
      if (document.querySelector("#updatesScreen")) timer = setTimeout(() => load(true), 1500);
    }
  }

  function mount() {
    if (!document.querySelector("#updatesScreen")) {
      clearTimeout(timer);
      return;
    }
    lastReleaseMarkup = lastTransferMarkup = "";
    paint();
    load();
  }

  function installDialog(rollback = false) {
    const version = rollback ? data?.rollback?.version : data?.release?.version;
    if (!version) return;
    const running = Boolean(state.gameRunning || state.job?.busy || state.launcherCount > 1);
    modal(rollback ? (bhUpdatesText("Вернуться к предыдущей версии")) : (bhUpdatesText("Установить обновление")), (bhUpdatesHtml)`<p>BlockHarbor ${esc(version)} ${rollback ? (bhUpdatesText("заменит текущую версию приложения")) : (bhUpdatesText("будет установлен после закрытия лаунчера"))}. Сборки и миры останутся в текущем состоянии.</p><p>${rollback ? (bhUpdatesText("Совместимость формата данных проверена. Откат приложения не откатывает изменения внутри миров.")) : (bhUpdatesText("Перед установкой сохранятся предыдущий исполняемый файл и копия настроек. Откроется обычный мастер установки Windows."))}</p>${state.launcherCount > 1 ? (bhUpdatesText('<p>Для установки закрой остальные окна BlockHarbor. Запущенные игры можно завершить обычным способом.</p>')) : ""}<div class="actions">${button(rollback ? "rollbackAfterGame" : "installAfterGame", running ? (bhUpdatesText("Установить после завершения сеансов")) : (bhUpdatesText("Закрыть лаунчер и установить")), "download", "main")}${button("closeDialog", (bhUpdatesText("Отмена")), "close")}</div>`);
  }

  async function dispatch(action) {
    if (![
      "updateCheck", "updateDownload", "updateCancelInstall", "transferClear",
      "installDialog", "rollbackDialog", "installAfterGame", "rollbackAfterGame", "closeDialog",
    ].includes(action)) return false;
    try {
      if (action === "closeDialog") closeDialog();
      else if (action === "installDialog" || action === "rollbackDialog") installDialog(action === "rollbackDialog");
      else if (action === "updateCheck") await runJob("updateCheck");
      else if (action === "installAfterGame" || action === "rollbackAfterGame") {
        closeDialog();
        await act(action === "rollbackAfterGame" ? "updateRollback" : "updateInstall", { when: "idle", acknowledge: true });
        notice((bhUpdatesText("Установка запланирована. Закрой остальные окна BlockHarbor и заверши игры.")));
      } else {
        const postponed = action === "updateCancelInstall" && data?.pending?.automatic;
        await act(action);
        if (action === "transferClear") transferHistoryExpanded = false;
        if (action === "updateDownload") notice((bhUpdatesText("Обновление добавлено в очередь загрузок.")));
        if (action === "updateCancelInstall") notice(postponed ? (bhUpdatesText("Автоматическое обновление отложено до следующего запуска.")) : (bhUpdatesText("Отложенная установка отменена.")));
      }
      await load(true);
      await tick();
    } catch (error) {
      notice(error.message, true);
    }
    return true;
  }

  document.addEventListener("click", async (event) => {
    const history = event.target.closest("[data-transfer-history]");
    if (history) {
      event.preventDefault();
      transferHistoryExpanded = !transferHistoryExpanded;
      paint();
      return;
    }
    const action = event.target.closest("[data-updates-action]");
    const cancel = event.target.closest("[data-transfer-cancel]");
    const retry = event.target.closest("[data-transfer-retry]");
    if (!action && !cancel && !retry) return;
    event.preventDefault();
    if (action) return void dispatch(action.dataset.updatesAction);
    const target = cancel || retry;
    target.disabled = true;
    try {
      await act(cancel ? "transferCancel" : "transferRetry", { id: cancel ? cancel.dataset.transferCancel : retry.dataset.transferRetry });
      await load(true);
      await tick();
    } catch (error) {
      notice(error.message, true);
    } finally {
      target.disabled = false;
    }
  });
  document.addEventListener("change", async (event) => {
    if (event.target.id !== "automaticUpdates") return;
    const control = event.target;
    savingAutomatic = true;
    control.disabled = true;
    try {
      await act("updateAutomatic", {enabled: control.checked});
      if (data) data.autoEnabled = control.checked;
      await load();
      await tick();
    } catch (error) {
      notice(error.message, true);
      if (data) control.checked = Boolean(data.autoEnabled);
    } finally {
      savingAutomatic = false;
      control.disabled = false;
    }
  });
  window.UpdatesUI = { render, mount, dispatch, observe, isActive,
    handoffPending: () => progressData?.pending?.stage === "launching" };
})();
