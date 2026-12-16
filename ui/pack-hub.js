"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhPackHubText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhPackHubHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}


// The catalog uses the existing modal host; filters, results and chosen releases
// stay independent of the build list and background refreshes.
(() => {
  const catalog = {github: false, q: "", version: "", loader: "", category: "", sort: "relevance", offset: 0, nextOffset: 0, page: null, fetchedAt: 0, error: "", busy: false, needsSearch: true};
  const categories = {get adventure() { return (bhPackHubText("Приключения")); }, get challenging() { return (bhPackHubText("Испытания")); }, get combat() { return (bhPackHubText("Сражения")); }, get "kitchen-sink"() { return (bhPackHubText("Всё вместе")); }, get lightweight() { return (bhPackHubText("Лёгкие сборки")); }, get magic() { return (bhPackHubText("Магия")); }, get multiplayer() { return (bhPackHubText("Для друзей")); }, get optimization() { return (bhPackHubText("Оптимизация")); }, get quests() { return (bhPackHubText("Квесты")); }, get technology() { return (bhPackHubText("Технологии")); }};
  const community = {page: null, fetchedAt: 0, attemptedAt: 0, busy: false, error: "", needsSearch: true, controller: null};
  const publicationCache = new Map();
  const publicationRequests = new Map();
  const publicationEpochs = new Map();
  const communityDownloads = new Set();
  let publicationRequest = 0;
  let pendingPublication = null, selectedCommunity = null;
  const sharingEnabled = () => typeof state !== "undefined" && state?.capabilities?.communitySharing === true;
  const showCommunity = () => !catalog.github && sharingEnabled();
  const exactCommunityId = () => showCommunity() && (/^BH-[0-9A-F]{12}$/i.test(catalog.q.trim())
    || /^https:\/\/blockharbor-community-catalog\.ded8timon\.chatgpt\.site\/v1\/builds\/BH-[0-9A-F]{12}(?:\/archive)?$/i.test(catalog.q.trim()));
  let expanded = null;
  const releaseInstalls = new Map();
  let searchGeneration = 0, selectedProject = null, prepared = null;
  let previewSteamAccepted = new Set();
  let searchController = null, catalogScroll = 0, returnFocus = null, catalogOpen = false;
  const feature = (action, params = {}, options = {}) => api("/api/feature?" + new URLSearchParams({action, ...params}), options);
  const button = (attr, label, icon = "", cls = "") => `<button type="button" class="btn ${cls}" ${attr}>${icon ? ic(icon) : ""}${label}</button>`;
  const option = (value, label, selected) => `<option value="${esc(value)}"${selected === value ? " selected" : ""}>${esc(label)}</option>`;
  const empty = (message) => `<div class="empty">${esc(message)}</div>`;
  const number = ({format: value => (globalThis.BlockHarborI18n ? globalThis.BlockHarborI18n.number(value) : new Intl.NumberFormat("ru-RU").format(value))});

  // Search descriptions are public provider text, not keys in the UI dictionary.
  // Prefer author translations, then an already-installed on-device translator.
  // Category summaries work offline and do not invent facts about a project.
  const language = () => globalThis.BlockHarborI18n?.language || document.documentElement?.lang || "ru";
  const translated = new Map(), translating = new Map();
  function authorDescription(item, code) {
    const normalize = key => key.toLowerCase().replace("_", "-");
    const variants = Object.entries(item?.descriptions || {}).filter(([, value]) => typeof value === "string" && value.trim());
    return (variants.find(([key]) => normalize(key) === normalize(code)) ||
      variants.find(([key]) => normalize(key).split("-")[0] === normalize(code).split("-")[0]))?.[1]?.trim();
  }
  function isLocal(text, code) {
    if (!text) return false;
    if (code === "ru") return /[а-яё]{3}/i.test(text);
    if (code === "ar") return /[\u0600-\u06ff]/.test(text);
    if (code === "ja") return /[\u3040-\u30ff]/.test(text);
    if (code === "zh-CN") return /[\u4e00-\u9fff]/.test(text) && !/[\u3040-\u30ff]/.test(text);
    return code === "en" && !/[а-яё\u0600-\u06ff\u3040-\u30ff\u4e00-\u9fff]/i.test(text);
  }
  const descriptionKey = (code, text) => JSON.stringify([code, text]);
  const providerText = item => typeof item?.description === "string" ? item.description.trim().slice(0, 800) : "";
  const packSummary = Object.freeze({
    "optimization": "Сборка для повышения производительности Minecraft.",
    "lightweight": "Лёгкая сборка для игры с меньшей нагрузкой на компьютер.",
    "adventure": "Сборка для тех, кто любит исследовать мир и искать приключения.",
    "challenging": "Сборка для игроков, которым нужны более сложные испытания.",
    "combat": "В этой сборке основной упор сделан на сражения.",
    "kitchen-sink": "В сборке собраны моды для разных стилей игры.",
    "magic": "Сборка для игры с магией и сверхъестественными способностями.",
    "multiplayer": "Сборка рассчитана на совместную игру с друзьями.",
    "quests": "Задания помогают освоить сборку и выбрать следующую цель в игре.",
    "technology": "Сборка посвящена технологиям и техническим механизмам.",
  });
  function description(item, kind = "modpack") {
    const code = language(), original = providerText(item);
    const localized = authorDescription(item, code) || translated.get(descriptionKey(code, original));
    if (localized) return localized;
    if (isLocal(original, code)) return original;
    const i18n = globalThis.BlockHarborI18n;
    const tags = [];
    let summary = "";
    for (const id of Array.isArray(item?.categories) ? item.categories : []) {
      if (typeof id !== "string") continue;
      if (kind === "modpack" && !summary && Object.hasOwn(packSummary, id)) {
        summary = bhPackHubText(packSummary[id]);
        break;
      }
      const label = kind === "modpack" && Object.hasOwn(categories, id) ? categories[id] :
        i18n?.catalogLabel?.("option", id, "", "category") || i18n?.catalogLabel?.("option", id, "", "feature");
      if (label && !tags.includes(label)) tags.push(label);
      if (tags.length >= 4) break;
    }
    const label = kind === "modpack" ? bhPackHubText("Модпаки") : kind === "mods" ? bhPackHubText("Мод")
      : kind === "shaderpacks" ? bhPackHubText("Шейдер") : bhPackHubText("Ресурс-пак");
    if (!summary && tags.length) summary = [label, ...tags].join(" · ");
    // Keep an author's exact description when no translation model is present.
    return [summary, original].filter(Boolean).join("\n") || label;
  }

  async function localizeDescription(element, item) {
    const code = language(), text = providerText(item);
    if (!element || !text || !globalThis.Translator?.availability || isLocal(text, code) || authorDescription(item, code)) return;
    const sourceLanguage = ["ru", "ja", "zh-CN", "ar"].find(source => isLocal(text, source)) || "en";
    const key = descriptionKey(code, text);
    if (translated.has(key) || translating.size >= 3 && !translating.has(key)) return;
    if (!translating.has(key)) {
      const pair = {sourceLanguage, targetLanguage: code};
      const read = async () => {
        if (await globalThis.Translator.availability(pair) !== "available" || !element.isConnected) return;
        const engine = await globalThis.Translator.create(pair);
        try {
          const result = await engine.translate(text);
          if (!result?.trim()) return;
          if (translated.size >= 128) translated.delete(translated.keys().next().value);
          translated.set(key, result.trim().slice(0, 1600));
        } finally { engine.destroy?.(); }
      };
      translating.set(key, read().catch(() => {}).finally(() => translating.delete(key)));
    }
    const before = element.textContent;
    await translating.get(key);
    if (element.isConnected && element.textContent === before && language() === code && translated.has(key))
      element.textContent = translated.get(key);
  }

  const releasePages = new Map();
  function releases(project) {
    const previous = releasePages.get(project);
    if (previous?.until > Date.now()) return previous.promise;
    // Only display metadata is cached. Installation always validates the
    // selected project, release, hashes and archive again on the backend.
    const entry = {until: Date.now() + 30000};
    const remove = () => { if (releasePages.get(project) === entry) releasePages.delete(project); };
    entry.promise = feature("packVersions", {project, compact: "1"}).then(data => {
      if (data?.project && data.project !== project) {
        remove();
        throw new Error(bhPackHubText("Выбери выпуск модпака ещё раз."));
      }
      if (!Array.isArray(data?.versions) || !data.versions.length || data.partial) remove();
      else entry.until = Date.now() + 90000;
      return data;
    }, error => { remove(); throw error; });
    if (releasePages.size >= 24) releasePages.delete(releasePages.keys().next().value);
    releasePages.set(project, entry);
    return entry.promise;
  }
  let warming = 0;
  function warmRelease(project) {
    if (!project || warming >= 2 || document.hidden || !catalogOpen) return;
    warming++;
    releases(project).catch(() => {}).finally(() => warming--);
  }
  function warmNeighbors() {
    const page = catalog.page;
    if (!catalogOpen || !page?.hits?.length || document.hidden || catalog.busy || catalog.needsSearch ||
        exactCommunityId() || page.partial || page.limit <= 0) return;
    // Never prefetch an entire catalog. One adjacent page and the top two
    // cards are sufficient; other releases are requested by pointer intent.
    const next = catalog.offset + page.limit;
    if (next < page.total && next <= 100000) browse(next).catch(() => {});
    for (const item of page.hits.slice(0, 2)) warmRelease(item.id);
  }
  function bindReleaseIntent(slot) {
    const card = slot.closest(".pack-card");
    const project = card?.querySelector("[data-pack-project]")?.dataset.packProject;
    if (!project || card.dataset.intentBound) return;
    card.dataset.intentBound = "true";
    let timer;
    card.addEventListener("pointerenter", () => {
      clearTimeout(timer);
      timer = setTimeout(() => { if (card.isConnected) warmRelease(project); }, 80);
    });
    card.addEventListener("pointerleave", () => clearTimeout(timer));
    card.addEventListener("focusin", () => warmRelease(project));
  }

  function discardPrepared() {
    previewSteamAccepted = new Set();
    if (!prepared) return;
    const token = prepared.token;
    prepared = null;
    act("packDiscard", {token}).catch(() => {});
  }

  function stopSearch() {
    ++searchGeneration;
    searchController?.abort();
    searchController = null;
    catalog.busy = false;
    community.controller?.abort();
    community.controller = null;
    community.busy = false;
  }

  function packModal(title, content, page, options = {}) {
    if (!catalogOpen) {
      returnFocus = document.activeElement !== document.body ? document.activeElement : document.querySelector('[data-act="packCatalog"]');
      catalogOpen = true;
    }
    modal(title, `<div class="pack-dialog" data-pack-view="${page}">${content}</div>`, options);
  }

  function rememberCatalog() {
    const host = document.querySelector(".pack-hub");
    if (!host) return;
    catalog.q = host.querySelector('[name="q"]').value;
    catalogScroll = host.querySelector(".pack-results").scrollTop;
  }

  function openCatalog({focusProject = "", focusCommunity = ""} = {}) {
    discardPrepared();
    collapseReleases();
    if (catalog.page && Date.now() - catalog.fetchedAt >= 90000) catalog.needsSearch = true;
    packModal((bhPackHubText("Каталог сборок")), renderPacks(), "catalog");
    loadArt();
    warmNeighbors();
    const host = document.querySelector(".pack-hub");
    host.querySelector(".pack-results").scrollTop = catalogScroll;
    const previous = [...host.querySelectorAll("[data-pack-project], [data-pack-community]")].find(button =>
      button.dataset.packProject === focusProject || button.dataset.packCommunity === focusCommunity);
    (previous || host.querySelector('[name="q"]'))?.focus({preventScroll: true});
    if ((!catalog.page || catalog.needsSearch) && !catalog.busy) search(catalog.nextOffset);
    if (showCommunity() && !community.busy && (community.needsSearch || Date.now() - community.fetchedAt >= 15000)) searchCommunity(community.page?.offset || 0);
  }

  function results() {
    if (!catalog.page) return "";
    if (!catalog.page.hits.length) return empty((bhPackHubText("Модпаки не найдены. Попробуй другие фильтры.")));
    const install = bhPackHubText("Установить");
    return `<div class="pack-grid pack-list">${catalog.page.hits.map((item, index) => `<article class="pack-card catalog-choice">
      <div class="catalog-result">
        <span class="pack-art" data-pack-icon="${esc(item.icon)}">${ic("layers")}</span>
        <div class="catalog-copy"><strong dir="auto">${esc(item.title)}</strong>
          <span class="catalog-description" dir="auto">${esc(description(item))}</span>
          <small>${item.author ? `<bdi>${esc(item.author)}</bdi> · ` : ""}${bhPackHubText("Скачиваний")} ${number.format(item.downloads || 0)}</small>
        </div>
      </div>
      <div class="catalog-row-actions"><div class="catalog-split">
        <button type="button" class="btn main" data-pack-project="${esc(item.id)}" aria-expanded="false"
          aria-controls="packReleases${index}" aria-label="${install} · ${esc(item.title)}">${install}<span aria-hidden="true">${ic("down")}</span></button>
      </div></div>
      <div class="catalog-versions pack-release" id="packReleases${index}" hidden></div>
    </article>`).join("")}</div>`;
  }

  function pager() {
    const page = catalog.page;
    if (!page || exactCommunityId()) return "";
    return (bhPackHubHtml)`<div class="pack-pager" aria-label="Страницы модпаков">${button('data-pack-page="previous"' + (catalog.offset <= 0 || catalog.busy ? " disabled" : ""), (bhPackHubText("Назад")), "back")}<span class="meta">Модпаки · ${page.total ? (bhPackHubHtml)`${page.offset + 1}–${Math.min(page.total, page.offset + page.limit)} из ${number.format(page.total)}` : (bhPackHubText("0 результатов"))}</span>${button('data-pack-page="next"' + (catalog.offset + page.limit >= page.total || catalog.busy ? " disabled" : ""), (bhPackHubText("Далее")), "arrow")}</div>`;
  }

  function communityResults() {
    if (!showCommunity()) return "";
    const page = community.page;
    let status = "";
    if (community.error) status = `<p class="pack-status pack-error" role="status">${esc(community.error)} ${button("data-pack-community-retry", (bhPackHubText("Повторить")))}</p>`;
    else if (community.busy) status = (bhPackHubText('<p class="pack-status" role="status">Ищем сборки игроков…</p>'));
    else if (page?.warning || ["github", "github-legacy"].includes(page?.source)) status = `<p class="pack-status pack-error" role="status">${esc(page.warning || (bhPackHubText("Основной каталог недоступен. В резервном каталоге нет новых часовых публикаций.")))}</p>`;
    else if (page && !page.hits.length) status = (bhPackHubText('<p class="pack-status" role="status">Сборок игроков по этому запросу пока нет.</p>'));
    else if (page?.source === "primary" && page.hits.some(item => !item.expiresAt))
      status = (bhPackHubText('<p class="pack-status" role="status">Основной сервер ещё не подтверждает часовое автоудаление публикаций.</p>'));
    const cards = (page?.hits || []).map(item => `<article class="pack-card"><h4>${esc(item.name)}</h4>
      <p>Minecraft ${esc(item.minecraft)} · ${esc(loaders[item.loader] || item.loader)} · ${esc(categories[item.category] || item.category)}</p>
      <div class="pack-card-footer"><span class="meta">${esc(item.id)} · ${fmt(item.size)}</span>${button(`data-pack-community="${esc(item.id)}"${communityDownloads.has(item.id) ? ' disabled aria-busy="true"' : ""}`, (bhPackHubText("Скачать")), "download")}</div></article>`).join("");
    return (bhPackHubHtml)`<h3 class="pack-source-title">Сборки игроков BlockHarbor</h3>${status}<div class="pack-grid" aria-busy="${community.busy}">${cards}</div>`;
  }

  function communityPager() {
    if (!showCommunity()) return "";
    const page = community.page;
    if (!page || page.total <= page.limit) return "";
    return (bhPackHubHtml)`<div class="pack-pager" aria-label="Страницы сборок игроков">${button('data-pack-community-page="prev"' + (community.busy || !page.offset ? " disabled" : ""), (bhPackHubText("Назад")), "back")}
      <span class="meta">Игроки · ${page.offset + 1}–${Math.min(page.total, page.offset + page.limit)} из ${number.format(page.total)}</span>
      ${button('data-pack-community-page="next"' + (community.busy || page.offset + page.limit >= page.total ? " disabled" : ""), (bhPackHubText("Далее")), "arrow")}</div>`;
  }

  function updateCommunityResults(host) {
    if (!showCommunity() || !host?.isConnected) return;
    host.innerHTML = communityResults();
    const pagination = host.closest(".pack-hub")?.querySelector(".community-page-host");
    if (pagination) pagination.innerHTML = communityPager();
  }

  async function searchCommunity(offset = 0, quiet = false) {
    if (!showCommunity()) return;
    community.controller?.abort();
    const controller = new AbortController();
    community.controller = controller;
    community.busy = true;
    community.attemptedAt = Date.now();
    community.needsSearch = true;
    community.error = "";
    const host = document.querySelector(".community-results");
    if (!quiet) updateCommunityResults(host);
    try {
      const page = await feature("communitySearch", {q: catalog.q, category: catalog.category, version: catalog.version, loader: catalog.loader, offset}, {signal: controller.signal});
      if (controller.signal.aborted || !showCommunity()) return;
      community.page = page;
      community.fetchedAt = Date.now();
      community.needsSearch = false;
      if (offset > 0 && page.total <= offset) {
        community.controller = null;
        return searchCommunity(0, quiet);
      }
    } catch (error) {
      if (!controller.signal.aborted) community.error = error.message;
    } finally {
      if (community.controller === controller) {
        community.controller = null;
        community.busy = false;
        updateCommunityResults(host);
      }
    }
  }

  function searchCatalog() {
    // Retain the previous cards while both sources refresh. Clearing their
    // heights first makes the second source jump underneath the pointer.
    community.needsSearch = true;
    catalog.needsSearch = true;
    updateResults();
    document.querySelector(".pack-results")?.scrollTo(0, 0);
    if (showCommunity()) searchCommunity();
    search();
  }

  function updateShareButtons(id) {
    if (!sharingEnabled()) return;
    const rows = (publicationCache.get(id)?.publications || []).filter(row => !row.expiresAt || row.expiresAt * 1000 > Date.now());
    const published = rows.some(row => !row.statusUnverified), uncertain = rows.length > 0 && !published;
    for (const control of document.querySelectorAll('[data-pack-share]')) {
      if (control.dataset.packShare !== id) continue;
      const name = state.profiles.find(p => p.id === id)?.name || "";
      control.classList.toggle("is-published", published);
      control.title = uncertain ? (bhPackHubText("Проверить публикацию")) : published ? (bhPackHubText("Управление публикацией")) : (bhPackHubText("Поделиться сборкой"));
      const title = uncertain ? (bhPackHubText("Проверить публикацию")) : published ? (bhPackHubText("Опубликовано")) : (bhPackHubText("Поделиться"));
      control.setAttribute("aria-label", title + ": " + name);
      const label = control.querySelector("span");
      if (label) label.textContent = title;
    }
  }

  function savePublications(id, data) {
    const publications = Array.isArray(data.publications) ? data.publications : [];
    publicationCache.set(id, {publications, fetched: Date.now()});
    updateShareButtons(id);
    return publications;
  }

  async function fetchPublications(id, force = false) {
    if (!sharingEnabled()) return [];
    const cached = publicationCache.get(id);
    if (!force && cached && Date.now() - cached.fetched < 15000)
      return cached.publications.filter(row => !row.expiresAt || row.expiresAt * 1000 > Date.now());
    if (publicationRequests.has(id)) return publicationRequests.get(id);
    const epoch = publicationEpochs.get(id) || 0;
    const request = feature("communityPublication", {id}).then(data => {
      if (!sharingEnabled()) return [];
      if ((publicationEpochs.get(id) || 0) !== epoch) return data.publications || [];
      return savePublications(id, data);
    }).finally(() => {
      if (publicationRequests.get(id) === request) publicationRequests.delete(id);
    });
    publicationRequests.set(id, request);
    return request;
  }

  function refreshOpenCommunity() {
    if (showCommunity() && !document.hidden && document.querySelector('.pack-dialog[data-pack-view="catalog"]') &&
        !community.busy && Date.now() - community.attemptedAt >= 15000)
      searchCommunity(community.page?.offset || 0, true);
  }

  function refreshShareButtons() {
    if (!sharingEnabled() || !state?.profiles?.length || !document.querySelector("[data-pack-share]")) return;
    const current = ++publicationRequest;
    const ids = state.profiles.map(p => p.id);
    for (const id of ids) updateShareButtons(id);
    // Query only uncached/expired profiles. Do not block the build list on network access.
    for (const id of ids) {
      fetchPublications(id).then(() => {
        if (current === publicationRequest) updateShareButtons(id);
      }).catch(() => {
        // Offline mode retains a previously known status instead of showing a false "Поделиться".
      });
    }
  }


  function publicationRows(list) {
    if (!list.length) return "";
    return `<div class="community-publications">${list.map(row => (bhPackHubHtml)`<section class="community-receipt">
      ${list.length > 1 ? `<p class="community-receipt-name">${esc(row.name)}</p>` : ""}
      <label class="community-code-label">Код или ссылка на сборку</label>
      <p class="community-expiry">${row.expiresAt
        ? (row.statusUnverified ? (bhPackHubText("Последний подтверждённый срок: ")) : (bhPackHubText("Публикация доступна до "))) + esc(new Date(row.expiresAt * 1000).toLocaleString(globalThis.BlockHarborI18n?.locale || "ru-RU", {dateStyle:"short", timeStyle:"short"})) + (bhPackHubText(", затем автоматически удалится из каталога."))
        : (bhPackHubText("Сервер не подтвердил срок автоматического удаления. Когда публикация станет не нужна, удали её вручную."))} Локальная сборка сохранится.</p>
      <div class="community-id"><input class="field" readonly aria-label="Код сборки ${esc(row.name)}" data-publication-id="${esc(row.build)}" value="${esc(row.build)}">
        ${button("data-pack-copy-id", (bhPackHubText("Скопировать ID")), "copy")}</div>
      <div class="community-published-actions" role="group" aria-label="Действия с публикацией ${esc(row.name)}">
        ${row.shareUrl ? button(`data-pack-copy-link="${esc(row.shareUrl)}"`, (bhPackHubText("Скопировать ссылку")), "copy") : ""}
        ${button(`data-pack-withdraw="${esc(row.build)}"`, (bhPackHubText("Удалить публикацию")), "trash", "danger")}
      </div>
      <p class="note">Друг может вставить ID или ссылку в «Каталог сборок». Ссылка также скачивает ZIP в браузере, пока публикация доступна.</p>
    </section>`).join("")}</div>`;
  }

  async function readPublications(form) {
    if (!sharingEnabled()) return;
    const host = form.querySelector(".community-receipts");
    const revision = String(Number(host.dataset.revision || 0) + 1);
    host.dataset.revision = revision;
    try {
      const publications = await fetchPublications(form.dataset.packPublish, true);
      if (!sharingEnabled() || !form.isConnected || host.dataset.revision !== revision) return;
      host.innerHTML = publicationRows(publications);
      form.classList.remove("is-checking");
      form.classList.toggle("is-published", publications.length > 0);
      form.classList.toggle("is-unverified", publications.some(row => row.statusUnverified));
      syncPublicationSubmit(form);
      form.querySelector(".community-publication-status").textContent = publications.length
        ? publications.some(row => row.statusUnverified)
          ? (bhPackHubText("Статус: доступность публикации не подтверждена. Код и удаление доступны."))
          : (bhPackHubText("Статус: опубликовано. Автоматическое удаление через 1 час после публикации."))
        : (bhPackHubText("Статус: не опубликовано."));
      if (pendingPublication?.id === form.dataset.packPublish) {
        setPublicationBusy(form, true, pendingPublication.progress);
      }
    } catch (error) {
      if (!form.isConnected || host.dataset.revision !== revision) return;
      form.classList.add("is-checking");
      syncPublicationSubmit(form);
      form.querySelector(".community-publication-status").textContent = (bhPackHubText("Не удалось проверить статус публикации."));
      host.innerHTML = `<p class="pack-error" role="alert">${esc(error.message)}</p>
        <div class="community-retry-actions" role="group">
          ${button("data-pack-publication-retry", (bhPackHubText("Повторить проверку")))}
        </div>`;
    }
  }

  function syncPublicationSubmit(form) {
    // Keep the action beside status while the publication is checked.
    const submit = form.elements.namedItem("communityPublishSubmit");
    if (!submit) return;
    submit.hidden = form.classList.contains("is-published");
    submit.disabled = submit.hidden || form.classList.contains("is-checking") || form.dataset.policyVerified !== "true" || form.getAttribute("aria-busy") === "true";
  }

  async function readPublicationCapabilities(form) {
    if (!sharingEnabled()) return;
    const status = form.querySelector(".community-policy-status");
    const retry = form.querySelector("[data-pack-policy-retry]");
    form.dataset.policyVerified = "false";
    syncPublicationSubmit(form);
    if (retry) retry.disabled = true;
    try {
      const policy = await feature("communityCapabilities");
      if (!sharingEnabled() || !form.isConnected || !status) return;
      status.textContent = policy?.message || (bhPackHubText("Не удалось подтвердить правила публикации на сервере."));
      status.dataset.mode = policy?.enabled === true ? "verified" : "unverified";
      form.dataset.policyVerified = String(policy?.enabled === true);
      syncPublicationSubmit(form);
      if (retry) retry.hidden = policy?.enabled === true;
    } catch (error) {
      if (!form.isConnected || !status) return;
      status.textContent = (bhPackHubText("Невозможно проверить сервер. Часовое удаление и антиспам не подтверждены."));
      status.dataset.mode = "unverified";
      if (retry) retry.hidden = false;
    } finally {
      if (retry?.isConnected) retry.disabled = false;
    }
  }

  function showPublish(id) {
    if (!sharingEnabled()) return;
    const profile = state.profiles.find(p => p.id === id);
    if (!profile) return;
    const previous = (publicationCache.get(id)?.publications || []).filter(row =>
      !row.expiresAt || row.expiresAt * 1000 > Date.now());
    const knownPublished = previous.length > 0;
    modal((bhPackHubText("Поделиться сборкой")), (bhPackHubHtml)`<form id="communityPublishForm" class="community-publish ${knownPublished ? "is-published" : "is-checking"}" data-pack-publish="${esc(id)}">
      <label>Название в каталоге<input class="field" name="name" value="${esc(profile.name)}" required maxlength="48" autocomplete="off" spellcheck="false"></label>
      <div class="field-group"><label>Версия Minecraft<input class="field" readonly value="${esc(profile.version)}"></label>
      <label>Загрузчик<input class="field" readonly value="${esc(loaders[profile.loader] || profile.loader)}"></label></div>
      <label>Категория<select class="field" name="category" aria-label="Категория" required><option value="">Выбери категорию</option>${Object.entries(categories).map(([value, label]) => option(value, label, "")).join("")}</select></label>
      <label class="community-config-toggle"><input type="checkbox" name="includeConfigs" aria-describedby="communityConfigHelp"><span>Включить настройки модов</span></label>
      <p class="note" id="communityConfigHelp" hidden>В архив войдут подходящие файлы из config и defaultconfigs. Перед публикацией проверь их содержимое на личные данные.</p>
      <p class="note community-publish-description">Максимальный размер ZIP — 256 МиБ. Новая публикация доступна 60 минут, одновременно разрешены 3 активные публикации. Для одной сборки разрешены 3 попытки подряд, затем — не более одной новой попытки каждые 5 минут. Публикация станет доступна после подтверждения этих правил сервером. Миры, журналы и данные учётных записей не публикуются.</p>
      <p role="status" class="community-policy-status">Проверяем, действуют ли новые ограничения на сервере…</p>
      <button type="button" class="linkbtn" data-pack-policy-retry hidden>Повторить проверку сервера</button>
      <p role="status" class="community-feedback"></p>
      <div class="community-receipts">${knownPublished ? publicationRows(previous) : ""}</div>
      <div class="community-publish-footer"><button id="communityPublishSubmit" class="btn main" type="submit" data-pack-publish-submit disabled>${ic("share")}Опубликовать</button><p role="status" class="community-publication-status">Проверяем статус публикации…</p></div>
    </form>`, {contentSized: true});
    const form = document.querySelector("[data-pack-publish]");
    if (pendingPublication?.id === id) setPublicationBusy(form, true, pendingPublication.progress);
    readPublicationCapabilities(form);
    readPublications(form);
  }

  function setPublicationBusy(form, busy, message) {
    form.setAttribute("aria-busy", String(busy));
    for (const control of form.querySelectorAll('input[name], select, [data-pack-withdraw]')) control.disabled = busy;
    syncPublicationSubmit(form);
    form.querySelector(".community-feedback").textContent = message;
  }

  function showPublicationBan(details) {
    const seconds = Math.max(0, Number(details?.retryAfterSeconds) || 300);
    const totalMinutes = Math.ceil(seconds / 60);
    const remaining = totalMinutes + (bhPackHubText(" мин"));
    const until = Number(details?.blockedUntil);
    const date = Number.isSafeInteger(until) && until > Date.now() / 1000 &&
      until < Date.now() / 1000 + seconds + 60
        ? new Date(until * 1000).toLocaleString(globalThis.BlockHarborI18n?.locale || "ru-RU", {dateStyle:"short", timeStyle:"short"})
        : "";
    modal((bhPackHubText("Повторная публикация")), (bhPackHubHtml)`
      <section class="community-ban-dialog" role="alert">
        <h3>Подожди перед следующей попыткой</h3>
        <p>Для этой сборки использованы 3 быстрые попытки. Следующая попытка станет доступна после паузы; далее можно пробовать не чаще одного раза в 5 минут.</p>
        <p><strong>Осталось: ${esc(remaining)}</strong>${date ? (bhPackHubText(" · До ")) + esc(date) : ""}</p>
        <p class="note">Остальные возможности BlockHarbor работают как обычно: ты можешь запускать Minecraft, устанавливать моды и скачивать сборки игроков.</p>
        <div class="dialog-actions community-ban-actions">
          ${button('data-act="close"', (bhPackHubText("Понятно")))}
        </div>
      </section>`);
  }

  function observeJob(job) {
    if (!sharingEnabled()) return;
    refreshOpenCommunity();
    const request = pendingPublication;
    if (!request || !request.job || job.id !== request.job || job.busy) return;
    pendingPublication = null;
    if (job.ok) {
      publicationCache.delete(request.id);
      publicationEpochs.set(request.id, (publicationEpochs.get(request.id) || 0) + 1);
      publicationRequests.delete(request.id);
      // Refresh the listing button even if the management dialog has been closed.
      fetchPublications(request.id, true).catch(() => {});
      community.needsSearch = true;
      if (document.querySelector(".community-results")) searchCommunity();
    }
    const form = document.querySelector("[data-pack-publish]");
    if (job.publicationBan) {
      if (form?.dataset.packPublish === request.id) setPublicationBusy(form, false, job.message);
      showPublicationBan(job.publicationBan);
      return;
    }
    if (form?.dataset.packPublish !== request.id) return;
    setPublicationBusy(form, false, job.ok ? request.done : job.message);
    if (job.ok) readPublications(form);
  }

  async function publicationAction(form, action, params) {
    if (!sharingEnabled()) return;
    if (pendingPublication) return notice((bhPackHubText("Дождись завершения текущей публикации.")), true);
    const publishing = action === "communityPublish";
    const request = {id: form.dataset.packPublish, job: null,
      progress: publishing ? (bhPackHubText("Публикуем сборку…")) : (bhPackHubText("Снимаем сборку с публикации…")),
      done: publishing ? (bhPackHubText("Сборка опубликована. Её ID можно скопировать ниже.")) : (bhPackHubText("Сборка снята с публикации."))};
    pendingPublication = request;
    setPublicationBusy(form, true, request.progress);
    try {
      request.job = await runJob(action, {id: request.id, ...params});
      if (state.job) observeJob(state.job);
    } catch (error) {
      pendingPublication = null;
      if (form.isConnected) setPublicationBusy(form, false, error.message);
      else notice(error.message, true);
    }
  }

  const packSearchLabel = () => showCommunity() ? (bhPackHubText("Название сборки, ID или ссылка")) : (bhPackHubText("Название модпака"));

  function renderPacks() {
    const sharing = sharingEnabled();
    const searchLabel = packSearchLabel();
    return (bhPackHubHtml)`<section class="pack-hub"><div class="pack-intro"><p>Готовые сборки устанавливаются отдельно, со своей версией Minecraft и настройками.</p></div><form class="pack-search" data-pack-search role="search"><input type="search" class="field" name="q" maxlength="180" placeholder="${searchLabel}" aria-label="${searchLabel}" value="${esc(catalog.q)}"><button class="btn main" type="submit">${ic("search")}Найти</button><button type="button" class="btn catalog-github" data-pack-github aria-pressed="${catalog.github}" dir="ltr">GitHub</button></form>
      <div class="pack-filters"><label>Minecraft<select class="field" data-pack-filter="version">${option("", (bhPackHubText("Все версии")), catalog.version)}${(state.versions || []).map(v => option(v, v, catalog.version)).join("")}</select></label>
      <label>Загрузчик<select class="field" data-pack-filter="loader">${option("", (bhPackHubText("Любой")), catalog.loader)}${Object.entries(loaders).map(([v, label]) => option(v, label, catalog.loader)).join("")}</select></label>
      <label>Категория<select class="field" data-pack-filter="category">${Object.entries({"": (bhPackHubText("Все категории")), ...categories}).map(([v, label]) => option(v, label, catalog.category)).join("")}</select></label>
      <label>Сортировка<select class="field" data-pack-filter="sort">${Object.entries({relevance: (bhPackHubText("По релевантности")), downloads: (bhPackHubText("По загрузкам")), follows: (bhPackHubText("По подписчикам")), newest: (bhPackHubText("Сначала новые")), updated: (bhPackHubText("Недавно обновлённые"))}).map(([v, label]) => option(v, label, catalog.sort)).join("")}</select></label></div>
      <div class="pack-results">${sharing ? (bhPackHubHtml)`<section class="community-results" aria-label="Сборки игроков BlockHarbor"${catalog.github ? " hidden" : ""}>${communityResults()}</section>` : ""}
      <section class="pack-modrinth" aria-label="Модпаки"${exactCommunityId() ? " hidden" : ""}><h3 class="pack-source-title">Модпаки</h3><p class="pack-status${catalog.error ? " pack-error" : ""}" role="status">${esc(catalog.error || (catalog.busy ? (bhPackHubText("Загружаем каталог…")) : ""))}</p><div class="pack-source-results" aria-busy="${catalog.busy}">${results()}</div></section></div><footer class="pack-pagination">${sharing ? `<div class="community-page-host"${catalog.github ? " hidden" : ""}>${communityPager()}</div>` : ""}<div class="pack-page-host">${pager()}</div></footer></section>`;
  }

  function loadArt() {
    for (const slot of document.querySelectorAll("[data-pack-icon]")) {
      bindReleaseIntent(slot);
      if (slot.querySelector("img")) continue;
      const url = slot.dataset.packIcon;
      if (!/^https:\/\/cdn\.modrinth\.com\//.test(url)) continue;
      const image = new Image(76, 76);
      image.alt = "";
      image.loading = "lazy";
      image.decoding = "async";
      image.addEventListener("error", () => image.remove(), {once: true});
      slot.append(image);
      image.src = url;
    }
  }

  function updateResults() {
    const host = document.querySelector(".pack-hub");
    if (!host) return;
    collapseReleases();
    host.querySelector(".pack-modrinth").hidden = exactCommunityId();
    host.querySelector('[data-pack-filter="sort"]').disabled = exactCommunityId();
    host.querySelector(".pack-source-results").innerHTML = results();
    host.querySelector(".pack-source-results").setAttribute("aria-busy", String(catalog.busy));
    host.querySelector(".pack-page-host").innerHTML = pager();
    const status = host.querySelector(".pack-modrinth .pack-status");
    status.textContent = catalog.error || (catalog.busy ? (bhPackHubText("Загружаем каталог…")) : "");
    status.classList.toggle("pack-error", !!catalog.error);
    loadArt();
  }

  function browse(offset, signal) {
    const params = {q:catalog.q, version:catalog.version, loader:catalog.loader, category:catalog.category, sort:catalog.sort, offset};
    if (catalog.github) params.source = "github";
    const request = () => feature("packSearch", params, {signal});
    return typeof readBrowsePage === "function"
      ? readBrowsePage("packs/" + document.documentElement.lang + JSON.stringify(params), request, signal)
      : request();
  }
  function warmPage() {
    if (!catalogOpen && !catalog.busy && !catalog.page && !catalog.q && !exactCommunityId())
      browse(0).catch(() => {});
  }
  async function search(offset = 0) {
    collapseReleases();
    const generation = ++searchGeneration;
    searchController?.abort();
    if (exactCommunityId()) {
      searchController = null;
      catalog.busy = false;
      catalog.needsSearch = false;
      updateResults();
      return;
    }
    const controller = new AbortController();
    searchController = controller;
    catalog.nextOffset = offset;
    catalog.needsSearch = true;
    catalog.busy = true;
    catalog.error = "";
    // Keep the previous page visible until a replacement has arrived.
    const host = document.querySelector(".pack-hub");
    if (host) {
      host.querySelector(".pack-source-results").setAttribute("aria-busy", "true");
      host.querySelector(".pack-modrinth .pack-status").textContent = (bhPackHubText("Загружаем каталог…"));
      host.querySelector(".pack-page-host").innerHTML = pager();
    }
    try {
      const page = await browse(offset, controller.signal);
      if (generation !== searchGeneration || controller.signal.aborted) return;
      catalog.page = page;
      catalog.fetchedAt = Date.now();
      catalog.offset = offset;
      catalog.needsSearch = false;
      catalogScroll = 0;
    } catch (error) {
      if (generation === searchGeneration && !controller.signal.aborted) catalog.error = error.message;
    } finally {
      if (generation === searchGeneration) {
        catalog.busy = false;
        searchController = null;
        updateResults();
        warmNeighbors();
        if (!catalog.error) document.querySelector(".pack-results")?.scrollTo(0, 0);
      }
    }
  }

  function collapseReleases(restoreFocus = false) {
    if (!expanded) return;
    const {trigger, panel} = expanded;
    expanded = null;
    trigger.setAttribute("aria-expanded", "false");
    panel.hidden = true;
    panel.replaceChildren();
    if (restoreFocus) trigger.focus();
  }

  function currentRelease(view) {
    return view === expanded && view.panel.isConnected && document.querySelector("#dialog").open;
  }

  function releaseList(versions) {
    const labels = {release: bhPackHubText("Релиз"), beta: bhPackHubText("Бета"), alpha: bhPackHubText("Альфа")};
    return versions.map(v => {
      const title = String(v.name || v.number || v.id);
      const info = [v.number && !title.includes(v.number) ? v.number : "",
        v.minecraft?.length ? "Minecraft " + v.minecraft.join(", ") : "",
        v.loaders?.map(id => Object.hasOwn(loaders, id) ? loaders[id] : id).join(", "),
        Object.hasOwn(labels, v.type) ? labels[v.type] : "", v.size ? fmt(v.size) : ""].filter(Boolean).join(" · ");
      return `<div class="catalog-release">
        <div class="catalog-version"><strong dir="auto">${esc(title)}</strong><small>${esc(info)}</small></div>
        <button type="button" class="btn catalog-install-release" data-pack-version="${esc(v.id)}"
          aria-label="${bhPackHubText("Установить")} · ${esc(title)}">${bhPackHubText("Установить")}</button>
      </div>`;
    }).join("");
  }

  async function toggleReleases(trigger, keyboard) {
    const closing = expanded?.trigger === trigger;
    collapseReleases();
    if (closing) return;
    const project = trigger.dataset.packProject;
    const card = trigger.closest(".pack-card");
    const panel = card.querySelector(".pack-release");
    const view = {project, trigger, panel, versions: []};
    expanded = view;
    trigger.setAttribute("aria-expanded", "true");
    panel.hidden = false;
    panel.textContent = bhPackHubText("Получаем версии…");
    panel.scrollIntoView({block: "nearest"});
    try {
      const data = await releases(project);
      if (!currentRelease(view)) return;
      const hit = catalog.page?.hits?.find(item => item.id === project);
      const item = {...hit, ...data, description: data.description || hit?.description};
      const copy = card.querySelector(".catalog-description");
      copy.textContent = description(item);
      localizeDescription(copy, item);
      if (!data.versions?.length) {
        panel.textContent = bhPackHubText("У этого модпака нет доступных выпусков .mrpack.");
        return;
      }
      panel.innerHTML = `<p class="pack-status" data-pack-install-status role="status"></p>${releaseList(data.versions)}`;
      view.versions = data.versions;
      panel.scrollTop = 0;
      updateReleaseSelection(project);
      if (keyboard && document.activeElement === trigger) panel.querySelector("button")?.focus({preventScroll: true});
    } catch (error) {
      if (currentRelease(view)) panel.textContent = error.message;
    } finally {
      if (currentRelease(view)) panel.scrollIntoView({block: "nearest"});
    }
  }

  function updateReleaseSelection(project) {
    if (expanded?.project !== project || !expanded.versions.length || !currentRelease(expanded)) return;
    const {panel} = expanded;
    const pending = releaseInstalls.get(project);
    for (const button of panel.querySelectorAll("[data-pack-version]")) {
      button.disabled = Boolean(pending);
      button.setAttribute("aria-busy", String(pending?.version === button.dataset.packVersion));
    }
    panel.querySelector("[data-pack-install-status]").textContent = pending
      ? pending.submitting ? bhPackHubText("Запускаем установку…") : bhPackHubText("Загружаем и проверяем модпак…")
      : "";
  }

  async function installRelease(target) {
    const view = expanded;
    if (!view || !currentRelease(view) || target.closest(".pack-release") !== view.panel) return;
    const {project, panel, versions} = view;
    const version = target.dataset.packVersion;
    if (!versions.some(row => row.id === version)) throw new Error(bhPackHubText("Выбери выпуск модпака ещё раз."));
    if (releaseInstalls.has(project)) return;
    const key = `${project}:${version}`;
    const isCurrent = () => currentRelease(view);
    const request = {version, submitting: false, accepted: false, token: ""};
    releaseInstalls.set(project, request);
    const feedback = panel.querySelector("[data-pack-install-status]");
    feedback.classList.remove("pack-error");
    updateReleaseSelection(project);
    let failure = null;
    window.DownloadProgressUI?.begin("pack-preview:" + key, (bhPackHubText("Загрузка сборки")), (bhPackHubText("Загружаем и проверяем модпак…")));
    try {
      const data = await act("packPreview", {project, version});
      request.token = data.token;
      if (!isCurrent()) return;
      request.submitting = true;
      updateReleaseSelection(project);
      // Required files, optional defaults and the safe name remain backend-owned.
      await runJob("packInstall", {token: data.token, name: data.name, allowWithoutSteam: true, discardOnFinish: true});
      request.accepted = true;
      if (isCurrent()) closeDialog();
    } catch (error) {
      failure = error;
      if (isCurrent()) notice(error.message, true);
    } finally {
      window.DownloadProgressUI?.end("pack-preview:" + key);
      // This token is deliberately separate from the manual-import preview:
      // closing a dialog during job acceptance must not discard its archive.
      if (request.token && !request.accepted) await act("packDiscard", {token: request.token}).catch(() => {});
      if (releaseInstalls.get(project) === request) releaseInstalls.delete(project);
      updateReleaseSelection(project);
      if (failure && isCurrent()) {
        feedback.textContent = failure.message;
        feedback.classList.add("pack-error");
      }
    }
  }

  function previewPack(data, {project = null, acceptedPairs = new Set()} = {}) {
    if (prepared && prepared.token !== data.token) discardPrepared();
    prepared = data;
    previewSteamAccepted = acceptedPairs;
    selectedProject = project;
    packModal((bhPackHubText("Установить модпак")), (bhPackHubHtml)`${button(`data-pack-back="${project ? "releases" : "catalog"}"`, project ? (bhPackHubText("К выпускам")) : (bhPackHubText("К каталогу")), "back", "pack-back")}<section class="pack-preview"><h3>${esc(data.title)}</h3><p>${esc(data.summary)}</p><div class="tags"><span class="pill">Minecraft ${esc(data.minecraft)}</span><span class="pill">${esc(loaders[data.loader] || data.loader)} ${esc(data.loaderVersion || "")}</span><span class="pill">${data.files} файлов</span><span class="pill">${fmt(data.downloadBytes)} загрузка</span></div>
      <label>Название новой сборки<input class="field" data-pack-name maxlength="48" autocomplete="off" spellcheck="false" value="${esc(data.name)}"></label>
      ${data.optional.length ? (bhPackHubHtml)`<h4>Необязательные компоненты</h4><div class="pack-optional">${data.optional.map(row => `<label><input type="checkbox" data-pack-optional value="${esc(row.path)}"><span>${esc(row.path)}</span><small>${fmt(row.size)}</small></label>`).join("")}</div>` : ""}
      ${data.unsupported ? (bhPackHubHtml)`<p class="note">${data.unsupported} файлов только для выделенного сервера будут пропущены.</p>` : ""}
      <p class="note">Текущие сборки останутся на месте. Файлы проверяются по размеру, SHA-1 и SHA-512.</p><div class="dialog-actions">${button("data-pack-install", (bhPackHubText("Установить отдельную сборку")), "download", "main")}</div></section>`, "preview");
  }

  document.addEventListener("submit", event => {
    const form = event.target;
    if (form.matches("[data-pack-publish]")) {
      event.preventDefault();
      if (!sharingEnabled()) return;
      if (form.classList.contains("is-checking") || form.classList.contains("is-published") || form.dataset.policyVerified !== "true") return;
      const data = new FormData(form);
      const name = data.get("name").trim();
      if (!name) {form.elements.name.focus(); return notice((bhPackHubText("Введи название сборки.")), true);}
      return void publicationAction(form, "communityPublish", {name, category: data.get("category"), includeConfigs: data.has("includeConfigs")});
    }
    if (!form.matches("[data-pack-search]")) return;
    event.preventDefault();
    catalog.q = new FormData(event.target).get("q") || "";
    searchCatalog();
  });
  document.addEventListener("change", event => {
    if (event.target.matches('.community-publish [name="includeConfigs"]')) {
      if (!sharingEnabled()) return;
      event.target.form.querySelector("#communityConfigHelp").hidden = !event.target.checked;
      return;
    }
    const filter = event.target.dataset.packFilter;
    if (filter) {
      catalog[filter] = event.target.value;
      catalog.q = document.querySelector("[data-pack-search] input")?.value || catalog.q;
      searchCatalog();
    }
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !expanded || !currentRelease(expanded)) return;
    event.preventDefault();
    collapseReleases(true);
  });
  document.addEventListener("click", async event => {
    const target = event.target.closest("button");
    if (!target || target.disabled) return;
    const d = target.dataset;
    if (!Object.keys(d).some(key => key.startsWith("pack"))) return;
    if (!sharingEnabled() && ["packShare", "packCopyId", "packCopyLink", "packWithdraw", "packPublicationRetry", "packPolicyRetry", "packCommunity", "packCommunityRetry", "packCommunityPage"].some(key => key in d)) return;
    try {
      if ("packGithub" in d) {
        stopSearch();
        catalog.github = !catalog.github;
        target.setAttribute("aria-pressed", String(catalog.github));
        const field = target.form.elements.q;
        catalog.q = field.value;
        field.placeholder = packSearchLabel();
        field.setAttribute("aria-label", field.placeholder);
        catalog.page = community.page = null;
        catalog.error = community.error = "";
        for (const host of target.closest(".pack-hub").querySelectorAll(".community-results, .community-page-host")) {
          host.hidden = catalog.github;
          host.replaceChildren();
        }
        return searchCatalog();
      }
      if (d.packShare) return showPublish(d.packShare);
      if ("packCopyId" in d) {
        const input = target.closest(".community-id").querySelector("input");
        input.value = input.dataset.publicationId || input.value;
        input.focus(); input.select();
        try {await navigator.clipboard.writeText(input.value); notice((bhPackHubText("ID сборки скопирован.")));}
        catch {notice((bhPackHubText("ID выделен. Нажми Ctrl+C, чтобы скопировать.")));}
        return;
      }
      if (d.packCopyLink) {
        const input = target.closest(".community-receipt").querySelector(".community-id input");
        input.value = d.packCopyLink;
        input.focus(); input.select();
        try {await navigator.clipboard.writeText(input.value); notice((bhPackHubText("Ссылка на сборку скопирована.")));}
        catch {notice((bhPackHubText("Ссылка выделена. Нажми Ctrl+C, чтобы скопировать.")));}
        return;
      }
      if (d.packWithdraw) return await publicationAction(target.closest("form"), "communityUnpublish", {build: d.packWithdraw});
      if ("packPublicationRetry" in d) return await readPublications(target.closest("form"));
      if ("packPolicyRetry" in d) return await readPublicationCapabilities(target.closest("form"));
      if (d.packCommunity) {
        const item = community.page?.hits.find(hit => hit.id === d.packCommunity);
        if (!item || communityDownloads.has(item.id)) return;
        communityDownloads.add(item.id);
        selectedCommunity = item.id;
        selectedProject = null;
        rememberCatalog();
        const host = target.closest(".pack-dialog");
        target.disabled = true;
        target.setAttribute("aria-busy", "true");
        try {
          const confirmation = await confirmSteamCompatibility({version: item.minecraft, loader: item.loader}, {isCurrent: () => host?.isConnected && document.querySelector("#dialog").open});
          if (!confirmation) return;
          await runJob("communityInstall", {build: item.id, allowWithoutSteam: confirmation.allowWithoutSteam});
          if (host?.isConnected) closeDialog();
        } finally {
          communityDownloads.delete(item.id);
          const current = document.querySelector(`[data-pack-community="${CSS.escape(item.id)}"]`);
          if (current) { current.disabled = false; current.removeAttribute("aria-busy"); }
        }
        return;
      }
      if ("packCommunityRetry" in d) return await searchCommunity(community.page?.offset || 0);
      if (d.packCommunityPage) {
        const page = community.page;
        if (page) await searchCommunity(Math.max(0, page.offset + (d.packCommunityPage === "next" ? page.limit : -page.limit)));
        document.querySelector(".community-results")?.scrollIntoView({block: "start"});
        return;
      }
      if (d.packBack === "catalog") return openCatalog({focusProject: selectedProject, focusCommunity: selectedCommunity});
      if (d.packBack === "releases") {
        openCatalog({focusProject: selectedProject});
        const trigger = document.activeElement;
        if (trigger?.dataset.packProject === selectedProject) await toggleReleases(trigger, true);
        return;
      }
      if (d.packPage) {
        await search(Math.max(0, catalog.offset + (d.packPage === "next" ? 1 : -1) * (catalog.page?.limit || 12)));
        document.querySelector(".pack-modrinth")?.scrollIntoView({block: "start"});
        return;
      }
      if (d.packProject) return await toggleReleases(target, event.detail === 0);
      if (d.packVersion) return await installRelease(target);
      if ("packInstall" in d) {
        const current = prepared;
        if (!current) return;
        const host = target.closest(".pack-preview");
        const isCurrent = () => prepared === current && host?.isConnected && document.querySelector("#dialog").open;
        target.disabled = true;
        const confirmation = await confirmSteamCompatibility({version: current.minecraft, loader: current.loader}, {report: current.steam, acceptedPairs: previewSteamAccepted, isCurrent});
        if (!confirmation) return;
        const data = {token: current.token, name: host.querySelector("[data-pack-name]").value, optional: [...host.querySelectorAll("[data-pack-optional]:checked")].map(input => input.value), allowWithoutSteam: confirmation.allowWithoutSteam};
        await runJob("packInstall", data);
        prepared = null;
        previewSteamAccepted = new Set();
        closeDialog();
        return;
      }
    } catch (error) {notice(error.message, true);}
    finally {
      if (target.isConnected && !(d.packWithdraw && target.closest("form")?.getAttribute("aria-busy") === "true")) target.disabled = false;
    }
  });

  document.querySelector("#dialog").addEventListener("close", () => {
    // A native dialog's queued close event can arrive after another modal opens.
    if (document.querySelector("#dialog").open) return;
    rememberCatalog();
    stopSearch();
    collapseReleases();
    discardPrepared();
    if (catalogOpen) {
      catalogOpen = false;
      const target = returnFocus?.isConnected ? returnFocus : document.querySelector('[data-act="packCatalog"]');
      target?.focus({preventScroll: true});
      returnFocus = null;
    }
  });

  window.PackHubUI = {
    render: renderPacks,
    openCatalog, warmPage, description, localizeDescription,
    isPublished(id) {return sharingEnabled() && (publicationCache.get(id)?.publications || []).some(row =>
      !row.statusUnverified && (!row.expiresAt || row.expiresAt * 1000 > Date.now()));},
    refreshShareButtons,
    observeJob,
    mount() {
      refreshShareButtons();
      loadArt();
      if (!document.querySelector(".pack-hub")) return;
      if (!catalog.page && !catalog.busy && !catalog.error) search();
      if (showCommunity() && community.needsSearch && !community.busy && !community.error) searchCommunity();
    },
    preview: previewPack,
    async dispatch(action) {
      if (action === "packCatalog") {openCatalog(); return true;}
      return false;
    },
  };

})();
