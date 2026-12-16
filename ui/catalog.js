"use strict";
// Translate only these source literals; interpolated/user values stay unchanged.
function bhCatalogText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhCatalogHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}


// Presentation only. Never reuse installation decisions, remote files or consent.
// Session-only keys include the actual build, installed content and every filter.
const browsePages = new Map();
function readBrowsePage(key, fetchPage, signal) {
  const prior = browsePages.get(key);
  if (prior && prior.until > Date.now() && !prior.signal?.aborted) return prior.promise;
  if (browsePages.size >= 24) browsePages.delete(browsePages.keys().next().value);
  const entry = {until: Date.now() + 30000, signal};
  function expire() {
    if (browsePages.get(key) === entry) browsePages.delete(key);
  }
  entry.promise = fetchPage().then(data => {
    if (!Array.isArray(data?.hits) || data.partial || data.primaryUnavailable || signal?.aborted) expire();
    else {
      entry.signal = null;
      entry.until = Date.now() + 90000;
    }
    return data;
  }, error => { expire(); throw error; });
  browsePages.set(key, entry);
  return entry.promise;
}
function addonPage(profile, category, query, signal) {
  const files = state.contents?.[category] || [];
  const key = JSON.stringify([String(query), profile.version, profile.loader, document.documentElement.lang,
    files.map(file => [file.name, file.size, file.modified, file.enabled, file.sha256])]);
  return readBrowsePage(key, () => api("/api/catalog/search?" + query, {signal}), signal);
}
let warmBrowseTimer;
function prepareBrowsePage() {
  clearTimeout(warmBrowseTimer);
  const button = document.querySelector('#view [data-act="openCatalog"], #view [data-act="packCatalog"]');
  if (!button || button.disabled) return;
  const start = () => {
    if (!button.isConnected || document.querySelector("#dialog")?.open || state.job?.busy) return;
    if (button.dataset.act === "packCatalog") {
      window.PackHubUI?.warmPage?.();
      return;
    }
    const p = active(), category = kind;
    if (!p || p.loader === "bta" || (category === "mods" && p.loader === "vanilla") ||
        !["mods", "shaderpacks", "resourcepacks"].includes(category)) return;
    const preset = catalogPreferences.get(p.id + "/" + category)?.preset || {filters: "{}"};
    const query = new URLSearchParams({id:p.id, kind:category, q:"", offset:0, ...preset, source:"all"});
    addonPage(p, category, query).catch(() => {});
  };
  // Start the active tab immediately on mount. Do not fetch every category or
  // issue any requests on the home, profile, friends and error screens.
  button.addEventListener("pointerenter", start, {once:true});
  button.addEventListener("focus", start, {once:true});
  warmBrowseTimer = setTimeout(start, 0);
}

