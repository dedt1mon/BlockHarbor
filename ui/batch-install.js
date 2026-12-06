"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhBatchInstallText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhBatchInstallHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}


// Catalog installs run in the background. This bounded view is opened on demand
// for details/results, or once when new compatibility consent is required.
// The server owns all state; closing the view never cancels installation.
(() => {
  const labels = Object.freeze({
    get queued() { return (bhBatchInstallText("Ожидает установки")); },
    get checking() { return (bhBatchInstallText("Проверка совместимости")); },
    get dependencies() { return (bhBatchInstallText("Проверка зависимостей")); },
    get downloading() { return (bhBatchInstallText("Скачивание")); },
    get installing() { return (bhBatchInstallText("Установка")); },
    get installed() { return (bhBatchInstallText("Установлено")); },
    get already_installed() { return (bhBatchInstallText("Уже установлено")); },
    get incompatible() { return (bhBatchInstallText("Несовместимо")); },
    get error() { return (bhBatchInstallText("Ошибка установки")); },
    get cancelled() { return (bhBatchInstallText("Отменено")); },
    get needs_review() { return (bhBatchInstallText("Нужно подтверждение")); },
  });
  const terminal = new Set(["installed", "already_installed", "incompatible", "error", "cancelled", "needs_review"]);
  const retryable = new Set(["incompatible", "error", "cancelled"]);
  let snapshot = null;
  let titles = new Map();
  let submitting = false;
  let awaitingJob = "";
  let shownReviewKey = "";
  const name = item => titles.get(item.project) || item.title || item.project;
  const selection = item => ({project: item.project, kind: item.kind || "mods", version: item.version || null, source: item.source || "all"});

  function summary(job) {
    const items = job.items || [];
    const count = status => items.filter(item => item.status === status).length;
    return {
      selected: items.length,
      installed: count("installed"),
      alreadyInstalled: count("already_installed"),
      remaining: items.filter(item => !terminal.has(item.status)).length,
      failed: count("error") + count("incompatible"),
      cancelled: count("cancelled"),
      needsReview: count("needs_review"),
    };
  }

  function start(id, request) {
    const requested = request.items || [request];
    awaitingJob = id;
    snapshot = {
      id, kind: "catalog-install", profileId: request.id, busy: true,
      items: requested.map(item => ({...selection(item), title: name(item), status: "queued", error: ""})),
      reviews: [],
    };
    update();
  }

  function reviewKey() {
    if (!snapshot || snapshot.busy !== false) return "";
    const reviews = snapshot.reviews.filter(review => review?.request && review.token);
    return reviews.length ? JSON.stringify([snapshot.id, reviews.map(review => review.token)]) : "";
  }

  function observe(job) {
    if (job?.kind !== "catalog-install" || !Array.isArray(job.items)) return;
    if (awaitingJob && job.id !== awaitingJob) return;
    awaitingJob = "";
    snapshot = {...job, items: job.items.slice(0, 32), reviews: Array.isArray(job.reviews) ? job.reviews : []};
    update();
    const key = reviewKey();
    if (!key || key === shownReviewKey) return;
    const dialog = document.querySelector("#dialog");
    if ([...document.querySelectorAll("dialog[open]")].some(openDialog => openDialog !== dialog)) return;
    if (dialog?.open) {
      // A manually opened details view already presents the new warning.
      // Otherwise defer it without replacing another dialog.
      if (dialog.querySelector(".batch-panel")) shownReviewKey = key;
      return;
    }
    open();
  }

  function open() {
    if (!snapshot) return;
    const key = reviewKey();
    const title = key ? (bhBatchInstallText("Подтверждение совместимости")) : snapshot.busy ? (bhBatchInstallText("Установка дополнений")) : (bhBatchInstallText("Результат установки дополнений"));
    modal(title, (bhBatchInstallText('<section class="batch-panel" aria-label="Состояние установки дополнений"></section>')));
    if (key) shownReviewKey = key;
    update();
  }

  function update() {
    if (!snapshot) return;
    const toggle = document.querySelector("[data-batch-open]");
    if (toggle) {
      toggle.hidden = false;
      const needsReview = Boolean(reviewKey());
      toggle.classList.toggle("is-active", Boolean(snapshot.busy) || needsReview);
      toggle.title = needsReview ? (bhBatchInstallText("Требуется подтверждение совместимости")) : snapshot.busy ? (bhBatchInstallText("Установка дополнений выполняется")) : (bhBatchInstallText("Результат установки дополнений"));
      toggle.setAttribute("aria-label", toggle.title);
    }
    const host = document.querySelector(".batch-panel");
    if (!host) return;
    const rowsKey = JSON.stringify([snapshot.id, snapshot.items.map(item => item.project)]);
    if (host.dataset.rows !== rowsKey) {
      host.dataset.rows = rowsKey;
      host.innerHTML = (bhBatchInstallHtml)`<p class="batch-context"></p><div class="batch-overview"><p class="batch-summary" role="status" aria-live="polite"></p><progress class="operation-progress" max="1" value="0" aria-label="Общий прогресс установки"></progress></div>
        <ol class="batch-items" aria-label="Дополнения">${snapshot.items.map(item => (bhBatchInstallHtml)`<li class="batch-item" data-batch-project="${esc(item.project)}"><div class="batch-item-main"><strong class="batch-item-title"></strong><span class="batch-item-status"></span><p class="batch-item-error" hidden></p></div><button class="btn batch-retry" type="button" data-batch-retry="${esc(item.project)}" hidden>${ic("refresh")}Повторить</button></li>`).join("")}</ol>
        <div class="batch-reviews"></div><p class="batch-request-error" role="alert" hidden></p><div class="dialog-actions batch-actions"><button class="btn" type="button" data-batch-retry-failed hidden>${ic("refresh")}Повторить неустановленные</button></div>`;
    }
    const profile = state?.profiles?.find(item => item.id === snapshot.profileId);
    const context = host.querySelector(".batch-context");
    context.textContent = profile ? `${profile.name} · ${loaders[profile.loader]} · ${profile.version}` : (bhBatchInstallText("Выбранная сборка"));
    context.title = context.textContent;
    const counts = summary(snapshot);
    host.querySelector(".batch-summary").textContent = [
      (bhBatchInstallText("Выбрано: ")) + counts.selected,
      (bhBatchInstallText("установлено: ")) + counts.installed,
      (bhBatchInstallText("уже в сборке: ")) + counts.alreadyInstalled,
      (bhBatchInstallText("осталось: ")) + counts.remaining,
      (bhBatchInstallText("не установлено: ")) + (counts.failed + counts.cancelled + counts.needsReview),
    ].join(" · ");
    const progress = host.querySelector("progress");
    progress.max = Math.max(1, counts.selected);
    progress.value = counts.selected - counts.remaining;
    progress.setAttribute("aria-valuetext", (bhBatchInstallHtml)`${counts.selected - counts.remaining} из ${counts.selected} обработано`);
    for (const row of host.querySelectorAll("[data-batch-project]")) {
      const item = snapshot.items.find(value => value.project === row.dataset.batchProject);
      row.dataset.status = item.status;
      const title = row.querySelector(".batch-item-title");
      title.textContent = name(item);
      title.title = title.textContent;
      row.querySelector(".batch-item-status").textContent = labels[item.status] || (bhBatchInstallText("Подготовка…"));
      const error = row.querySelector(".batch-item-error");
      error.textContent = item.error || item.warning || "";
      error.hidden = !error.textContent;
      error.classList.toggle("is-warning", !item.error && Boolean(item.warning));
      const retry = row.querySelector("[data-batch-retry]");
      retry.hidden = Boolean(snapshot.busy) || !retryable.has(item.status);
      retry.disabled = submitting;
      retry.setAttribute("aria-label", (bhBatchInstallText("Повторить установку «")) + name(item) + "»");
    }
    const reviews = host.querySelector(".batch-reviews");
    const reviewsKey = JSON.stringify(snapshot.reviews);
    if (reviews.dataset.items !== reviewsKey) {
      reviews.dataset.items = reviewsKey;
      reviews.innerHTML = snapshot.reviews.map((review, index) => (bhBatchInstallHtml)`<section class="batch-review"><h3>Подтверждение совместимости</h3><p>${(review.request?.items || (review.request?.project ? [review.request] : [])).map(item => esc(name(item))).join(", ")}</p><ul>${(review.warnings || []).map(warning => `<li>${esc(typeof warning === "string" ? warning : warning.message || warning.title || warning.code || (bhBatchInstallText("Совместимость требует проверки")))}</li>`).join("")}</ul><button class="btn" type="button" data-batch-review="${index}">Установить с предупреждением</button></section>`).join("");
    }
    for (const button of reviews.querySelectorAll("button")) button.disabled = Boolean(snapshot.busy) || submitting;
    const retry = host.querySelector("[data-batch-retry-failed]");
    retry.hidden = Boolean(snapshot.busy) || !snapshot.items.some(item => retryable.has(item.status));
    retry.disabled = submitting;
    host.querySelector(".batch-actions").hidden = retry.hidden;
  }

  async function retry(request, acknowledgement = "") {
    if (submitting || snapshot?.busy) return;
    const origin = document.querySelector("#dialog .batch-panel");
    submitting = true;
    update();
    try {
      await runJob("installModrinth", {...request, acknowledgement}, {origin});
    } catch (error) {
      const dialog = document.querySelector("#dialog");
      const node = dialog?.open && origin?.isConnected && dialog.contains(origin) ? origin.querySelector(".batch-request-error") : null;
      if (node) { node.hidden = false; node.textContent = error.message; }
      else notice(error.message, true);
    } finally {
      submitting = false;
      update();
    }
  }

  document.addEventListener("click", async event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.hasAttribute("data-batch-open")) { open(); return; }
    if (!snapshot) return;
    if (button.hasAttribute("data-batch-retry")) {
      const item = snapshot.items.find(item => item.project === button.dataset.batchRetry);
      if (item && retryable.has(item.status)) await retry({id: snapshot.profileId, items: [selection(item)]});
    } else if (button.hasAttribute("data-batch-retry-failed")) {
      await retry({id: snapshot.profileId, items: snapshot.items.filter(item => retryable.has(item.status)).map(selection)});
    } else if (button.hasAttribute("data-batch-review")) {
      const review = snapshot.reviews[Number(button.dataset.batchReview)];
      if (review?.request && review.token) await retry(review.request, review.token);
    }
  });
  window.BatchUI = {start, observe, open, labels, summary, rememberTitles(items) { titles = new Map(items.slice(0, 32).map(item => [item.project, item.title])); }};
})();
