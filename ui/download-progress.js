// Translate only these source literals; interpolated/user values stay unchanged.
function bhDownloadProgressText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhDownloadProgressHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}
/* Active file transfers, content installation and local file inspection belong in this panel.
   Completed results and ordinary actions continue to use notification history. */
(() => {
  "use strict";
  const activeStates = new Set(["queued", "downloading", "verifying"]);
  const contentCategories = new Set(["content", "modpack", "community"]);
  const installActions = new Set(["installModrinth", "packInstall", "communityInstall", "careApplyUpdates", "shareApply"]);
  const preparationActions = new Set(["play", "create", "prepareSteam", "enableSteam"]);
  const terminalItems = new Set(["installed", "already_installed", "incompatible", "error", "cancelled", "needs_review"]);
  const remembered = new Map(), preparing = new Map();
  let current = null, model = null, cancelling = "", importTask = null;
  let collapsed = false, selection = "", pages = [], pageIndex = 0;
  const requestedCancellations = new Set();
  const panel = document.querySelector("#downloadProgress");
  if (!panel) return;
  const find = selector => panel.querySelector(selector);
  const finite = value => Number.isFinite(Number(value)) ? Math.max(0, Number(value)) : 0;
  const bytes = value => {
    const count = finite(value);
    if (count >= 1024 ** 3) return (globalThis.BlockHarborI18n?.number(count / 1024 ** 3, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (count / 1024 ** 3).toFixed(1)) + (bhDownloadProgressText(" ГБ"));
    if (count >= 1024 ** 2) return (globalThis.BlockHarborI18n?.number(count / 1024 ** 2, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (count / 1024 ** 2).toFixed(1)) + (bhDownloadProgressText(" МБ"));
    if (count >= 1024) return (globalThis.BlockHarborI18n?.number(count / 1024, {minimumFractionDigits: 1, maximumFractionDigits: 1}) ?? (count / 1024).toFixed(1)) + (bhDownloadProgressText(" КБ"));
    return Math.floor(count) + (bhDownloadProgressText(" Б"));
  };

  function actionFor(job) { return job?.action || remembered.get(job?.id) || ""; }
  const friendDownload = job => job.kind === "friend-mods" ||
    (job.kind === "friend-preflight" && Boolean(job.friendDownload));
  function isContentJob(job) {
    if (!job?.busy) return false;
    if (friendDownload(job) || ["catalog-install", "local-dependencies", "build-import", "run-snapshot-prepare"].includes(job.kind) || installActions.has(actionFor(job))) return true;
    // The game downloader reports its real stage and byte/file counts in this
    // message. Do not turn the complete play/login/game session into progress.
    return preparationActions.has(actionFor(job)) && /^(Скачиваем |Загружаем |Повторяем загрузку |Повтор загрузки |Резервный источник |Устанавливаем Java |Восстанавливаем недостающий файл |Проверяем локальные файлы игры|Подготовка файлов (?:Minecraft и Java|NeoForge)|Подготовка зависимостей NeoForge|Подготовка mappings Minecraft|Готовим гардероб в игре:|Библиотеки(?:[ ·…]|$)|Ресурсы игры(?:[ ·…]|$)|Установка Java(?:[ ·…]|$)|Настраиваем (?:загрузчик|Fabric|Quilt|NeoForge))/.test(job.message || "");
  }
  function tasksFor(job) {
    const content = (job?.contentTransfers?.tasks || []).filter(task => contentCategories.has(task.category));
    const updates = (job?.updater?.transfers?.tasks || []).filter(task => task.category === "launcher-update");
    const seen = new Set();
    return [...content, ...updates].filter(task => {
      if (!task.id || !activeStates.has(task.state) || seen.has(task.id)) return false;
      seen.add(task.id);
      return true;
    });
  }
  function describeImport(job) {
    if (!importTask) return null;
    const pending = importTask;
    const total = Number(pending.progress?.total), done = Number(pending.progress?.done);
    const counted = Number.isFinite(done) && done >= 0 && Number.isFinite(total) && total > 0;
    const paused = ["waiting", "failed", "cancelled"].includes(pending.phase);
    const result = {
      title: (bhDownloadProgressText("Импорт сборки")), message: pending.message || (bhDownloadProgressText("Проверяем архив сборки…")),
      metric: "", summary: counted ? (bhDownloadProgressHtml)`Файлов: ${Math.min(done, total)} из ${total}` : "",
      value: counted ? Math.min(done, total) : null, maximum: counted ? total : 1,
      details: "import", detailsLabel: pending.detailsLabel || (bhDownloadProgressText("Подробнее")), paused,
      percentage: paused ? (bhDownloadProgressText("Ожидание")) : "",
      cancel: typeof pending.cancel === "function" ? {type: "import", id: pending.id,
        label: pending.cancelLabel || (bhDownloadProgressText("Отменить")), requested: Boolean(pending.cancelling)} : null,
    };
    // Only this import's accepted job may lend its transfer counters. An
    // unrelated download must not become the target of the import's Cancel.
    const task = pending.phase === "installing" && job?.busy && job.kind === "build-import"
      ? tasksFor(job).find(row => row.category !== "launcher-update" && row.state === "downloading")
        || tasksFor(job).find(row => row.category !== "launcher-update") : null;
    if (task) {
      const size = finite(task.total), received = finite(task.bytes);
      result.message = (task.state === "queued" ? (bhDownloadProgressText("В очереди: ")) : task.state === "verifying" ? (bhDownloadProgressText("Проверяем: ")) : (bhDownloadProgressText("Скачиваем: "))) + (task.title || (bhDownloadProgressText("Файл")));
      result.metric = size ? bytes(received) + " / " + bytes(size) : received ? bytes(received) : "";
      result.value = size ? Math.min(received, size) : null;
      result.maximum = size || 1;
      if (size) result.metric = Math.min(100, Math.floor(received * 100 / size)) + "% · " + result.metric;
      if (task.state === "downloading" && finite(task.rate)) result.metric += (result.metric ? " · " : "") + bytes(task.rate) + (bhDownloadProgressText("/с"));
    }
    return result;
  }
  function describe(job) {
    if (job?.busy && friendDownload(job)) {
      const total = finite(job.friendDownload?.total);
      const done = Math.min(finite(job.friendDownload?.done), total);
      return {
        title: bhDownloadProgressText("Доустанавливаем моды"),
        message: job.message || bhDownloadProgressText("Подготовка…"),
        metric: total ? bytes(done) + " / " + bytes(total) : "",
        summary: "", value: total ? done : null, maximum: total || 1,
        details: "", cancel: null,
      };
    }
    if (job?.busy && job.kind === "run-guest-preparation") return {
      title: bhDownloadProgressText("Подготовка гостевой сборки"),
      message: job.message || bhDownloadProgressText("Подготовка…"),
      metric: "", summary: "", value: null, maximum: 1, details: "",
      cancel: (job.cancellable || job.cancelRequested) && typeof job.operationId === "string" && /^[a-f0-9]{32}$/.test(job.operationId)
        ? {type: "run-guest-preparation", id: job.id, operationId: job.operationId,
          label: bhDownloadProgressText("Отменить подготовку"), requested: Boolean(job.cancelRequested)} : null,
    };
    if (job?.busy && job.kind === "run-snapshot-candidate-recheck") return {
      title: bhDownloadProgressText("Проверка выбранной сборки"),
      message: job.message || bhDownloadProgressText("Проверяем выбранную сборку…"),
      metric: "", summary: "", value: null, maximum: 1, details: "",
      cancel: job.cancellable || job.cancelRequested ? {type: "run-snapshot-candidate-recheck", id: job.id,
        label: bhDownloadProgressText("Отменить"), requested: Boolean(job.cancelRequested)} : null,
    };
    if (job?.busy && job.kind === "run-snapshot-candidates") {
      const progress = job.candidateProgress;
      const counted = progress && Number.isInteger(progress.checked) && Number.isInteger(progress.total) &&
        progress.total > 0 && progress.total <= 512 && progress.checked >= 0 && progress.checked <= progress.total;
      return {
        title: bhDownloadProgressText("Поиск местных сборок"),
        message: job.message || bhDownloadProgressText("Проверяем местные сборки…"),
        metric: "", summary: counted ? bhDownloadProgressText("Проверено сборок:") + " " + progress.checked + " / " + progress.total : "",
        value: counted ? progress.checked : null, maximum: counted ? progress.total : 1, details: "",
        cancel: job.cancellable || job.cancelRequested ? {type: "run-snapshot-candidates", id: job.id,
          label: bhDownloadProgressText("Отменить"), requested: Boolean(job.cancelRequested)} : null,
      };
    }
    // A snapshot copy owns its cancellation even if an unrelated download is
    // active. It remains visible while the worker rolls back after Cancel.
    if (job?.busy && job.kind === "run-snapshot-copy") return {
      title: bhDownloadProgressText("Создание отдельной сборки"),
      message: job.message || bhDownloadProgressText("Подготовка…"),
      metric: "", summary: "", value: null, maximum: 1, details: "",
      cancel: job.cancellable || job.cancelRequested ? {type: "run-snapshot-copy", id: job.id,
        label: bhDownloadProgressText("Отменить"), requested: Boolean(job.cancelRequested)} : null,
    };
    const snapshotPreparation = job?.busy && job.kind === "run-snapshot-prepare";
    const importing = snapshotPreparation ? null : describeImport(job);
    if (importing) return importing;
    // Game preparation reports its own counters in status. An unrelated
    // transfer must not lend progress or a different cancellation target.
    const tasks = snapshotPreparation ? [] : tasksFor(job), contentJob = isContentJob(job);
    const task = tasks.find(row => row.category !== "launcher-update" && row.state === "downloading")
      || tasks.find(row => row.category !== "launcher-update")
      || tasks.find(row => row.state === "downloading") || tasks[0];
    const pending = preparing.values().next().value;
    const update = job?.updater?.pending;
    const installingUpdate = update && ["preparing", "launching"].includes(update.stage);
    if (!task && !contentJob && !pending && !installingUpdate) return null;
    const catalog = contentJob && job.kind === "catalog-install";
    const result = {
      title: snapshotPreparation ? bhDownloadProgressText("Подготовка Minecraft") : (catalog || job?.kind === "local-dependencies") ? (bhDownloadProgressText("Установка дополнений")) : contentJob ? (bhDownloadProgressText("Подготовка сборки")) : pending?.title || (bhDownloadProgressText("Загрузка файлов")),
      message: contentJob ? job.message || (bhDownloadProgressText("Установка файлов…")) : pending?.message || "",
      metric: "", summary: "", value: null, maximum: 1,
      details: "",
      cancel: null,
    };
    if (task) {
      if (!contentJob && !pending) result.title = task.category === "launcher-update" ? (bhDownloadProgressText("Обновление BlockHarbor")) : (bhDownloadProgressText("Загрузка файлов"));
      result.message = (task.state === "queued" ? (bhDownloadProgressText("В очереди: ")) : task.state === "verifying" ? (bhDownloadProgressText("Проверяем: ")) : (bhDownloadProgressText("Скачиваем: "))) + (task.title || (bhDownloadProgressText("Файл")));
      const total = finite(task.total), received = finite(task.bytes);
      result.metric = total ? bytes(received) + " / " + bytes(total) : received ? bytes(received) : "";
      if (total) {
        result.maximum = total;
        result.value = Math.min(received, total);
        result.metric = Math.min(100, Math.floor(received * 100 / total)) + "% · " + result.metric;
      }
      if (task.state === "downloading" && finite(task.rate)) result.metric += (result.metric ? " · " : "") + bytes(task.rate) + (bhDownloadProgressText("/с"));
      if (tasks.length > 1) result.summary = (bhDownloadProgressText("Активных загрузок: ")) + tasks.length;
      result.cancel = {type: "transfer", id: task.id, label: (bhDownloadProgressText("Отменить загрузку")), requested: false};
    } else if (installingUpdate && !contentJob && !pending) {
      result.title = (bhDownloadProgressText("Обновление BlockHarbor"));
      result.message = update.stage === "preparing" ? (bhDownloadProgressText("Готовим установку обновления…")) : (bhDownloadProgressText("Устанавливаем обновление…"));
    }
    if (catalog) {
      const items = Array.isArray(job.items) ? job.items : [];
      const completed = items.filter(item => terminalItems.has(item.status)).length;
      if (items.length) {
        result.summary = (bhDownloadProgressText("Обработано дополнений: ")) + completed + (bhDownloadProgressText(" из ")) + items.length;
        if (!task) { result.value = completed; result.maximum = items.length; }
      }
      if (job.cancellable || job.cancelRequested) result.cancel = {
        type: "catalog", id: job.id, label: (bhDownloadProgressText("Отменить установку")), requested: Boolean(job.cancelRequested),
      };
    }
    if (snapshotPreparation && (job.cancellable || job.cancelRequested)) result.cancel = {
      type: "run-snapshot-prepare", id: job.id, label: bhDownloadProgressText("Отменить"), requested: Boolean(job.cancelRequested),
    };
    if (result.value === null && contentJob) {
      // Preparation emits counters as their own " · value / total" segment.
      // A fraction inside a filename, version or prose is not progress.
      const stage = / · (\d+(?:[.,]\d+)?)\s*(Б|КБ|МБ|ГБ)?\s*\/\s*(\d+(?:[.,]\d+)?)\s*(Б|КБ|МБ|ГБ)?(?=\s*(?:·|$))/.exec(job.message || "");
      if (stage) {
        const units = {Б: 1, КБ: 1024, МБ: 1024 ** 2, ГБ: 1024 ** 3};
        const received = Number(stage[1].replace(",", ".")) * (units[stage[2] || stage[4]] || 1);
        const total = Number(stage[3].replace(",", ".")) * (units[stage[4] || stage[2]] || 1);
        if (Number.isFinite(received) && Number.isFinite(total) && total > 0) {
          result.maximum = total;
          result.value = Math.min(received, total);
        }
      }
    }
    return result;
  }
  function cancelKey(target) { return target ? target.type + ":" + target.id : ""; }
  function hidePopover() {
    if (typeof panel.hidePopover === "function" && panel.matches(":popover-open")) panel.hidePopover();
  }
  function relocate() {
    // Belong to the modal when it is open, so the panel is not made inert by
    // showModal(). The manual popover keeps it above the modal's scrolling area.
    const dialogs = [...document.querySelectorAll("dialog[open]")];
    const parent = dialogs[dialogs.length - 1] || document.body;
    if (panel.parentElement !== parent) {
      hidePopover();
      parent.append(panel);
    }
    if (panel.hidden) { hidePopover(); return; }
    if (typeof panel.showPopover === "function" && panel.hasAttribute("popover") && !panel.matches(":popover-open")) {
      try { panel.showPopover(); } catch { panel.removeAttribute("popover"); }
    }
  }
  function describeBuild(row) {
    const failed = !row.busy && !row.ok;
    const value = Number.isFinite(row.progress) ? Math.min(100, Math.max(0, row.progress)) : null;
    const message = row.message || bhDownloadProgressText("Подготовка…");
    return {
      title: bhDownloadProgressText("Подготовка сборки") + " · " + row.name,
      message: failed ? message : row.component || message.replace(/ · [0-9]{1,3} ?%$/, ""),
      metric: "", summary: "", value: failed ? null : value, maximum: 100,
      paused: failed, failedBuild: failed ? row.id : "",
    };
  }

  function selectPage() {
    // Keep the foreground operation's counters and cancellation separate from
    // the queue. A selected build follows its ID if an earlier row finishes.
    const foreground = describe(current);
    const builds = (current?.builds || []).filter(row => row.busy || !row.ok);
    if (foreground && pages[0] !== "foreground") selection = "";
    pages = builds.map(row => row.id);
    if (foreground) pages.unshift("foreground");
    pageIndex = pages.indexOf(selection);
    if (pageIndex < 0) {
      selection = "";
      const failure = builds.findIndex(row => !row.busy);
      pageIndex = foreground || failure < 0 ? 0 : failure;
    }
    if (!pages.length) return null;
    if (foreground && !pageIndex) return foreground;
    return describeBuild(builds[foreground ? pageIndex - 1 : pageIndex]);
  }

  function paint() {
    model = selectPage();
    panel.hidden = !model;
    if (!model) {
      collapsed = false;
      panel.removeAttribute("data-drawer-motion");
      relocate();
      return;
    }
    const toggle = find("[data-download-toggle]");
    toggle.title = collapsed ? bhDownloadProgressText("Показать загрузки") : bhDownloadProgressText("Скрыть загрузки");
    toggle.setAttribute("aria-label", toggle.title);
    toggle.setAttribute("aria-expanded", String(!collapsed));
    panel.setAttribute("data-collapsed", String(collapsed));
    // Keep the panel measurable during the slide, but remove hidden controls
    // from keyboard navigation and accessibility immediately on collapse.
    find("#downloadProgressBody").inert = collapsed;
    find("[data-download-pages]").hidden = pages.length < 2;
    find("[data-download-count]").textContent = (pageIndex + 1) + "/" + pages.length;
    const title = find("[data-download-title]"), message = find("[data-download-message]");
    title.textContent = title.title = model.title;
    if (message.textContent !== model.message) message.textContent = model.message;
    message.title = model.message;
    const percentage = find("[data-download-percent]");
    percentage.textContent = model.percentage || (model.value === null ? bhDownloadProgressText("Подготовка…")
      : Math.max(0, Math.min(100, Math.floor(model.value * 100 / model.maximum))) + "%");
    percentage.hidden = model.value === null && !model.percentage;
    const metric = find("[data-download-metric]"), summary = find("[data-download-summary]");
    metric.textContent = model.metric;
    metric.hidden = !model.metric;
    summary.textContent = model.summary;
    summary.hidden = !model.summary;
    const progress = find("progress");
    progress.hidden = Boolean(model.paused);
    progress.max = model.maximum;
    if (model.value === null) progress.removeAttribute("value");
    else progress.value = model.value;
    progress.setAttribute("aria-label", model.message || model.title);
    progress.title = [model.metric, model.summary].filter(Boolean).join(" · ");
    const details = find("[data-download-details]"), cancel = find("[data-download-cancel]");
    details.hidden = !model.details;
    details.textContent = details.title = model.detailsLabel || bhDownloadProgressText("Подробнее");
    cancel.hidden = !model.cancel;
    const key = cancelKey(model.cancel);
    cancel.disabled = Boolean(key && (cancelling === key || requestedCancellations.has(key) || model.cancel.requested));
    cancel.textContent = cancel.title = cancel.disabled ? bhDownloadProgressText("Отменяем…") : model.cancel?.label || bhDownloadProgressText("Отменить");
    const retry = find("[data-download-retry]"), dismiss = find("[data-download-dismiss]");
    retry.hidden = dismiss.hidden = !model.failedBuild;
    if (model.failedBuild) {
      retry.setAttribute("data-build-retry", model.failedBuild);
      dismiss.setAttribute("data-build-dismiss", model.failedBuild);
    } else {
      retry.removeAttribute("data-build-retry");
      dismiss.removeAttribute("data-build-dismiss");
    }
    find(".download-progress-actions").hidden = details.hidden && cancel.hidden && retry.hidden;
    relocate();
  }
  function observe(job) {
    current = job;
    const targets = new Set(tasksFor(job).map(task => "transfer:" + task.id));
    if (job?.busy && job.kind === "catalog-install") targets.add("catalog:" + job.id);
    if (job?.busy && job.kind === "run-snapshot-copy") targets.add("run-snapshot-copy:" + job.id);
    if (job?.busy && job.kind === "run-snapshot-candidates") targets.add("run-snapshot-candidates:" + job.id);
    if (job?.busy && job.kind === "run-snapshot-candidate-recheck") targets.add("run-snapshot-candidate-recheck:" + job.id);
    if (job?.busy && job.kind === "run-snapshot-prepare") targets.add("run-snapshot-prepare:" + job.id);
    if (job?.busy && job.kind === "run-guest-preparation") targets.add("run-guest-preparation:" + job.id);
    for (const key of requestedCancellations) if (!targets.has(key)) requestedCancellations.delete(key);
    if (job?.id && !job.busy) remembered.delete(job.id);
    paint();
  }
  panel.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (!target || target.disabled || !model) return;
    if (target.hasAttribute("data-download-toggle")) {
      panel.setAttribute("data-drawer-motion", "");
      collapsed = !collapsed;
      paint();
      return;
    }
    if (target.hasAttribute("data-download-prev") || target.hasAttribute("data-download-next")) {
      const direction = target.hasAttribute("data-download-next") ? 1 : -1;
      selection = pages[(pageIndex + direction + pages.length) % pages.length];
      paint();
      return;
    }
    if (target.hasAttribute("data-download-details")) {
      if (model.details === "import") importTask?.details?.();
      return;
    }
    if (!target.hasAttribute("data-download-cancel") || !model.cancel) return;
    const operation = {...model.cancel}, key = cancelKey(operation);
    if (cancelling || requestedCancellations.has(key)) return;
    if (operation.type === "run-snapshot-candidate-recheck") globalThis.cancelRunSnapshotCandidateRecheckIntent?.(operation.id);
    if (operation.type === "run-snapshot-copy") globalThis.cancelRunSnapshotSearchCopyIntent?.(operation.id);
    cancelling = key;
    paint();
    try {
      if (operation.type === "import") {
        if (importTask?.id === operation.id) await importTask.cancel?.();
        return;
      }
      if (operation.type === "run-guest-preparation") {
        await act("cancelRunGuestPreparation", {operationId: operation.operationId});
        requestedCancellations.add(key);
        await tick();
        return;
      }
      const jobAction = operation.type === "catalog" ? "cancelCatalogInstall"
        : operation.type === "run-snapshot-copy" ? "cancelRunSnapshotCopy"
          : operation.type === "run-snapshot-candidates" ? "cancelRunSnapshotCandidates"
            : operation.type === "run-snapshot-candidate-recheck" ? "cancelRunSnapshotCandidateRecheck"
              : operation.type === "run-snapshot-prepare" ? "cancelRunSnapshotPreparation" : "";
      await act(jobAction || "transferCancel", jobAction ? {job: operation.id} : {id: operation.id});
      requestedCancellations.add(key);
      await tick();
    } catch (error) { notice(error.message, true); }
    finally { cancelling = ""; paint(); }
  });
  document.addEventListener("close", relocate, true);
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(relocate).observe(document.body, {subtree: true, attributes: true, attributeFilter: ["open"]});
  }
  window.DownloadProgressUI = {
    observe, relocate,
    remember(id, action) {
      if (!id) return;
      remembered.set(id, action);
      if (remembered.size > 8) remembered.delete(remembered.keys().next().value);
    },
    begin(id, title, message) { preparing.set(id, {title, message}); paint(); schedulePoll(); },
    end(id) { preparing.delete(id); paint(); schedulePoll(); },
    setImport(id, descriptor) {
      if (!id || !descriptor) return;
      const changed = importTask?.id !== id;
      importTask = {...descriptor, id};
      paint();
      if (changed) schedulePoll();
    },
    clearImport(id) {
      if (importTask?.id !== id) return;
      importTask = null;
      paint();
      schedulePoll();
    },
    isActive: () => Boolean(model && (!model.failedBuild || current?.builds?.some(row => row.busy) || pages[0] === "foreground")),
  };
})();