function openModrinth(profile, category) {
  const dialog = $("#dialog");
  const [categoryLabel, categoryIcon] = kinds[category];
  const itemLabel = {
    mods: (bhCatalogText("Мод")),
    shaderpacks: (bhCatalogText("Шейдер")),
    resourcepacks: (bhCatalogText("Ресурс-пак")),
  }[category];
  modal(
    (bhCatalogText("Каталог дополнений")),
    (bhCatalogHtml)`
    <section class="catalog" data-catalog-view="browse" aria-label="Каталог дополнений">
      <p class="catalog-context"></p>
      <div class="catalog-output">
        <div class="catalog-browse">
          <form class="catalog-search" role="search">
            <input type="search" class="field" maxlength="120" aria-label="Поиск дополнений" autofocus>
            <button class="btn" type="submit">${ic("search")}Найти</button>
            <button type="button" class="btn catalog-github" data-catalog-github aria-pressed="false" dir="ltr">GitHub</button>
            <button type="button" class="btn" data-catalog-filters aria-expanded="false" aria-controls="catalogFilterPanel">Фильтры</button>
          </form>
          <div class="catalog-pages"></div>
          <div class="catalog-pager" hidden>
            <button type="button" class="btn" data-page="previous">Назад</button>
            <span aria-live="polite"></span>
            <button type="button" class="btn" data-page="next">Далее</button>
          </div>
        </div>
        <section id="catalogFilterPanel" class="catalog-filter-panel" aria-label="Фильтры" hidden></section>
      </div>
      <div class="catalog-feedback"><span role="status"></span>
        <button type="button" class="linkbtn" data-catalog-retry hidden>Повторить</button>
      </div>
    </section>`,
  );
  const catalog = dialog.querySelector(".catalog");
  const find = (selector) => catalog.querySelector(selector);
  const browse = find(".catalog-browse");
  const input = find("input");
  const pages = find(".catalog-pages");
  const pager = find(".catalog-pager");
  const output = find(".catalog-output");
  const status = find("[role=status]");
  const retry = find("[data-catalog-retry]");
  const headerActions = dialog.querySelector("#dialogHeaderActions");
  const cart = new Map();
  const installSelected = document.createElement("button");
  installSelected.type = "button";
  installSelected.className = "btn main";
  installSelected.dataset.installSelection = "";
  installSelected.setAttribute("aria-live", "polite");
  installSelected.setAttribute("aria-atomic", "true");
  const releases = new Map();
  const versionRequests = new AbortController();
  let expanded = null, submitting = false, upcoming = null;
  find(".catalog-context").textContent = [
    profile.name,
    loaders[profile.loader],
    profile.version,
    categoryLabel,
  ].join("  ·  ");
  find(".catalog-context").title = find(".catalog-context").textContent;
  input.placeholder = {
    mods: (bhCatalogText("Найти мод")),
    shaderpacks: (bhCatalogText("Найти шейдер")),
    resourcepacks: (bhCatalogText("Найти ресурс-пак")),
  }[category];
  input.focus();
  const number = ({format: value => (globalThis.BlockHarborI18n ? globalThis.BlockHarborI18n.number(value) : new Intl.NumberFormat("ru-RU").format(value))});
  const history = new Map();
  let source = "all",
    page = null,
    targetPage = null,
    controller = null,
    retryAction = null;
  let debounce;
  const filters = setupCatalogFilters(
    catalog,
    profile,
    category,
    () => {
      cancel();
      clearStatus();
      updatePager();
    },
    () => search(),
  );

  function clearStatus() {
    status.classList.remove("catalog-error");
    status.textContent = "";
    retry.hidden = true;
    retryAction = null;
  }
  function cancel() {
    clearTimeout(debounce);
    collapseVersions();
    controller?.abort();
    controller = null;
    targetPage = null;
    output.removeAttribute("aria-busy");
  }
  whenDialogClosed(dialog, catalog, () => {
    cancel();
    versionRequests.abort();
    upcoming?.controller.abort();
    dialog.removeEventListener("click", onCatalogClick);
    // A queued close must not clear the header of another dialog.
    if (installSelected.parentElement === headerActions) {
      installSelected.remove();
      headerActions.hidden = true;
    }
  });

  async function request(params, repeat) {
    const current = new AbortController();
    controller = current;
    output.setAttribute("aria-busy", "true");
    clearStatus();
    const active = () =>
      controller === current && dialog.open && catalog.isConnected;
    try {
      const query = new URLSearchParams({
        id: profile.id,
        kind: category,
        ...params,
      });
      const data = await addonPage(profile, category, query, current.signal);
      if (active()) {
        clearStatus();
        return data;
      }
    } catch (error) {
      if (active()) {
        status.classList.add("catalog-error");
        status.textContent = error.message;
        retryAction = repeat;
        retry.hidden = false;
      }
    } finally {
      if (controller === current) {
        controller = null;
        targetPage = null;
        output.removeAttribute("aria-busy");
        updatePager();
      }
    }
  }

  function icon(item) {
    return `<span class="catalog-icon" role="img" aria-label="${itemLabel}" data-image="${esc(item.icon || "")}">${ic(categoryIcon)}</span>`;
  }
  function loadIcons(root) {
    for (const slot of root.querySelectorAll(".catalog-icon")) {
      const src = slot.dataset.image;
      if (!src.startsWith("https://cdn.modrinth.com/")) continue;
      const img = new Image();
      img.alt = "";
      img.loading = "lazy";
      img.width = 76;
      img.height = 76;
      img.decoding = "async";
      img.crossOrigin = "anonymous";
      img.referrerPolicy = "no-referrer";
      img.addEventListener(
        "load",
        () => {
          slot.dataset.loaded = "";
        },
        { once: true },
      );
      img.addEventListener(
        "error",
        () => {
          img.remove();
        },
        { once: true },
      );
      slot.append(img);
      img.src = src;
    }
  }
  function makePage(query, data, preset) {
    // Several sources may report the same canonical project. Preserve the first
    // trusted result and its source; a card must never appear twice on one page.
    const projectIds = new Set();
    data = {...data, hits: data.hits.filter(item => !projectIds.has(item.id) && projectIds.add(item.id))
      .map(item => ({...item}))};
    const list = document.createElement("ul");
    list.className = "catalog-results";
    list.setAttribute("aria-label", categoryLabel);
    list.innerHTML = data.hits.map((item, index) => {
      const description = globalThis.PackHubUI?.description?.(item, category) || item.description || "";
      const id = esc(item.id), name = esc(item.title);
      return (bhCatalogHtml)`
      <li class="catalog-choice" data-installed="${Boolean(item.installed)}">
        <div class="catalog-result" data-project="${id}">
          ${icon(item)}
          <div class="catalog-copy"><strong dir="auto">${name}</strong>
            <span class="catalog-description" dir="auto">${esc(description)}</span>
            <small>${bhCatalogText("Скачиваний")} ${number.format(item.downloads || 0)}</small>
          </div>
        </div>
        <div class="catalog-row-actions">
          <span class="catalog-installed" ${item.installed ? "" : "hidden"}>${ic("check")}Установлено</span>
          <div class="catalog-split" ${item.installed ? "hidden" : ""}>
            <button type="button" class="btn main" data-install-project="${id}" aria-label="${bhCatalogText("Установить")} ${name}">${bhCatalogText("Установить")}</button>
            <button type="button" class="btn main" data-versions="${id}" aria-controls="catalogReleases${index}" aria-expanded="false" title="${bhCatalogText("Выбрать выпуск")}" aria-label="${bhCatalogText("Выбрать выпуск")} · ${name}">${ic("down")}</button>
          </div>
          <button type="button" class="btn catalog-mark" data-mark="${id}" aria-pressed="false" ${item.installed ? "hidden disabled" : ""}>${ic("plus")}</button>
        </div>
        <div class="catalog-versions" id="catalogReleases${index}" hidden></div>
      </li>`;
    }).join("") ||
      (data.totalIsEstimate && data.offset + data.limit < data.total
        ? (bhCatalogText('<li class="empty">На этой странице нет дополнений с подтверждённой совместимостью. Проверь следующую страницу или измени фильтры.</li>'))
        : (bhCatalogText('<li class="empty">Дополнений с подтверждённой совместимостью не найдено. Измени запрос или фильтры.</li>')));
    loadIcons(list);
    list.addEventListener("scroll", () => {
      if (list.scrollTop > 0 && list.scrollTop + list.clientHeight * 2 >= list.scrollHeight) prefetchNext();
    }, {passive:true});
    return { query, data, preset, list, scroll: 0, until: Date.now() + 90000 };
  }
  function updatePager() {
    if (!page) return;
    const { offset, limit, hits, total } = page.data;
    const cursor =
      targetPage?.query === page.query && targetPage.preset === page.preset
        ? targetPage.offset
        : offset;
    pager.hidden = false;
    pager.querySelector("[data-page=previous]").disabled = cursor === 0;
    pager.querySelector("[data-page=next]").disabled = cursor + limit >= total;
    pager
      .querySelector("[data-page=previous]")
      .setAttribute("aria-disabled", String(cursor === 0));
    pager
      .querySelector("[data-page=next]")
      .setAttribute("aria-disabled", String(cursor + limit >= total));
    const estimated = page.data.totalIsEstimate && total > 0;
    const range = (bhCatalogHtml)`Страница ${number.format(Math.floor(offset / limit) + 1)} из ${number.format(Math.max(1, Math.ceil(total / limit)))} · Найдено: ${estimated ? "≈" : ""}${number.format(total)}`;
    const count = pager.querySelector("span");
    count.title = estimated ? (bhCatalogHtml)`Предварительное количество результатов. На этой странице подтверждено: ${number.format(hits.length)}.` : "";
    if (count.textContent !== range) count.textContent = range;
  }
  async function localizePage(entry) {
    // Translation is local and optional. Process one row at a time, yielding
    // on every result so a search or navigation can stop the queue immediately.
    const translate = globalThis.PackHubUI?.localizeDescription;
    if (!translate || !globalThis.Translator?.availability) return;
    const elements = entry.list.querySelectorAll(".catalog-description");
    for (const [index, item] of entry.data.hits.entries()) {
      if (page !== entry || !dialog.open || !entry.list.isConnected) break;
      await translate(elements[index], item);
    }
  }
  function showPage(entry, navigationButton) {
    const focusWasInList =
      page !== entry && page?.list.contains(document.activeElement);
    if (page !== entry) {
      if (page) page.scroll = page.list.scrollTop;
      page = entry;
      pages.replaceChildren(page.list);
      page.list.scrollTop = page.scroll;
      localizePage(entry).catch(() => {});
    }
    for (const item of entry.data.hits) if (item.installed) cart.delete(item.id);
    renderCartControls();
    updatePager();
    if (focusWasInList) {
      (navigationButton && !pager.hidden ? navigationButton : input).focus({
        preventScroll: true,
      });
    }
  }
  function prefetchNext() {
    if (!page || controller || upcoming || browse.hidden || !catalog.isConnected || !dialog.open ||
        input.value.trim() !== page.query || state.job?.busy) return;
    const {offset, limit, total} = page.data;
    const next = offset + limit;
    if (!(limit > 0 && next < total)) return;
    const params = new URLSearchParams({id:profile.id, kind:category, q:page.query, offset:next,
      ...page.preset, source});
    const pending = {controller:new AbortController(), key:String(params)};
    upcoming = pending;
    addonPage(profile, category, params, pending.controller.signal).catch(() => {}).finally(() => {
      if (upcoming === pending) upcoming = null;
    });
  }
  const nextButton = pager.querySelector("[data-page=next]");
  nextButton.addEventListener("pointerenter", prefetchNext);
  nextButton.addEventListener("focus", prefetchNext);
  async function search(
    query = input.value.trim(),
    offset = 0,
    navigationButton = null,
    preset = filters.read(),
  ) {
    cancel();
    clearStatus();
    const params = { q: query, offset, ...preset, source };
    if (upcoming && upcoming.key !== String(new URLSearchParams({id:profile.id, kind:category, ...params}))) {
      upcoming.controller.abort();
      upcoming = null;
    }
    const key = JSON.stringify([query, offset, preset.filters, preset.sort, source]);
    if (history.get(key)?.until > Date.now()) {
      showPage(history.get(key), navigationButton);
      return;
    }
    targetPage = { query, offset, preset };
    updatePager();
    const data = await request(
      params,
      () => search(query, offset, navigationButton, preset),
    );
    if (!data) return;
    const entry = makePage(query, data, preset);
    // Keep previously visited lists (including decoded icons and scroll position) in this dialog.
    if (history.size >= 20) history.delete(history.keys().next().value);
    if (!data.partial && !data.primaryUnavailable) history.set(key, entry);
    showPage(entry, navigationButton);
  }

  function collapseVersions() {
    if (!expanded) return;
    expanded.panel.hidden = true;
    expanded.panel.replaceChildren();
    expanded.button.setAttribute("aria-expanded", "false");
    expanded = null;
  }
  function versionsFor(item) {
    if (item.versionsComplete && item.versions?.length) return Promise.resolve(item.versions);
    const key = JSON.stringify([item.id, item.source]);
    const prior = releases.get(key);
    if (prior?.until > Date.now()) return prior.promise;
    if (releases.size >= 24) releases.delete(releases.keys().next().value);
    const query = new URLSearchParams({id:profile.id, kind:category, project:item.id, source:item.source || "all"});
    const record = {until: Date.now() + 60000};
    record.promise = api("/api/catalog/versions?" + query, {signal:versionRequests.signal})
      .then(data => data.versions || [])
      .catch(error => {
        if (releases.get(key) === record) releases.delete(key);
        throw error;
      });
    releases.set(key, record);
    return record.promise;
  }
  function showReleases(panel, item, versions) {
    const labels = {release:bhCatalogText("Релиз"),beta:bhCatalogText("Бета"),alpha:bhCatalogText("Альфа")};
    const existing = new Set([...panel.querySelectorAll("[data-install-project]")].map(b => b.dataset.version));
    if (!existing.size) panel.replaceChildren();
    const rows = versions.filter(v => !existing.has(v.id));
    if (!rows.length) return;
    panel.insertAdjacentHTML("beforeend", rows.map(v => {
      const name = esc(v.name || v.number || v.id);
      const info = [v.name && v.number && !v.name.includes(v.number) ? v.number : "",
        labels[v.type], v.size ? fmt(v.size) : ""].filter(Boolean).join(" · ");
      return `<div class="catalog-release">
        <div class="catalog-version"><strong dir="auto">${name}</strong><small>${esc(info)}</small></div>
        <button type="button" class="btn catalog-install-release" data-install-project="${esc(item.id)}" data-version="${esc(v.id)}"
          aria-label="${bhCatalogText("Установить")} · ${name}">${bhCatalogText("Установить")}</button>
        <button type="button" class="btn catalog-mark" data-mark-version="${esc(item.id)}" data-version="${esc(v.id)}">${ic("plus")}</button>
      </div>`;
    }).join(""));
    renderCartControls();
  }
  async function toggleVersions(item, button, focus) {
    const active = expanded?.button === button;
    collapseVersions();
    if (active || item.installed) return;
    const panel = button.closest(".catalog-choice").querySelector(".catalog-versions");
    const opened = {button, panel};
    expanded = opened;
    button.setAttribute("aria-expanded", "true");
    panel.hidden = false;
    panel.textContent = bhCatalogText("Загружаем совместимые версии…");
    const current = () => expanded === opened && panel.isConnected && dialog.open;
    // Search already verified the first releases. Render these immediately,
    // appending the remaining ones without replacing focused controls.
    const preview = !item.versionsComplete && item.versions?.length;
    if (preview) {
      showReleases(panel, item, item.versions);
      panel.scrollIntoView({block:"nearest"});
      if (focus) panel.querySelector("button")?.focus({preventScroll:true});
    }
    try {
      const versions = await versionsFor(item);
      if (!current()) return;
      if (versions.some(v => v.installed)) {
        // A release can be installed from another window between discovery and selection.
        item.installed = true;
        cart.delete(item.id);
        history.clear();
        browsePages.clear();
        collapseVersions();
        renderCartControls();
        return;
      }
      if (!versions.length) {
        panel.textContent = bhCatalogText("У проекта нет доступных файлов для этой версии игры и загрузчика.");
        return;
      }
      showReleases(panel, item, versions);
      if (focus && document.activeElement === button) panel.querySelector("button")?.focus({preventScroll:true});
    } catch (error) {
      if (current()) {
        if (preview) panel.append(document.createTextNode(error.message));
        else panel.textContent = error.message;
      }
    } finally {
      if (current() && !preview) panel.scrollIntoView({block:"nearest"});
    }
  }
  function renderCartControls() {
    if (!dialog.open || !catalog.isConnected) return;
    if (cart.size) {
      const text = bhCatalogText("Установить выбранное") + " (" + number.format(cart.size) + ")";
      if (installSelected.textContent !== text) installSelected.textContent = text;
      if (!installSelected.isConnected) headerActions.append(installSelected);
      installSelected.disabled = submitting;
    } else installSelected.remove();
    headerActions.hidden = !cart.size;
    for (const button of pages.querySelectorAll("[data-mark]")) {
      const item = page?.data.hits.find(row => row.id === button.dataset.mark);
      const installed = Boolean(item?.installed);
      const selected = !installed && cart.has(button.dataset.mark);
      button.hidden = installed;
      button.disabled = installed;
      const label = selected ? bhCatalogText("Убрать из выбранного") : bhCatalogText("Добавить в выбранное");
      button.title = label;
      button.setAttribute("aria-label", label + " · " + (item?.title || ""));
      button.setAttribute("aria-pressed", String(selected));
      button.innerHTML = ic(selected ? "check" : "plus");
      const row = button.closest(".catalog-choice");
      row.dataset.installed = String(installed);
      row.querySelector(".catalog-installed").hidden = !installed;
      row.querySelector(".catalog-split").hidden = installed;
    }
    for (const button of pages.querySelectorAll("[data-mark-version]")) {
      const selected = cart.get(button.dataset.markVersion)?.version === button.dataset.version;
      button.setAttribute("aria-pressed", String(selected));
      const label = selected ? bhCatalogText("Убрать из выбранного") : bhCatalogText("Добавить в выбранное");
      button.setAttribute("aria-label", label + " · " + button.closest(".catalog-release").querySelector(".catalog-version strong").textContent);
      button.innerHTML = ic(selected ? "check" : "plus");
    }
  }
  function selection(item, version = null) {
    // An automatic choice stays unpinned so the resolver may fall back to a
    // different compatible release. An explicit choice is always authoritative.
    return {project:item.id, kind:category, version, source:item.source || "all", title:item.title};
  }
  function toggleSelection(item, version) {
    if (item.installed) return;
    if (cart.has(item.id) && (!version || cart.get(item.id).version === version)) {
      cart.delete(item.id);
    } else if (!cart.has(item.id) && cart.size >= 32) {
      notice(bhCatalogText("За один раз можно выбрать до 32 дополнений."), true);
    } else cart.set(item.id, selection(item, version));
    renderCartControls();
  }
  async function install(list, single = false) {
    if (submitting || !list.length) return;
    submitting = true;
    const controls = [installSelected, ...catalog.querySelectorAll("button:enabled")];
    controls.forEach(button => button.disabled = true);
    try {
      const items = list.map(({title, ...item}) => item);
      await runJob("installModrinth", {id:profile.id, ...(single ? items[0] : {items})}, {origin:catalog});
      browsePages.clear();
    } catch (error) {
      notice(error.message, true);
    } finally {
      submitting = false;
      controls.forEach(button => button.disabled = false);
      if (catalog.isConnected) updatePager();
    }
  }
  find("form").addEventListener("submit", (e) => {
    e.preventDefault();
    search();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    e.preventDefault();
    closeDialog();
  });
  input.addEventListener("input", () => {
    cancel();
    clearStatus();
    updatePager();
    debounce = setTimeout(() => search(), 145);
  });
  catalog.addEventListener("keydown", event => {
    if (event.key === "Escape" && expanded) {
      event.preventDefault();
      event.stopPropagation();
      expanded.button.focus({preventScroll:true});
      collapseVersions();
    }
  });
  async function onCatalogClick(e) {
    if (!dialog.open || !catalog.isConnected || submitting) return;
    const el = e.target.closest("button");
    if (!el || el.disabled || el.getAttribute("aria-disabled") === "true") return;
    if (el === installSelected) {
      await install([...cart.values()]);
      return;
    }
    if (!catalog.contains(el)) return;
    if ("catalogGithub" in el.dataset) {
      source = source === "all" ? "github" : "all";
      el.setAttribute("aria-pressed", String(source === "github"));
      // Keep the cart, but never leave another source's cards on a failed search.
      if (page) page.scroll = page.list.scrollTop;
      page = null;
      pages.replaceChildren();
      pager.hidden = true;
      await search();
      return;
    }
    const projectId = el.dataset.installProject || el.dataset.mark || el.dataset.markVersion || el.dataset.versions;
    if (projectId) {
      const item = page?.data.hits.find(hit => hit.id === projectId);
      if (!item || item.installed) return;
      if (el.dataset.versions) await toggleVersions(item, el, e.detail === 0);
      else if (el.dataset.installProject) await install([selection(item, el.dataset.version)], true);
      else toggleSelection(item, el.dataset.version);
      return;
    }
    if (el.dataset.page) {
      filters.restore(page.preset);
      const cursor =
        targetPage?.query === page.query && targetPage.preset === page.preset
          ? targetPage.offset
          : page.data.offset;
      input.value = page.query;
      const step =
        el.dataset.page === "next" ? page.data.limit : -page.data.limit;
      await search(page.query, Math.max(0, cursor + step), el);
    } else if (el.hasAttribute("data-catalog-retry") && retryAction) {
      const repeat = retryAction;
      input.focus({ preventScroll: true });
      await repeat();
    }
  }
  dialog.addEventListener("click", onCatalogClick);
  if (category === "mods" && profile.loader === "vanilla") {
    find("form").hidden = true;
    pages.textContent =
      (bhCatalogText("Для установки модов выбери сборку с загрузчиком, например Fabric или Forge. Ресурс-паки можно установить и в Vanilla."));
    $("#dialogClose").focus();
  } else search();
}
