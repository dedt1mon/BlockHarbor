// Translate only these source literals; interpolated/user values stay unchanged.
function bhExperienceText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhExperienceHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}
/* Local preferences, diagnostics, skins and screenshots. */
(() => {
  let buildQuery = "", onlyFavorites = false;
  let report = "";
  let diagnosticSession = null;
  const galleries = new Map();
  const wardrobeDeletes = new Set();
  const buildErrorViews = new WeakMap();
  const buildErrorActions = new Map();
  let galleryRequest = 0;
  let notificationRequest = 0;
  let notificationObservation = 0;
  let latestNotificationId = null, arrivalTimer = null;
  const arrivals = [];
  const colorModels = new Map();
  let colorPopover = null, colorDrag = null;
  let appearanceDraft = null, appearanceSaver = null;
  let appearanceSaveStatus = {state: "saved"};
  const query = (action, p = {}) => api("/api/feature?" + new URLSearchParams({action, ...p}));
  const date = (v) => v ? new Date(v * 1000).toLocaleString(globalThis.BlockHarborI18n?.locale || "ru-RU", {dateStyle:"short",timeStyle:"short"}) : "—";
  const media = (digest) => /^[a-f0-9]{64}$/.test(digest || "") ? "/api/media/" + digest + ".png" : "";
  const expButton = (action, text, icon = "settings", extra = "") => `<button type="button" class="btn" data-experience="${action}" ${extra}>${ic(icon)}${text}</button>`;
  function currentPreferences() {
    return {...(state.experience?.preferences || {}), ...appearanceDraft};
  }
  let fontList = null, fontRequest = null, fontListUntil = 0;
  function fontFamily(name) {
    return typeof name === "string" && name.length <= 128 && !/["\\<>;{}\p{C}]/u.test(name) ? name : "";
  }
  function fontOptions(p) {
    const selected = fontFamily(p.fontFamily);
    const names = fontList ?? (selected ? [selected] : []);
    return '<option value="">' + esc(bhExperienceText("По умолчанию")) + '</option>' +
      names.map(name => '<option' + (name === selected ? ' selected' : '') + '>' + esc(name) + '</option>').join("");
  }
  async function loadFonts() {
    const select = $("#uiFont");
    if (!select || Date.now() < fontListUntil) return;
    // Keep the last choice usable while a local enumeration is in flight.
    if (!fontRequest) fontRequest = query("experienceFonts").then(data => {
      if (Array.isArray(data?.families) && data.families.length) {
        fontList = data.families.filter(name => fontFamily(name));
        fontListUntil = Date.now() + 60000;
      }
    }).finally(() => { fontRequest = null; });
    try {
      await fontRequest;
      if (select.isConnected && fontList) select.innerHTML = fontOptions(currentPreferences());
    } catch { /* Leave the current family and the default available offline. */ }
  }
  const seasons = () => state?.buildProfile === "development" ? window.HarborSeasons : null;
  function redrawSeason() {
    const result = preferences();
    syncDetails(result.details, currentPreferences().detailColors);
  }
  function preferences() {
    const p = currentPreferences();
    const preview = seasons();
    const resolved = window.AppearanceColors.apply(preview ? preview.palette(p) : p);
    preview?.sync(p.season, redrawSeason);
    const family = fontFamily(p.fontFamily);
    document.documentElement.style.fontFamily = family ? JSON.stringify(family) + ", var(--interface-fonts)" : "";
    document.documentElement.style.fontSize = (15 * (p.scale || 100) / 100) + "px";
    return resolved;
  }
  function showAppearanceSaveStatus() {
    const el = document.querySelector("[data-appearance-save-status]");
    if (!el) return;
    const status = appearanceSaveStatus.state;
    el.dataset.saveState = status;
    el.hidden = status !== "error";
    el.textContent = status === "error" ? (bhExperienceText("Сохранение оформления не подтверждено. Повтори сохранение.")) : "";
    const retry = document.querySelector('[data-experience="retryPreferences"]');
    if (retry) retry.hidden = status !== "error";
  }
  function appearanceQueue() {
    if (!appearanceSaver) {
      const session = window.crypto?.randomUUID?.()
        || Date.now().toString(16).padStart(12, "0") + Math.random().toString(16).slice(2, 22).padEnd(20, "0");
      appearanceSaver = window.AppearanceColors.createAutoSave({
        async save(value, {revision}) {
          const controller = new AbortController();
          const timeout = setTimeout(() => controller.abort(), 8000);
          try {
            return await api("/api/action", {method: "POST", headers: {"Content-Type": "application/json"},
              body: JSON.stringify({action: "experiencePreferences", ...value, appearanceSession: session, appearanceRevision: revision}),
              keepalive: true, signal: controller.signal});
          } finally { clearTimeout(timeout); }
        },
        onStatus(status) {
          appearanceSaveStatus = status;
          showAppearanceSaveStatus();
        },
      });
    }
    return appearanceSaver;
  }
  function changeAppearance(value, immediate = false) {
    appearanceDraft = {...appearanceDraft, ...value};
    // Keep the preview through navigation and delayed /api/state snapshots.
    // Acknowledgements never replace a newer local edit with an older one.
    if (state.experience) state.experience.preferences = currentPreferences();
    const resolved = preferences(), p = currentPreferences();
    syncDetails(resolved.details, p.detailColors);
    // Saving a detail alone must not pin a migrated theme's automatic panel
    // and text colors. Include any earlier edits still waiting in this queue.
    // The API still requires this flag. Only the OS motion preference now affects animations.
    appearanceQueue().queue({...appearanceDraft, scale: p.scale || 100, reducedMotion: false});
    if (immediate) return appearanceQueue().flush();
  }
  async function flushPreferences() {
    if (!appearanceSaver) return;
    let timeout;
    try {
      await Promise.race([appearanceSaver.flush(), new Promise((_, reject) => {
        timeout = setTimeout(() => reject(Error((bhExperienceText("Сохранение оформления не подтверждено. Проверь подключение и повтори закрытие.")))), 5000);
      })]);
      if (appearanceSaveStatus.state !== "saved") throw Error((bhExperienceText("Сохранение оформления не подтверждено. Повтори сохранение перед закрытием.")));
    } catch (error) {
      appearanceSaveStatus = {...appearanceSaveStatus, state: "error", error};
      showAppearanceSaveStatus();
      throw error;
    } finally { clearTimeout(timeout); }
  }
  function clearArrival() {
    if (arrivalTimer !== null) clearTimeout(arrivalTimer);
    arrivalTimer = null;
    arrivals.length = 0;
    const pill = document.querySelector("#notificationArrival");
    if (pill) { pill.hidden = true; pill.classList.remove("is-leaving"); }
  }
  function showArrival() {
    const pill = document.querySelector("#notificationArrival"), bell = document.querySelector(".notification-bell");
    if (!pill || !bell || arrivalTimer !== null || !arrivals.length) return;
    const item = arrivals.shift();
    pill.textContent = item.message;
    pill.dataset.level = item.level;
    pill.classList.remove("is-leaving");
    const bellBounds = bell.getBoundingClientRect();
    const availableWidth = document.documentElement.dir === "rtl" ? innerWidth - bellBounds.right - 14 : bellBounds.left - 14;
    pill.style.maxWidth = Math.max(110, Math.min(360, availableWidth)) + "px";
    pill.hidden = false;
    arrivalTimer = setTimeout(() => {
      pill.classList.add("is-leaving");
      arrivalTimer = setTimeout(() => {
        pill.hidden = true;
        arrivalTimer = null;
        showArrival();
      }, 360);
    }, 4200);
  }
  function observeArrival(latest) {
    if (latest === undefined) return;
    const id = Number.isSafeInteger(latest?.id) && latest.id > 0 ? latest.id : 0;
    // The first server snapshot is history, including after a page reload.
    // Only a newer monotonic event may animate; polls and read ACKs never replay it.
    if (latestNotificationId === null) { latestNotificationId = id; return; }
    if (!id || id <= latestNotificationId) return;
    latestNotificationId = id;
    if (latest.read || !latest.message) return;
    // The failed launch opens its own details. Keep its entry in history
    // without covering the diagnostics with a second transient warning.
    if (latest.level === "error" && (latest.message === state?.job?.gameExit?.message ||
        (state?.job?.action === "play" && state.job.ok === false && latest.message === state.job.message))) return;
    arrivals.push({message: String(latest.message), level: latest.level});
    if (arrivals.length > 6) arrivals.shift();
    showArrival();
  }
  function observeNotifications(value, latest) {
    if (!Number.isFinite(value)) return;
    notificationObservation++;
    const unread = Math.max(0, Math.trunc(value));
    const bell = document.querySelector(".notification-bell");
    if (bell) {
      bell.querySelector(".notification-dot").hidden = unread === 0;
      const label = (bhExperienceText("История уведомлений")) + (unread ? (bhExperienceText(" · непрочитанных: ")) + unread : "");
      bell.setAttribute("aria-label", label);
      bell.title = label;
    }
    if (state) {
      state.notificationUnread = unread;
      if (state.experience) state.experience.notificationUnread = unread;
    }
    const refresh = document.querySelector("[data-notifications-refresh]");
    if (refresh) refresh.hidden = unread === 0;
    observeArrival(latest);
  }
  async function notifications() {
    clearArrival();
    const request = ++notificationRequest;
    const requestedAt = notificationObservation;
    modal((bhExperienceText("История уведомлений")), (bhExperienceText('<section class="notification-panel"><p role="status">Загружаем уведомления…</p></section>')), {
      headerActions: expButton("clearNotifications", (bhExperienceText("Очистить")), "trash", "disabled"),
    });
    const host = document.querySelector(".notification-panel");
    const current = () => request === notificationRequest && host.isConnected && $("#dialog").open;
    let data;
    try { data = await query("experienceNotifications"); }
    catch (error) {
      if (current()) {
        host.innerHTML = (bhExperienceHtml)`<p class="notification-read-error" role="alert">${esc(error.message)}</p><button class="btn" type="button" data-notifications-retry>${ic("refresh")}Повторить</button>`;
        host.querySelector("[data-notifications-retry]").onclick = () => notifications().catch(e => notice(e.message, true));
      }
      return;
    }
    if (!current()) return;
    const items = data.items || [];
    host.innerHTML = (bhExperienceHtml)`<div class="notification-history" aria-label="Уведомления">${items.length ? items.map(n => `<article class="notification-item ${esc(n.level)}${n.read ? "" : " unread"}"><div class="notification-heading"><time datetime="${new Date(n.created * 1000).toISOString()}">${date(n.created)}</time>${n.read ? "" : (bhExperienceText('<span class="notification-new">Новое</span>'))}</div><p>${esc(n.message)}</p></article>`).join("") : (bhExperienceText('<p class="note">История пока пуста.</p>'))}</div><div class="dialog-actions"><button class="btn" type="button" data-notifications-refresh hidden>${ic("refresh")}Показать новые</button></div><p class="notification-read-error" role="status" hidden></p>`;
    document.querySelector('#dialogHeaderActions [data-experience="clearNotifications"]').disabled = !items.length;
    host.querySelector("[data-notifications-refresh]").onclick = () => notifications().catch(e => notice(e.message, true));
    if (notificationObservation === requestedAt) observeNotifications(data.unread);
    else observeNotifications(state.notificationUnread);
    if (data.lastId) {
      const readStartedAt = notificationObservation;
      let read;
      try {
        // Only the snapshot actually rendered above is acknowledged. A newer server
        // event arriving in parallel stays unread and keeps the bell indicator.
        read = await act("experienceReadNotifications", {throughId: data.lastId});
      } catch (error) {
        if (current()) {
          const message = host.querySelector(".notification-read-error");
          message.hidden = false;
          message.textContent = (bhExperienceText("Не удалось сохранить прочтение: ")) + error.message;
        }
        return;
      }
      if (notificationObservation === readStartedAt) {
        observeNotifications(read.unread);
      } else {
        // A poll or another history request supplied a newer observation while
        // the ACK was in flight. Its older count must not hide a new event.
        const refreshStartedAt = notificationObservation;
        try {
          const latest = await query("experienceState");
          if (notificationObservation === refreshStartedAt) observeNotifications(latest.notificationUnread);
        } catch (error) {
          if (current()) {
            const message = host.querySelector(".notification-read-error");
            message.hidden = false;
            message.textContent = (bhExperienceText("Не удалось обновить счётчик уведомлений: ")) + error.message;
          }
        }
      }
    }
  }
  function filterBar() {
    return (bhExperienceHtml)`<div class="build-filter"><label class="search-field">${ic("search")}<input class="field" id="buildSearch" placeholder="Найти сборку…" value="${esc(buildQuery)}" aria-label="Поиск сборок"></label><label class="inline-check"><input id="onlyFavorites" type="checkbox" ${onlyFavorites?"checked":""}>Избранное</label></div><p id="buildFilterEmpty" class="note" hidden>По этим условиям сборки не найдены.</p>`;
  }
  function filterRows() {
    let count = 0;
    for (const row of document.querySelectorAll(".build-row[data-profile]")) {
      const p = state.profiles.find(p => p.id === row.dataset.profile);
      if (!p) continue;
      const matches = (!buildQuery || [p.name,p.version,p.loader,p.description,p.group_name].join(" ").toLowerCase().includes(buildQuery.toLowerCase())) && (!onlyFavorites || p.favorite);
      row.hidden = !matches; if (matches) count++;
    }
    if ($("#buildFilterEmpty")) $("#buildFilterEmpty").hidden = count > 0 || !state.profiles.length;
  }
  function colorField(key, title, colors, overridden) {
    const reset = bhExperienceText("Вернуть цвет темы");
    const resetButton = `<button type="button" class="appearance-inherit" data-experience="inheritColor" data-detail="${key}" aria-label="${reset} · ${title}" title="${reset}" ${overridden ? "" : "disabled"}>${ic("refresh")}</button>`;
    const preview = key === "highlight"
      ? `<div class="appearance-selection-preview"><mark>BlockHarbor</mark> · ${bhExperienceText("Выдели этот текст")}</div>`
      : "";
    return (bhExperienceHtml)`<fieldset class="appearance-color"><legend>${title}</legend>
      <div class="appearance-color-fields"><button type="button" class="field appearance-swatch" id="${key}Picker" data-color-picker="${key}" data-color-title="${title}" data-color-value="${colors[key]}" aria-haspopup="dialog" aria-expanded="false" aria-controls="${key}Popover" aria-label="${title}: выбрать оттенок ${colors[key].toUpperCase()}"><span class="appearance-swatch-fill" aria-hidden="true"></span>${ic("down")}</button></div>
      <div class="appearance-popover" id="${key}Popover" data-color-popover="${key}" role="dialog" aria-labelledby="${key}PopoverTitle" hidden>
        <div class="appearance-popover-heading"><strong id="${key}PopoverTitle">${title}</strong>${resetButton}<button type="button" class="appearance-color-close" data-color-close aria-label="Закрыть выбор цвета">${ic("close")}</button></div>
        ${preview}<div class="appearance-color-square" data-color-square="${key}" role="group" aria-label="Насыщенность и яркость"><span class="appearance-color-marker" aria-hidden="true"></span><input class="appearance-color-channel" type="range" min="0" max="100" step="1" data-color-axis="s" aria-label="Насыщенность" aria-describedby="${key}ColorKeys"><input class="appearance-color-channel" type="range" min="0" max="100" step="1" data-color-axis="v" aria-label="Яркость" aria-describedby="${key}ColorKeys"></div>
        <span class="appearance-color-channel" id="${key}ColorKeys">Меняй значение стрелками. Tab переключает насыщенность, яркость и оттенок.</span>
        <label class="appearance-hue-label">Оттенок<input type="range" class="appearance-hue" min="0" max="359" step="1" data-color-axis="h"></label>
        <label class="appearance-hex-label" for="${key}Hex">HEX-код<input class="field appearance-hex" id="${key}Hex" data-color-hex="${key}" value="${colors[key].toUpperCase()}" maxlength="7" spellcheck="false" autocomplete="off"></label>
        <div class="appearance-color-status"><span data-color-coordinates></span></div>
      </div></fieldset>`;
  }
  function settingsPanel() {
    const p = currentPreferences();
    const {details} = window.AppearanceColors.palette(seasons()?.palette(p) || p);
    // Keep the previously saved base theme intact. Each control owns a single
    // override. Scale and font changes never write derived colors to disk.
    const labels = {
      mainBackground: bhExperienceText("Рабочая область"),
      panel: bhExperienceText("Карточки и панели"),
      sidebar: bhExperienceText("Боковое меню"),
      divider: bhExperienceText("Разделители"),
      mainText: bhExperienceText("Основной текст"),
      secondaryText: bhExperienceText("Вторичный текст"),
      activeTab: bhExperienceText("Фон активной вкладки"),
      activeLabel: bhExperienceText("Значок и текст вкладки"),
      button: bhExperienceText("Обычные кнопки"),
      primaryButton: bhExperienceText("Главные кнопки"),
      deleteButton: bhExperienceText("Кнопки удаления"),
      input: bhExperienceText("Поля ввода"),
      toggle: bhExperienceText("Переключатели"),
      scrollbar: bhExperienceText("Полоса прокрутки"),
      progress: bhExperienceText("Полоса загрузки"),
      highlight: bhExperienceText("Выделение текста"),
    };
    const fields = Object.entries(labels).map(([key, title]) =>
      colorField(key, title, details, Boolean(p.detailColors?.[key]))).join("");
    return (bhExperienceHtml)`<section class="panel stack settings-card appearance-settings"><h3>Оформление</h3><div class="appearance-colors">${fields}</div><div class="appearance-options"><label for="uiScale">Масштаб текста<select class="field" id="uiScale">${[85,90,100,110,120].map(v=>`<option value="${v}" ${(p.scale||100)===v?"selected":""}>${v}%</option>`).join("")}</select></label><label for="uiFont">Шрифт текста<select class="field" id="uiFont">${fontOptions(p)}</select></label></div><div class="actions appearance-actions">${expButton("resetPreferences",(bhExperienceText("По умолчанию")),"refresh")}<p class="appearance-save-status" data-appearance-save-status data-save-state="saved" role="status" aria-live="polite" hidden></p>${expButton("retryPreferences",(bhExperienceText("Повторить сохранение")),"refresh","hidden")}</div></section>` + (seasons()?.panel() || "");
  }
  function syncDetails(details, overrides = {}) {
    for (const reset of document.querySelectorAll(".appearance-inherit")) {
      const key = reset.dataset.detail, hex = details[key];
      reset.disabled = !overrides[key];
      const input = document.getElementById(key + "Hex");
      if (colorPopover?.key === key || input.value === hex.toUpperCase() && colorModels.has(key)) continue;
      input.value = hex.toUpperCase();
      input.setCustomValidity("");
      input.setAttribute("aria-invalid", "false");
      paintColorPicker(key, hex);
    }
  }
  function mountColorPickers() {
    colorModels.clear();
    // The production CSP disallows inline style attributes. Initialize through
    // CSSOM on every settings render, before a picker is ever opened.
    for (const button of document.querySelectorAll("[data-color-picker]")) {
      const color = window.AppearanceColors.normalizeHex(button.dataset.colorValue);
      if (color) paintColorPicker(button.dataset.colorPicker, color);
    }
  }
  function updateMemoryStepper() {
    const input = document.querySelector("#ram");
    if (!input) return;
    const value = input.valueAsNumber;
    for (const button of document.querySelectorAll("[data-memory-step]")) {
      const bound = Number(button.dataset.memoryStep === "1" ? input.max : input.min);
      button.disabled = input.disabled || input.readOnly || (Number.isFinite(value)
        && (button.dataset.memoryStep === "1" ? value >= bound : value <= bound));
    }
  }
  function stepMemory(button) {
    const input = document.querySelector("#ram");
    const direction = Number(button.dataset.memoryStep);
    if (!input || input.disabled || input.readOnly || button.disabled || ![-1, 1].includes(direction)) return;
    const previous = input.value;
    if (direction > 0) input.stepUp(); else input.stepDown();
    if (input.value !== previous) {
      input.dispatchEvent(new Event("input", {bubbles: true}));
      input.dispatchEvent(new Event("change", {bubbles: true}));
    }
    updateMemoryStepper();
    input.focus({preventScroll: true});
  }
  function saveColor(input, immediate = false) {
    const key = input.dataset.colorHex, hex = window.AppearanceColors.normalizeHex(input.value);
    input.setCustomValidity(hex ? "" : bhExperienceText("Укажи HEX-код: #RRGGBB, например #24303A."));
    input.setAttribute("aria-invalid", String(!hex));
    if (hex) return changeAppearance({detailColors: {...currentPreferences().detailColors, [key]: hex}}, immediate);
  }
  function previewColors(event) {
    const input = event.target, key = input.dataset.colorHex;
    if (!key) return;
    const color = window.AppearanceColors.normalizeHex(input.value);
    if (color) paintColorPicker(key, color);
    saveColor(input);
  }
  function paintColorPicker(key, color, model) {
    const button = document.querySelector(`#${key}Picker`), panel = document.querySelector(`#${key}Popover`);
    if (!button || !panel) return;
    const previous = colorModels.get(key);
    // Black has no measurable saturation. Preserve the live HSV coordinates
    // when reopening it so raising brightness restores the chosen hue.
    model ||= previous && window.AppearanceColors.hsvToHex(previous) === color
      ? previous : window.AppearanceColors.hexToHsv(color, previous?.h);
    colorModels.set(key, model);
    button.dataset.colorValue = color;
    button.querySelector(".appearance-swatch-fill").style.background = color;
    button.setAttribute("aria-label", (bhExperienceHtml)`${button.dataset.colorTitle}: выбрать оттенок ${color.toUpperCase()}`);
    panel.style.setProperty("--picker-hue", `hsl(${model.h} 100% 50%)`);
    const marker = panel.querySelector(".appearance-color-marker");
    marker.style.left = model.s + "%";
    marker.style.top = (100 - model.v) + "%";
    for (const input of panel.querySelectorAll("[data-color-axis]")) {
      const axis = input.dataset.colorAxis;
      input.value = Math.round(model[axis]);
      input.setAttribute("aria-valuetext", Math.round(model[axis]) + (axis === "h" ? "°" : "%"));
    }
    panel.querySelector("[data-color-coordinates]").textContent = `S ${Math.round(model.s)}% · V ${Math.round(model.v)}%`;
  }
  function applyColorModel(key, model) {
    const hex = window.AppearanceColors.hsvToHex(model);
    if (!hex) return;
    const input = document.querySelector(`#${key}Hex`);
    input.value = hex.toUpperCase();
    paintColorPicker(key, hex, model);
    saveColor(input);
  }
  function endColorDrag() {
    const drag = colorDrag;
    colorDrag = null;
    if (drag?.square.hasPointerCapture(drag.pointerId)) drag.square.releasePointerCapture(drag.pointerId);
  }
  function closeColorPicker(restoreFocus = false) {
    if (!colorPopover) return;
    const {button, panel} = colorPopover;
    colorPopover = null;
    endColorDrag();
    panel.hidden = true;
    const input = panel.querySelector("[data-color-hex]");
    input.value = button.dataset.colorValue.toUpperCase();
    input.setCustomValidity("");
    input.setAttribute("aria-invalid", "false");
    button.setAttribute("aria-expanded", "false");
    if (restoreFocus && button.isConnected) button.focus({preventScroll: true});
  }
  function positionColorPicker() {
    if (!colorPopover) return;
    const {button, panel} = colorPopover;
    if (!button.isConnected) return closeColorPicker();
    const anchor = button.getBoundingClientRect(), popup = panel.getBoundingClientRect();
    const width = document.documentElement.clientWidth, height = window.innerHeight;
    if (anchor.bottom < 0 || anchor.top > height) return closeColorPicker();
    const padding = 12, below = anchor.bottom + 8;
    panel.style.left = Math.max(padding, Math.min(anchor.left, width - popup.width - padding)) + "px";
    panel.style.top = Math.max(padding, Math.min(below + popup.height <= height - padding ? below : anchor.top - popup.height - 8, height - popup.height - padding)) + "px";
  }
  function toggleColorPicker(button) {
    if (colorPopover?.button === button) return closeColorPicker();
    closeColorPicker();
    const key = button.dataset.colorPicker, panel = document.querySelector(`#${key}Popover`);
    paintColorPicker(key, button.dataset.colorValue);
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    colorPopover = {key, button, panel};
    positionColorPicker();
    panel.querySelector('[data-color-axis="s"]').focus({preventScroll: true});
  }
  function moveColorSquare(event) {
    if (!colorDrag || event.pointerId !== colorDrag.pointerId) return;
    const {square, key} = colorDrag, rect = square.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const model = {...colorModels.get(key)};
    model.s = Math.max(0, Math.min(100, (event.clientX - rect.left) / rect.width * 100));
    model.v = Math.max(0, Math.min(100, (1 - (event.clientY - rect.top) / rect.height) * 100));
    applyColorModel(key, model);
  }
  function bindWardrobeSave(form) {
    const input = form.querySelector("#wardrobeName");
    const button = form.querySelector('[type="submit"]');
    let pending = null, missing = false;
    form.onsubmit = async event => {
      event.preventDefault();
      if (button.disabled) return;
      button.disabled = true;
      input.readOnly = true;
      try {
        const result = await window.ProfileUI.withSavedProfile(async () => {
          if (!pending) {
            const saveId = window.crypto.randomUUID?.().replaceAll("-", "") ||
              Array.from(window.crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, "0")).join("");
            pending = {name: input.value.trim(), saveId};
            missing = true;
          }
          // Only a manual retry after a negative receipt may repeat a POST.
          // The server deduplicates by this same player-scoped saveId.
          if (missing) {
            missing = false;
            const controller = new AbortController();
            const timeout = setTimeout(() => controller.abort(), 8000);
            try {
              return await api("/api/action", {method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({action: "experienceSaveSkin", ...pending}), signal: controller.signal});
            } catch (error) {
              if (!error.connection && error.name !== "AbortError") {
                pending = null;
                throw error;
              }
            } finally { clearTimeout(timeout); }
          }
          // The current skin, name and preview alone cannot identify this save.
          // Keep the same id until its exact player-scoped row is confirmed.
          const controller = new AbortController();
          const timeout = setTimeout(() => controller.abort(), 1800);
          try {
            const receipt = await api("/api/feature?" + new URLSearchParams({
              action:"experienceSkinReceipt", saveId:pending.saveId,
            }), {signal:controller.signal});
            missing = receipt?.ok === false;
            return receipt;
          } finally { clearTimeout(timeout); }
        });
        if (result?.ok !== true || result.saveId !== pending.saveId || result.name !== pending.name)
          throw Error(bhExperienceText("Не удалось сохранить параметры персонажа."));
        if (form.isConnected && $("#dialog").open) closeDialog();
        notice(bhExperienceText("Скин добавлен в гардероб."));
        await loadWardrobe();
      } catch (error) {
        if (form.isConnected) {
          if (pending) button.textContent = bhExperienceText("Повторить");
          notice(error.name === "AbortError" ? bhExperienceText("Не удалось сохранить параметры персонажа.") : error.message, true);
          input.readOnly = !!pending;
          button.disabled = false;
        }
      }
    };
  }
  function wardrobe() {
    return (bhExperienceHtml)`<section class="panel wardrobe-panel"><div class="wardrobe-heading"><h3>Гардероб</h3>${expButton("saveSkin",(bhExperienceText("Сохранить текущий скин")),"plus")}</div><p id="gameWardrobeHint" class="note" hidden></p><div id="wardrobe" class="wardrobe-grid"><p class="note">Загружаем сохранённые скины…</p></div></section>`;
  }
  async function loadWardrobe() {
    const el = $("#wardrobe"); if (!el) return;
    try {
      const data = await query("experienceState", {id:active()?.id}); if (!el.isConnected) return;
      const hint = $("#gameWardrobeHint"), game = data.gameWardrobe;
      if (hint && game) {
        // Menu providers need no repeated instructions. Command-only Skinss
        // must retain its actionable hint because it has no in-game menu.
        hint.textContent = game.supported
          ? game.ready
            ? game.interaction === "commands" ? game.hint || "" : ""
            : game.running ? (bhExperienceText("Для подключения гардероба один раз перезапусти сборку.")) : (bhExperienceText("Гардероб подключится при запуске сборки."))
          : game.hint || "";
        hint.hidden = !hint.textContent;
      }
      el.innerHTML = data.wardrobe.length ? data.wardrobe.map(s=>`<article class="wardrobe-card">${media(s.preview)?`<img src="${media(s.preview)}" alt="" loading="lazy">`:ic("user")}<strong>${esc(s.name)}</strong><small>${s.model==="slim"?"Slim":"Classic"}</small><div class="wardrobe-actions">${expButton("useSkin",(bhExperienceText("Надеть")),"check",`data-skin="${esc(s.id)}"`)}${expButton("deleteSkin",(bhExperienceText("Удалить")),"trash",`data-skin="${esc(s.id)}" ${wardrobeDeletes.has(s.id) ? "disabled" : ""}`)}</div></article>`).join("") : (bhExperienceText('<p class="note">В гардеробе пока пусто. Сначала выбери скин в профиле.</p>'));
    } catch(e) { if(el.isConnected) el.textContent = e.message; }
  }
  function galleryState(pid) {
    if (!galleries.has(pid)) galleries.set(pid, {images: [], trash: [], selected: new Map(), busy: false});
    return galleries.get(pid);
  }
  function gallery() {
    if (!active()) return head((bhExperienceText("Скриншоты"))) + (bhExperienceText('<div class="empty">У вас пока нет скриншотов</div>'));
    return head((bhExperienceText("Скриншоты")), homeBuildPicker()) + (bhExperienceHtml)`<div id="galleryControls" class="gallery-controls" aria-label="Управление скриншотами"></div><div id="screenshots" class="gallery-grid"><div class="empty">Читаем снимки…</div></div>`;
  }
  function screenshotActions(pid, name, token) {
    const attributes = `data-gallery-name="${esc(name)}" data-gallery-token="${esc(token)}" data-gallery-profile="${esc(pid)}" ${galleryState(pid).busy ? "disabled" : ""}`;
    return (bhExperienceHtml)`<button type="button" class="btn gallery-icon gallery-download" data-experience="downloadScreenshot" ${attributes} title="Скачать в Загрузки" aria-label="Скачать ${esc(name)} в Загрузки">${ic("download")}</button><button type="button" class="btn gallery-icon gallery-delete" data-experience="deleteScreenshot" ${attributes} title="Удалить скриншот" aria-label="Удалить ${esc(name)}">${ic("trash")}</button>`;
  }
  function updateGallerySelection(pid) {
    const data = galleryState(pid);
    const all = document.querySelector("[data-gallery-all]");
    if (all) {
      all.checked = data.images.length > 0 && data.selected.size === data.images.length;
      all.indeterminate = data.selected.size > 0 && data.selected.size < data.images.length;
      all.disabled = data.busy || !data.images.length;
    }
    for (const checkbox of document.querySelectorAll("[data-gallery-select]")) {
      checkbox.checked = data.selected.get(checkbox.dataset.gallerySelect) === checkbox.dataset.galleryToken;
      checkbox.disabled = data.busy;
      checkbox.closest(".gallery-card")?.classList.toggle("selected", checkbox.checked);
    }
    const count = $("#gallerySelectionCount"), remove = document.querySelector('[data-experience="deleteSelectedScreenshots"]');
    if (count) count.textContent = (bhExperienceText("Выбрано: ")) + data.selected.size;
    if (remove) remove.disabled = data.busy || !data.selected.size;
    const trash = document.querySelector('[data-experience="screenshotTrash"]');
    if (trash) trash.disabled = data.busy || !data.trash.length;
  }
  function setGalleryBusy(pid, busy) {
    galleryState(pid).busy = busy;
    if (view === "gallery" && active()?.id === pid) updateGallerySelection(pid);
    for (const button of document.querySelectorAll("[data-gallery-profile]")) {
      if (button.dataset.galleryProfile !== pid || !["downloadScreenshot", "deleteScreenshot", "restoreScreenshots", "purgeScreenshots"].includes(button.dataset.experience)) continue;
      button.disabled = busy;
      if (busy) button.setAttribute("aria-busy", "true");
      else button.removeAttribute("aria-busy");
    }
  }
  async function loadGallery() {
    const el = $("#screenshots"), p = active(); if (!el || !p) return;
    const request = ++galleryRequest;
    try {
      const result = await query("experienceGallery", {id:p.id}); if (!el.isConnected || request !== galleryRequest || active()?.id !== p.id) return;
      const data = galleryState(p.id);
      data.images = result.images; data.trash = result.trash || [];
      for (const [name, token] of data.selected) if (!data.images.some(x=>x.name===name && x.token===token)) data.selected.delete(name);
      $("#galleryControls").innerHTML = (bhExperienceHtml)`<label class="inline-check"><input type="checkbox" data-gallery-all ${!data.images.length?"disabled":""}>Выбрать все показанные</label><span id="gallerySelectionCount" aria-live="polite"></span><div class="actions">${expButton("deleteSelectedScreenshots",(bhExperienceText("Удалить выбранные")),"trash",'disabled')}${expButton("screenshotTrash", (bhExperienceText("Удалённые")) + (data.trash.length ? " · " + data.trash.reduce((n,x)=>n+x.count,0) : ""), "folder", !data.trash.length?"disabled":"")}</div>`;
      el.innerHTML = data.images.length ? data.images.map(x=>(bhExperienceHtml)`<figure class="gallery-card"><img class="gallery-photo" src="${media(x.image)}" alt="${esc(x.name)}" loading="lazy"><figcaption><span>${esc(x.name)}</span><small>${date(x.modified)} · ${fmt(x.size)}</small><div class="gallery-card-actions"><label class="inline-check"><input type="checkbox" data-gallery-select="${esc(x.name)}" data-gallery-token="${esc(x.token)}" aria-label="Выбрать ${esc(x.name)}">Выбрать</label><div class="gallery-file-actions">${screenshotActions(p.id, x.name, x.token)}</div></div></figcaption></figure>`).join("") : (bhExperienceText('<div class="empty">Снимков пока нет. В Minecraft нажми F2.</div>'));
      if (result.total > result.limit) el.insertAdjacentHTML("beforeend", (bhExperienceHtml)`<p class="note gallery-limit">Показаны последние ${esc(result.limit)} снимков. Выбор относится только к ним; после удаления появятся следующие.</p>`);
      setGalleryBusy(p.id, data.busy);
    } catch(e) { if(el.isConnected && request === galleryRequest) el.textContent = e.message; }
  }
  async function changeScreenshots(pid, action, payload, button, {images = []} = {}) {
    const data = galleryState(pid);
    if (data.busy) return;
    setGalleryBusy(pid, true);
    let result, error;
    try {
      result = await act(action, {id: pid, ...payload});
      for (const image of images) data.selected.delete(image.name);
    } catch (caught) { error = caught; }
    // The user may have closed this viewer or opened another dialog while the
    // request was in flight. Only the initiating, still-open dialog is ours.
    const currentDialog = button?.isConnected && button.closest("#dialog") && $("#dialog").open;
    if (currentDialog) closeDialog();
    try {
      if (view === "gallery" && active()?.id === pid) await loadGallery();
    } finally { setGalleryBusy(pid, false); }
    notice(error ? error.message : result.message, Boolean(error || result?.skipped?.length));
  }
  function deleteScreenshots(pid, images, button) {
    if (!images.length) return notice((bhExperienceText("Сначала выбери скриншоты.")), true);
    return changeScreenshots(pid, "experienceDeleteScreenshots", {images}, button, {images});
  }
  async function downloadScreenshot(button) {
    const pid = button.dataset.galleryProfile;
    if (galleryState(pid).busy) return;
    const arrival = window.DownloadArrivalUI?.capture(button);
    setGalleryBusy(pid, true);
    try {
      const result = await act("experienceDownloadScreenshot", {id: pid, name: button.dataset.galleryName, token: button.dataset.galleryToken});
      if (result.ok !== true) throw Error((bhExperienceText("Лаунчер не подтвердил сохранение скриншота в «Загрузки».")));
      window.DownloadArrivalUI?.complete(arrival);
    } finally {
      setGalleryBusy(pid, false);
    }
  }
  function screenshotTrash(pid) {
    const data = galleryState(pid), profile = state.profiles.find(p=>p.id===pid);
    modal((bhExperienceText("Удалённые скриншоты · ")) + (profile?.name || (bhExperienceText("Сборка"))), (bhExperienceHtml)`<p class="note">Восстановление вернёт снимки в галерею. Существующие файлы с такими же именами сохраняются. Удаление из этого списка нельзя отменить.</p><div class="gallery-trash" tabindex="0" aria-label="Удалённые скриншоты">${data.trash.length ? data.trash.map(batch=>(bhExperienceHtml)`<section class="gallery-trash-batch"><div><strong>${date(batch.created)}</strong><small>${esc(batch.count)} файлов · ${fmt(batch.size)}</small><details><summary>Имена файлов</summary><ul class="gallery-file-list">${batch.names.map(name=>`<li>${esc(name)}</li>`).join("")}</ul></details></div><div class="gallery-trash-actions">${expButton("restoreScreenshots", (bhExperienceText("Восстановить")), "refresh", `data-gallery-profile="${esc(pid)}" data-gallery-batch="${esc(batch.id)}" ${data.busy ? "disabled" : ""}`)}${expButton("purgeScreenshots", (bhExperienceText("Удалить")), "trash", `data-gallery-profile="${esc(pid)}" data-gallery-batch="${esc(batch.id)}" data-gallery-token="${esc(batch.token || "")}" ${data.busy ? "disabled" : ""}`)}</div></section>`).join("") : (bhExperienceText('<p class="note">Удалённых снимков нет.</p>'))}</div>`);
  }
  function purgeScreenshots(pid, batchId, token, button) {
    const batch = galleryState(pid).trash.find(item => item.id === batchId);
    if (!token || token !== batch?.token) return notice((bhExperienceText("Обнови галерею и выбери удалённые скриншоты заново.")), true);
    return changeScreenshots(pid, "experiencePurgeScreenshots", {batch: batchId, token}, button);
  }
  function updateBuildErrorButtons(snapshot) {
    const busy = buildErrorActions.get(snapshot.pid);
    const hasErrors = snapshot.loaded && snapshot.throughId > 0;
    for (const action of ["exportBuildErrors", "clearBuildErrors"]) {
      const button = $("#buildErrorsPanel [data-experience='" + action + "']");
      if (button?.dataset?.experienceProfile !== snapshot.pid) continue;
      if (action === "exportBuildErrors") button.hidden = !hasErrors;
      button.disabled = Boolean(busy) || !hasErrors;
      if (busy === action) button.setAttribute("aria-busy", "true");
      else button.removeAttribute("aria-busy");
    }
  }
  async function loadBuildErrors() {
    const list = $("#buildErrorsPanel [data-error-list]");
    const profile = active();
    if (!list || !profile) return;
    const snapshot = {pid: profile.id, throughId: 0, loaded: false};
    buildErrorViews.set(list, snapshot);
    updateBuildErrorButtons(snapshot);
    const current = () => list.isConnected && active()?.id === snapshot.pid && buildErrorViews.get(list) === snapshot;
    try {
      const data = await query("buildErrors", {id:profile.id});
      if (!current()) return;
      const groups = data.groups.map(group => {
        const last = group.events[0];
        const rows = group.events.map(event =>
          `<li><strong>${esc(event.stage)}</strong><small>${esc(date(event.created))}</small><pre>${esc(event.evidence)}</pre></li>`
        ).join("");
        return (bhExperienceHtml)`<article class="diagnostic-finding"><div class="line"><h3>${esc(group.title)}</h3><small>${esc(date(last.created))}</small></div><p>${esc(group.advice)}</p><details><summary>Подробности (${group.events.length})</summary><ul class="build-error-events">${rows}</ul></details></article>`;
      }).join("");
      list.innerHTML = groups || (bhExperienceText('<p class="empty">Пока нет записанных ошибок.</p>'));
      snapshot.throughId = data.lastId;
      snapshot.loaded = Number.isSafeInteger(data.lastId) && data.lastId >= 0;
    } catch (error) {
      if (current()) list.textContent = error.message;
    } finally {
      if (current()) updateBuildErrorButtons(snapshot);
    }
  }
  function beginBuildErrorAction(button, action) {
    const pid = button.dataset.experienceProfile;
    const list = button.closest("#buildErrorsPanel")?.querySelector("[data-error-list]");
    const snapshot = buildErrorViews.get(list);
    if (!list?.isConnected || !snapshot?.loaded || !snapshot.throughId || snapshot.pid !== pid ||
        active()?.id !== pid || buildErrorActions.has(pid)) return;
    buildErrorActions.set(pid, action);
    updateBuildErrorButtons(snapshot);
    return snapshot;
  }
  async function exportBuildErrors(button) {
    const snapshot = beginBuildErrorAction(button, "exportBuildErrors");
    if (!snapshot) return;
    try {
      const arrival = window.DownloadArrivalUI?.capture(button);
      const result = await act("exportBuildErrors", {id: snapshot.pid});
      if (result?.ok !== true || typeof result.name !== "string" || !result.name.trim())
        throw Error(bhExperienceText("Лаунчер не подтвердил сохранение отчёта в «Загрузки»."));
      window.DownloadArrivalUI?.complete(arrival);
      notice(bhExperienceText("Отчёт об ошибках сохранён в папке «Загрузки»") + " · " + result.name);
    } finally {
      buildErrorActions.delete(snapshot.pid);
      // Keep the user's expanded details and scroll position intact.
      const current = buildErrorViews.get($("#buildErrorsPanel [data-error-list]"));
      if (current?.pid === snapshot.pid && active()?.id === snapshot.pid) updateBuildErrorButtons(current);
    }
  }
  async function clearBuildErrors(button) {
    const snapshot = beginBuildErrorAction(button, "clearBuildErrors");
    if (!snapshot) return;
    const pid = snapshot.pid;
    try {
      const result = await act("experienceClearBuildErrors", {id: pid, throughId: snapshot.throughId});
      notice(result.message);
    } finally {
      buildErrorActions.delete(pid);
      // A rerender may have replaced this panel while the request was pending.
      // Reload only the currently selected build; newer errors remain visible.
      if (active()?.id === pid) await loadBuildErrors();
    }
  }
  function showDiagnosticResults(p, data) {
    modal((bhExperienceText("Диагностика · ")) + p.name, (bhExperienceHtml)`<p class="note">${esc(data.notice)}</p>${data.findings.length ? data.findings.map(f=>`<section class="diagnostic-finding"><div class="line"><h3>${esc(f.title)}</h3><span class="pill">${f.confidence==="high"?(bhExperienceText("Конкретный признак")):(bhExperienceText("Возможная причина"))}</span></div><p>${esc(f.advice)}</p><small>${esc(f.source)}</small><pre>${esc(f.evidence.join("\n"))}</pre></section>`).join("") : `<div class="empty">${data.empty?(bhExperienceText("Журнал ещё не создан. Сначала запусти сборку.")):(bhExperienceText("Известных признаков ошибки не найдено. Это не гарантирует совместимость всех модов."))}</div>`}<div class="actions diagnostic-actions" role="group" aria-label="Действия проверки сборки">${expButton("report",(bhExperienceText("Посмотреть отчёт")),"folder")}<button class="btn" data-experience="manageDiagnosticBuild" data-experience-profile="${p.id}">${ic("layers")}Управлять содержимым</button></div>`);
  }
  async function diagnosticsBox(pid) {
    const p = pid ? state.profiles.find(x => x.id === pid) : active();
    if (!p) return notice((bhExperienceText("Сборка для диагностики не найдена.")), true);
    modal((bhExperienceText("Диагностика · ")) + p.name, (bhExperienceText('<p id="diagnosticLoading">Читаем журнал и метаданные установленных модов…</p>')));
    const el = $("#diagnosticLoading");
    const data = await query("diagnostics", {id: p.id});
    if (!el.isConnected) return;
    report = data.report;
    diagnosticSession = {profileId: p.id, data};
    showDiagnosticResults(p, data);
  }
  async function handle(action, el) {
    const p = active();
    if (action === "exportBuildErrors") return exportBuildErrors(el);
    if (action === "clearBuildErrors") return clearBuildErrors(el);
    if (action === "diagnostics") return diagnosticsBox(el.dataset.experienceProfile);
    if (action === "manageDiagnosticBuild") {await act("select", {id:el.dataset.experienceProfile}); closeDialog(); view="addons"; kind="mods"; return refresh();}
    if (action === "retryPreferences") return appearanceQueue().retry();
    if (action === "inheritColor") {
      closeColorPicker(true);
      const detailColors = {...currentPreferences().detailColors};
      delete detailColors[el.dataset.detail];
      return changeAppearance({detailColors}, true);
    }
    if (action === "season" && seasons()) {
      closeColorPicker();
      return changeAppearance({season: seasons().selected(el.dataset.seasonChoice)}, true);
    }
    if (action === "resetPreferences") {
      closeColorPicker();
      const defaults = {detailColors: {}, scale: 100, fontFamily: ""};
      if (seasons()) defaults.season = "auto";
      if ($("#uiFont")) $("#uiFont").value = "";
      if ($("#uiScale")) $("#uiScale").value = "100";
      return changeAppearance(defaults, true);
    }
    if (action === "downloadScreenshot") return downloadScreenshot(el);
    if (action === "deleteScreenshot") return deleteScreenshots(el.dataset.galleryProfile, [{name:el.dataset.galleryName, token:el.dataset.galleryToken}], el);
    if (action === "deleteSelectedScreenshots") return deleteScreenshots(p.id, [...galleryState(p.id).selected].map(([name,token])=>({name,token})), el);
    if (action === "screenshotTrash") return screenshotTrash(p.id);
    if (action === "purgeScreenshots") return purgeScreenshots(el.dataset.galleryProfile, el.dataset.galleryBatch, el.dataset.galleryToken, el);
    if (action === "restoreScreenshots") {
      return changeScreenshots(el.dataset.galleryProfile, "experienceRestoreScreenshots", {batch: el.dataset.galleryBatch}, el);
    }
    if (action === "notifications") return notifications();
    if (action === "clearNotifications") {
      el.disabled = true;
      try {
        await act("experienceClearNotifications");
        if (el.isConnected && $("#dialog").open) await notifications();
        return;
      } finally {
        if (el.isConnected) el.disabled = false;
      }
    }
    if (action === "saveSkin") {
      await window.ProfileUI?.flushProfile();
      if (!state.skin) return notice((bhExperienceText("Сначала выбери скин игрока.")), true);
      modal((bhExperienceText("Сохранить скин в гардероб")), (bhExperienceText('<form id="wardrobeSave" class="stack"><label>Название<input class="field" id="wardrobeName" maxlength="60" value="Мой скин" required></label><button class="btn main" type="submit">Сохранить</button></form>')));
      bindWardrobeSave($("#wardrobeSave"));
      return;
    }
    if (action === "useSkin") {
      if (profileJob || profileSubmission) return notice((bhExperienceText("Дождись сохранения параметров профиля.")), true);
      return window.ProfileUI.withSavedProfile(async () => {
        const draft = characterDraft(), file = draft.file, revision = draft.revisions.model;
        const result = await act("experienceUseSkin", {skin:el.dataset.skin});
        const saved = await api("/api/state");
        // A skin acknowledgement must not replace a newer job/account snapshot.
        // Polling can legitimately advance while this dedicated read is in flight.
        appliedAppSequence = ++appRequestSequence;
        state = {...state, skin: saved.skin, model: saved.model};
        // Later typing or a newly chosen file still wins after this selection.
        if (draft.file === file && draft.revisions.model === revision) {
          draft.file = null;
          draft.model = state.model || "classic";
          draft.dirty.model = false;
        }
        render();
        return notice(result.message || (bhExperienceText("Скин выбран для следующего запуска.")));
      });
    }
    if (action === "deleteSkin") {
      const id = el.dataset.skin;
      if (wardrobeDeletes.has(id)) return;
      wardrobeDeletes.add(id);
      el.disabled = true;
      el.setAttribute("aria-busy", "true");
      try {
        await act("experienceDeleteSkin", {skin: id});
        await loadWardrobe();
        notice((bhExperienceText("Скин убран из гардероба.")));
      } finally {
        wardrobeDeletes.delete(id);
        for (const button of document.querySelectorAll('[data-experience="deleteSkin"]')) {
          if (button.dataset.skin !== id) continue;
          button.disabled = false;
          button.removeAttribute("aria-busy");
        }
      }
      return;
    }
    if (action === "report") return modal((bhExperienceText("Отчёт для проверки")), (bhExperienceHtml)`<div class="diagnostic-report"><p>Проверь текст перед передачей другому человеку. Токены, типичные адреса и пути пользователя скрыты автоматически; мод может записывать сведения в произвольном формате.</p><textarea class="field report-text" id="diagnosticReport" spellcheck="false">${esc(report)}</textarea><div class="actions diagnostic-actions diagnostic-report-actions" role="group" aria-label="Действия с отчётом">${expButton("backToDiagnostics",(bhExperienceText("Вернуться обратно")),"back")}${expButton("saveReport",(bhExperienceText("Сохранить отчёт")),"download")}</div></div>`, {size: "large"});
    if (action === "backToDiagnostics") {
      const previous = diagnosticSession;
      const profile = state.profiles.find(item => item.id === previous?.profileId);
      if (!profile) return notice((bhExperienceText("Результат предыдущей проверки недоступен.")), true);
      report = $("#diagnosticReport")?.value ?? report;
      return showDiagnosticResults(profile, previous.data);
    }
    if (action === "saveReport") {
      const result = await act("saveDiagnostics", {text: $("#diagnosticReport").value});
      return notice(result.message);
    }
  }
  document.addEventListener("click", e => {
    const el = e.target.closest("[data-experience]");
    if (!el || el.disabled) return;
    e.preventDefault();
    if (el.dataset.experience === "exportBuildErrors" && e.detail > 1) return;
    handle(el.dataset.experience, el).catch(error => {
      const message = el.dataset.experience === "exportBuildErrors"
        ? globalThis.BlockHarborI18n?.text(error.message) : null;
      notice(message ?? error.message, true);
    });
  });
  document.addEventListener("click", event => {
    const memoryStep = event.target.closest("[data-memory-step]");
    if (memoryStep) { event.preventDefault(); return stepMemory(memoryStep); }
    const button = event.target.closest("[data-color-picker]");
    if (button?.dataset.colorPicker) { event.preventDefault(); return toggleColorPicker(button); }
    if (colorPopover && event.target.closest("[data-color-close]")) closeColorPicker(true);
  });
  document.addEventListener("pointerdown", event => {
    if (!colorPopover) return;
    if (!colorPopover.panel.contains(event.target) && !colorPopover.button.contains(event.target)) return closeColorPicker();
    const square = event.target.closest("[data-color-square]");
    if (!square || event.button !== 0 || event.isPrimary === false) return;
    event.preventDefault();
    square.querySelector('[data-color-axis="s"]').focus({preventScroll: true});
    colorDrag = {square, key: square.dataset.colorSquare, pointerId: event.pointerId};
    square.setPointerCapture(event.pointerId);
    moveColorSquare(event);
  });
  document.addEventListener("pointermove", moveColorSquare);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) document.addEventListener(type, event => {
    if (colorDrag?.pointerId === event.pointerId) endColorDrag();
  });
  document.addEventListener("keydown", event => {
    if (colorPopover && event.key === "Escape") { event.preventDefault(); closeColorPicker(true); }
  });
  document.addEventListener("focusin", event => {
    if (colorPopover && !colorPopover.panel.contains(event.target) && !colorPopover.button.contains(event.target)) closeColorPicker();
  });
  document.addEventListener("scroll", event => {
    if (colorPopover && !colorPopover.panel.contains(event.target)) positionColorPicker();
  }, true);
  window.addEventListener?.("resize", positionColorPicker);
  window.addEventListener?.("pagehide", () => appearanceSaver?.checkpoint());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") appearanceSaver?.flush();
  });
  document.addEventListener("input", event => {
    const input = event.target, axis = input.dataset.colorAxis;
    if (!["h", "s", "v"].includes(axis)) return;
    const key = input.closest("[data-color-popover]")?.dataset.colorPopover;
    if (key && colorModels.has(key)) applyColorModel(key, {...colorModels.get(key), [axis]: Number(input.value)});
  });
  document.addEventListener("input",e=>{if(e.target.id==="buildSearch"){buildQuery=e.target.value;filterRows();}});
  document.addEventListener("input", previewColors);
  for (const type of ["input", "change"]) document.addEventListener(type, event => {
    if (event.target.id === "ram") updateMemoryStepper();
  });
  document.addEventListener("change", e => {
    if (e.target.id === "uiFont") {
      changeAppearance({fontFamily: fontFamily(e.target.value)}, true);
      return;
    }
    if (e.target.id === "uiScale") {
      changeAppearance({scale: Number(e.target.value)}, true);
      return;
    }
    if (!e.target.dataset.colorHex) return;
    const value = window.AppearanceColors.normalizeHex(e.target.value);
    if (value) { e.target.value = value.toUpperCase(); saveColor(e.target, true); }
  });
  document.addEventListener("change",e=>{if(e.target.id==="onlyFavorites"){onlyFavorites=e.target.checked;filterRows();}});
  document.addEventListener("change", e=>{
    const input=e.target, pid=active()?.id;
    if (!pid || view!=="gallery") return;
    const data=galleryState(pid);
    if (input.matches("[data-gallery-all]")) {
      data.selected.clear();
      if (input.checked) for (const image of data.images) data.selected.set(image.name, image.token);
      updateGallerySelection(pid);
    } else if (input.matches("[data-gallery-select]")) {
      if (input.checked) data.selected.set(input.dataset.gallerySelect, input.dataset.galleryToken);
      else data.selected.delete(input.dataset.gallerySelect);
      updateGallerySelection(pid);
    }
  });
  // Capture the target at drop time even if the last file picker was cancelled elsewhere.
  document.addEventListener("dragover",e=>{if(view==="addons"&&Object.hasOwn(kinds,kind)&&e.dataTransfer?.types.includes("Files")){e.preventDefault();if($("#filePick"))$("#view").classList.add("drop-ready");}});
  document.addEventListener("dragleave",e=>{if(!e.relatedTarget)$("#view").classList.remove("drop-ready");});
  document.addEventListener("drop", event => {
    if (view !== "addons" || !event.dataTransfer?.files.length) return;
    event.preventDefault();
    $("#view").classList.remove("drop-ready");
    if (!Object.hasOwn(kinds, kind)) return notice(bhExperienceText("Открой вкладку модов, шейдеров или ресурс-паков для добавления файлов."), true);
    addLocalFiles([...event.dataTransfer.files], {id: state.active, kind}).catch(error => notice(error.message, true));
  });
  window.ExperienceUI = {settingsPanel,wardrobe,gallery,filterBar,preferences,flushPreferences,media,observeNotifications,sortedProfiles:ps=>[...ps].sort((a,b)=>(b.favorite||0)-(a.favorite||0)),mount(){closeColorPicker();preferences();loadFonts();mountColorPickers();showAppearanceSaveStatus();updateMemoryStepper();observeNotifications(state.notificationUnread ?? state.experience?.notificationUnread ?? 0, state.notificationLatest ?? state.experience?.notificationLatest ?? null);filterRows();if($("#buildErrorsPanel"))loadBuildErrors();if(view==="gallery")loadGallery();if(view==="profile")loadWardrobe();},dispatch:async action=>{if(action==="diagnostics"){await diagnosticsBox();return true;}return false;}};
})();
