"use strict";
// Maintained by the project owner. One entry per place, starting at 1.
// Leave a gap as null. The remaining places up to 50 show "???".
const communityLeaders = Object.freeze([
  "MRSC", "tarnished", "skrip?", "DzemArs", "_DMC_", "ADOLF_GITLER", "Angel"
]);

function mountCommunityRanks() {
  const board=$("#communityRanks");
  if (board.childElementCount) return;
  // The shared medal is unchanged. The two awards sit above its own viewBox
  // so ribbons, leaves and ornaments never affect the centre of the number.
  const branch = "M7 10Q5 4 11 1Q12 7 7 10 M6 17Q1 14 2 8Q7 11 6 17 M7 17Q7 11 13 9Q12 15 7 17 M9 24Q3 24 0 18Q7 18 9 24 M10 24Q7 20 12 15Q14 20 10 24 M15 29Q9 32 4 26Q10 25 15 29 M16 28Q11 26 14 20Q18 23 16 28 M23 32Q18 37 11 33Q17 30 23 32 M23 31Q18 31 18 25Q23 26 23 31";
  const medal = `<svg aria-hidden="true" viewBox="0 0 96 54" fill="currentColor">
    <path transform="translate(1 7)" d="${branch}"/><path transform="translate(95 7) scale(-1 1)" d="${branch}"/>
    <path d="M39 35L33 52L42 49L46 54L49 37L52 54L57 49L63 52L57 35Z" opacity=".72"/>
    <circle cx="48" cy="23" r="21" fill="var(--face)" stroke="currentColor" stroke-width="2.5"/>
    <circle cx="48" cy="23" r="17" fill="none" stroke="currentColor" opacity=".56"/>
  </svg>`.replace(/>\s+</g,"><");
  const crown = `<svg aria-hidden="true" class="rank-crown" viewBox="0 0 46 28" fill="currentColor">
    <path d="M3 6.5 14 13 23 2 32 13 43 6.5 38.5 22H7.5Z"/>
    <path fill="#e9a844" d="M3 6.5 14 13 8 21ZM43 6.5 32 13 38 21ZM14 13 23 17 32 13 28 21H18Z"/>
    <path fill="#fff0b7" d="M14 13 23 2 32 13 23 10Z"/>
    <path fill="#85511d" d="m23 11 3.5 4.5L23 20l-3.5-4.5Z"/>
    <rect x="7.5" y="23.5" width="31" height="3.5" rx="1.5"/>
    <circle cx="3" cy="6" r="2.5"/><circle cx="43" cy="6" r="2.5"/>
    <circle cx="23" cy="3" r="2.75"/>
  </svg>`;
  const laurel = `<path d="M32 19Q14 17 6 6" fill="none" stroke="currentColor" stroke-width="1.6"/>
    <path d="M8 9Q1 8 0 1Q8 2 8 9 M14 13Q8 8 11 1Q17 6 14 13 M21 16Q15 13 17 6Q23 10 21 16 M28 18Q22 16 23 10Q29 12 28 18"/>
    <path opacity=".8" d="M13 13Q6 17 1 10Q7 8 13 13 M20 16Q13 21 7 16Q13 13 20 16 M29 18Q24 22 16 20Q21 17 29 18"/>`;
  const wreath = `<svg aria-hidden="true" class="rank-wreath" viewBox="0 0 68 22" fill="currentColor">
    ${laurel}<g transform="translate(68 0) scale(-1 1)">${laurel}</g>
    <path d="m34 2 2 5 5 2-5 2-2 5-2-5-5-2 5-2Z"/>
  </svg>`;
  const awards = [crown, wreath, ""];
  const rows=document.createDocumentFragment();
  for (let i=0;i<50;i++) {
    const entry=document.createElement("li");
    const number=document.createElement("span");
    const person=document.createElement("bdi");
    const member=communityLeaders[i]?.trim();
    number.textContent=String(i+1);
    if (i<3) number.insertAdjacentHTML("beforeend",medal + awards[i].replace(/>\s+</g,"><"));
    person.textContent=member || "???";
    if (!member) entry.classList.add("vacant");
    entry.append(number,person);
    rows.append(entry);
  }
  board.append(rows);
}

// Each setting has one permanent place.
function bindSettings() {
  const box = $("#classicConfig"), $p = sel => box.querySelector(sel);
  const bhExperienceText = s => s;
  const bhExperienceHtml = (parts,...values) => parts.reduce((s,p,i)=>s+(i?values[i-1]:"")+p,"");
  const colorModels = new Map(), currentPreferences = () => Classic.pref;
  const changeAppearance = (patch,immediate) => Classic.customize(patch,immediate);
  let colorPopover=null, colorDrag=null;
  // Original 3.0.1 HSV editor. Only constant titles and normalized palette
  // values go into the field templates. System font names use Option.text.
  function colorField(key, title, colors, overridden, icon) {
    const reset = bhExperienceText("Вернуть цвет темы");
    const resetButton = `<button type="button" class="appearance-inherit" data-experience="inheritColor" data-detail="${key}" aria-label="${reset} · ${title}" title="${reset}" ${overridden ? "" : "disabled"}>${ic("refresh")}</button>`;
    const preview = key === "highlight"
      ? `<div class="appearance-selection-preview"><mark>BlockHarbor</mark> · ${bhExperienceText("Выдели этот текст")}</div>`
      : "";
    return (bhExperienceHtml)`<fieldset class="appearance-color"><legend>${icon ? ic(icon) : ""}${title}</legend>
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
  // Keep field order stable across language changes and reset. A local
  // override lives only in detailColors, including exact black and white.
  const colorFields = {
    mainBackground:"Рабочая область", panel:"Карточки и панели", sidebar:"Боковое меню", divider:"Разделители",
    mainText:"Основной текст", secondaryText:"Вторичный текст", input:"Фон полей ввода", border:"Границы элементов",
    logo:"Логотип", topBar:"Фон верхней панели", topBarIcons:"Значки верхней панели", coverIcon:"Значок загрузки обложки",
    activeLabel:"Текст и значок активной вкладки", inactiveLabel:"Текст и значок неактивной вкладки", tabIndicator:"Подчёркивание вкладки", focus:"Рамка фокуса",
    button:"Фон обычных кнопок", primaryButton:"Фон главных кнопок", deleteButton:"Фон кнопок удаления", toggle:"Фон переключателя",
    buttonInk:"Текст обычных кнопок", primaryInk:"Текст главных кнопок", deleteInk:"Текст кнопок удаления", toggleInk:"Бегунок переключателя",
    hover:"Цвет при наведении", choice:"Цвет при выборе", pressed:"Цвет при нажатии", highlight:"Фон выделенного текста",
    hoverText:"Текст при наведении", choiceText:"Текст при выборе", pressedText:"Текст при нажатии", highlightInk:"Выделенный текст",
    slider:"Ползунок памяти", scrollbar:"Полоса прокрутки", starIcon:"Звезда вне избранного", starFavorite:"Звезда в избранном",
    progress:"Полоса загрузки", coopOnline:"Активное соединение", coopOffline:"Ожидание соединения", coopError:"Ошибки и предупреждения лобби",
    coopCard:"Карточки лобби", coopInvite:"Фон приглашения", coopIcon:"Значки лобби", coopArrow:"Стрелки лобби",
    sceneBackground:"Фон 3D-сцены", sceneShadow:"Тень персонажа", sceneButton:"Кнопки 3D-модели", sceneButtonInk:"Текст кнопок 3D-модели"
  };
  const iconFields = {
    iconMods:["Моды","plug"],iconShaders:["Шейдеры","sun"],iconResources:["Ресурс-паки","texture"],
    iconNotifications:["Точка уведомлений","bell"], iconMaps:["Карты","world"],iconDatapacks:["Датапаки","puzzle"],iconErrors:["Ошибки сборки","pulse"]
  };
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
  function saveColor(input, immediate = false) {
    const key = input.dataset.colorHex, hex = window.AppearanceColors.normalizeHex(input.value);
    input.setCustomValidity(hex ? "" : window.BlockHarborLanguage.text("Укажи HEX-код: #RRGGBB, например #24303A."));
    input.setAttribute("aria-invalid", String(!hex));
    if (!hex) return;
    DownloadDock.clearAlert("color");
    if (key === "logo") {
      document.querySelector("#logoPopover .appearance-inherit").disabled = false;
      return Classic.pickLogo(hex, immediate);
    }
    return changeAppearance({detailColors: {...currentPreferences().detailColors, [key]: hex}}, immediate);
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
    const sample=button.closest("fieldset").querySelector("legend svg");
    // The bell inherits the window controls’ colour. Its dot uses the live palette.
    if (sample && key !== "iconNotifications") sample.style.color=color;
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
  function closeColorPicker(restoreFocus = false, commit = true) {
    if (!colorPopover) return;
    const {button, panel, key, observer} = colorPopover;
    colorPopover = null;
    observer?.disconnect();
    endColorDrag();
    if (commit && key === "logo") Classic.flushLogo();
    if (panel.hasAttribute("popover")) {
      if (panel.matches(":popover-open")) panel.hidePopover();
      panel.removeAttribute("popover");
    }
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
    const anchor = button.getBoundingClientRect();
    const height = window.innerHeight;
    const bar = document.getElementById("windowBar")?.getBoundingClientRect().bottom || 0;
    const padding = 12, minY = Math.max(0,bar) + padding;
    if (!anchor.width || !anchor.height || anchor.bottom < bar || anchor.top > height) return closeColorPicker();
    // Match the fractional border box before measuring the wrapped title and
    // controls. Use the larger side as a cap so neither side covers the field.
    const gap = 8, below = anchor.bottom + gap, above = anchor.top - gap;
    const spaceBelow = height - padding - below, spaceAbove = above - minY;
    panel.style.width = anchor.width + "px";
    panel.style.maxHeight = Math.max(0, spaceBelow, spaceAbove) + "px";
    // Earlier WebView2 builds give fixed descendants of containment contexts
    // a local origin. Measure the offset instead of assuming the page origin.
    const popup = panel.getBoundingClientRect();
    const dx = popup.left - (parseFloat(panel.style.left) || 0);
    const dy = popup.top - (parseFloat(panel.style.top) || 0);
    const y = popup.height <= spaceBelow || spaceBelow >= spaceAbove ? below : above - popup.height;
    panel.style.left = anchor.left - dx + "px";
    panel.style.top = y - dy + "px";
  }
  function toggleColorPicker(button) {
    if (colorPopover?.button === button) return closeColorPicker();
    closeColorPicker();
    const key = button.dataset.colorPicker, panel = document.querySelector(`#${key}Popover`);
    paintColorPicker(key, button.dataset.colorValue);
    panel.style.left = panel.style.top = "0px";
    panel.hidden = false;
    button.setAttribute("aria-expanded", "true");
    // Keep the editor in its original form, but outside clipping and stacking
    // contexts. Older WebView2 hosts use the fixed-position fallback above.
    if (panel.showPopover) {
      panel.setAttribute("popover", "manual");
      try { panel.showPopover(); } catch { panel.removeAttribute("popover"); }
    }
    panel.scrollTop = 0;
    const observer = window.ResizeObserver ? new ResizeObserver(positionColorPicker) : null;
    colorPopover = {key, button, panel, observer};
    observer?.observe(button);
    observer?.observe(panel);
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
  document.addEventListener("click", event => {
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
    if (colorDrag?.pointerId === event.pointerId) {
      const key = colorDrag.key;
      endColorDrag();
      if (key === "logo") Classic.flushLogo();
    }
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
  document.addEventListener("input", event => {
    const input = event.target, axis = input.dataset.colorAxis;
    if (!["h", "s", "v"].includes(axis)) return;
    const key = input.closest("[data-color-popover]")?.dataset.colorPopover;
    if (key && colorModels.has(key)) applyColorModel(key, {...colorModels.get(key), [axis]: Number(input.value)});
  });

  document.addEventListener("input", previewColors);
  document.addEventListener("change", e => {
    if (e.target.dataset.colorAxis && e.target.closest("#logoPopover")) Classic.flushLogo();
    if (!e.target.dataset.colorHex) return;
    const value = AppearanceColors.normalizeHex(e.target.value);
    if (value) { e.target.value = value.toUpperCase(); saveColor(e.target, true); }
    else DownloadDock.warn(e.target.validationMessage,"color");
  });
  box.addEventListener("click", event => {
    const reset=event.target.closest(".appearance-inherit");
    if (!reset) return;
    const detailColors = {...Classic.pref.detailColors};
    delete detailColors[reset.dataset.detail];
    closeColorPicker(true, false);
    changeAppearance({detailColors},true);
  });

  const desktop = kind => invoke("desk",{op:{kind}});
  const themeActions=[$p("#exportTheme"),$p("#importTheme")];
  const themeErrors={
    themeDialog:"Не удалось открыть окно выбора файла.",
    themeRead:"Не удалось прочитать файл оформления.",
    themeWrite:"Не удалось сохранить файл оформления.",
    themeSize:"Файл оформления больше 16 КиБ.",
    themeExists:"Файл уже существует. Выбери другое имя.",
    themeJson:"Не удалось прочитать JSON. Проверь файл оформления.",
    themeVersion:"Эта версия оформления не поддерживается.",
    themeStructure:"Неверная структура файла оформления.",
    themeColors:"Проверь названия и значения цветов в файле.",
    themeScale:"Недопустимый масштаб текста в файле.",
    themeFont:"Недопустимое название шрифта в файле.",
    themeApply:"Не удалось применить оформление. Прежние настройки сохранены.",
    themeChanged:"Оформление изменилось. Загрузи файл ещё раз."
  };
  async function transferTheme(load) {
    if (themeActions[0].disabled) return;
    const origin=document.activeElement;
    closeColorPicker();
    for (const button of themeActions) button.disabled=true;
    DownloadDock.clearAlert("theme");
    DownloadDock.clearAlert("themeSuccess");
    try {
      await Classic.localePreference;
      const current=Classic.themeFile();
      if (!load) {
        if (await invoke("hub",{op:{kind:"exportTheme",theme:current}}))
          DownloadDock.warn("Оформление сохранено в файл.","themeSuccess");
        return;
      }
      const file=await invoke("hub",{op:{kind:"openTheme"}});
      if (file===null) return;
      let missing="";
      if (file.fontFamily) {
        // The picker also contains fallback suggestions and previously
        // selected names. Only the native inventory proves installation.
        const names=await desktop("fonts").catch(()=>null);
        const name=file.fontFamily.toLowerCase();
        const match=Array.isArray(names) && names.find(item=>item.toLowerCase()===name);
        if (!match) missing=file.fontFamily;
        file.fontFamily=match || "";
      }
      // The file dialog and font lookup may take time. Suspend only the
      // appearance controls, and only for the final database transaction.
      const controls=[...document.querySelectorAll(".appearance-colors,.appearance-options,#seasonChoices,#harborMotion")].filter(el=>!el.inert);
      for (const el of controls) el.inert=true;
      try { await Classic.applyTheme(file,JSON.stringify(current)); }
      finally { for (const el of controls) el.inert=false; }
      const tr=key=>window.BlockHarborLanguage.text(key);
      const message=missing
        ? tr("Шрифт не найден")+" «"+missing+"». "+tr("Используется системный шрифт.")
        : tr("Оформление применено.");
      DownloadDock.warn(message,"themeSuccess");
    } catch (error) {
      const code=String(error?.message || error);
      DownloadDock.warn(themeErrors[Object.hasOwn(themeErrors,code) ? code : load ? "themeApply" : "themeWrite"],"theme");
    } finally {
      for (const button of themeActions) button.disabled=false;
      if (themeActions.includes(origin) && document.activeElement===document.body && origin.getClientRects().length)
        origin.focus({preventScroll:true});
    }
  }
  themeActions[0].onclick=()=>transferTheme(false);
  themeActions[1].onclick=()=>transferTheme(true);
  const storage = bindStorage(desktop);
  const font = $("#uiFont"), ram=$("#ram"), sidebarArt=$("#sidebarArt");
  const resolution=$("#windowResolution"), dimensions=$("#windowDimensions");
  const width=$("#windowWidth"), height=$("#windowHeight");
  const sizeKey="bh.launcherSize.420";
  let launcherSize={width:0,height:0};
  try {
    const saved=JSON.parse(localStorage.getItem(sizeKey));
    if (saved && Number.isInteger(saved.width) && Number.isInteger(saved.height)
        && saved.width>=640 && saved.width<=16384 && saved.height>=360 && saved.height<=8640) launcherSize=saved;
  } catch {}
  let lastSize, resizeQueue=Promise.resolve(), change=0;
  function syncResolution(size) {
    const key=size?.width ? size.width+"x"+size.height : "auto";
    if(lastSize===key) return;
    lastSize=key;
    resolution.value=[...resolution.options].some(o=>o.value===key) ? key : "manual";
    dimensions.hidden=resolution.value!=="manual";
    if(size?.width) {
      width.value=size.width;
      height.value=size.height;
    }
  }
  function storeSize(w,h) {
    lastSize=w ? w+"x"+h : "auto";
    const id=++change, next={width:w,height:h};
    resizeQueue=resizeQueue.then(async()=>{
      if (change!==id) return;
      try {
        await invoke("desk",{op:{kind:"launcherSize",...next}});
        launcherSize=next;
        if(w) localStorage.setItem(sizeKey,JSON.stringify(next));
        else localStorage.removeItem(sizeKey);
        DownloadDock.clearAlert("resolution");
      } catch(error) {
        if(change!==id) return;
        lastSize=null;
        syncResolution(launcherSize);
        DownloadDock.warn(String(error?.message||error),"resolution");
      }
    });
  }
  resolution.onchange=()=>{
    dimensions.hidden=resolution.value!=="manual";
    if(resolution.value==="auto") return storeSize(0,0);
    if(dimensions.hidden) {
      const [w,h]=resolution.value.split("x").map(Number);
      width.value=w;
      height.value=h;
      return storeSize(w,h);
    }
    width.select();
    width.onchange();
  };
  width.onchange=height.onchange=()=>{
    const field=[width,height].find(el=>!el.validity.valid);
    if (field) return DownloadDock.warn(field.validationMessage,"resolution");
    DownloadDock.clearAlert("resolution");
    storeSize(width.valueAsNumber,height.valueAsNumber);
  };
  $("#installationDirectory").onclick=event=>event.currentTarget.select();
  const move = $("#changeDirectory"), pathState = $("#directoryStatus");
  move.onclick=async()=>{
    if (move.disabled) return;
    move.disabled=true;
    DownloadDock.clearAlert("directory");
    pathState.hidden=true;
    pathState.textContent="";
    let restarting=false;
    try {
      await finishSeason();
      restarting=await desktop("changeDirectory")===true;
      if (restarting) {
        pathState.textContent="Переносим лаунчер…";
        pathState.hidden=false;
      }
    } catch(error) {
      DownloadDock.warn(error,"directory");
    } finally { move.disabled=restarting; }
  };
  let nativeLoaded=false;
  const buttons = [...box.querySelectorAll("[data-pref-tab]")];
  function updates() {
    const target=$p("[data-pref-panel=downloads]");
    Maintenance.embed(page==="settings" && !target.hidden ? target : null);
    storage.sync(page==="settings" && !$p("#storagePanel").hidden);
  }
  function tab(name) {
    closeColorPicker();
    if (name==="support") mountCommunityRanks();
    for(const button of buttons) {
      const current=button.dataset.prefTab===name;
      button.setAttribute("aria-selected",String(current));
      button.tabIndex=current?0:-1;
      if(current) $("#settingsPanel").setAttribute("aria-labelledby",button.id);
    }
    for(const panel of box.querySelectorAll("[data-pref-panel]")) panel.hidden=panel.dataset.prefPanel!==name;
    updates();
  }
  buttons.forEach((button,index)=>{
    button.onclick=()=>tab(button.dataset.prefTab);
    button.onkeydown=e=>{
      const n=buttons.length, step=document.dir==="rtl"?-1:1;
      const next={ArrowLeft:(index+n-step)%n,ArrowRight:(index+step)%n,Home:0,End:n-1}[e.key];
      if(next===undefined) return;
      e.preventDefault();
      buttons[next].click();
      buttons[next].focus();
    };
  });
  tab("general");
  if("HTMLSelectedContentElement" in window) {
    for(const select of [font,$("#uiLanguage"),resolution,sidebarArt,$("#typeScale")]) {
      const holder=document.createElement("button");
      holder.type="button";
      const caption=document.createElement("selectedcontent");
      // The source option owns translation. A native copy may keep an old
      // translation or clone the popup's scrolling spans into the field.
      caption.setAttribute("data-user-text","");
      holder.append(caption);
      select.prepend(holder);
      const syncCaption=()=>{
        const label=select.selectedOptions[0]?.label ?? "";
        if (caption.childElementCount || caption.textContent!==label) caption.textContent=label;
      };
      new MutationObserver(syncCaption).observe(select,{subtree:true,childList:true,characterData:true});
      syncCaption();
    }
  }
  // The theme already applies to the document. Mount the colour
  // editors only when their page becomes visible, using the newest values.
  let pendingPalette;
  function sync(details,pref) {
    if (page!=="settings") { pendingPalette=details; return; }
    pendingPalette=null;
    const grid=$p(".appearance-colors");
    const icons=$p("#dashboardIcons");
    const loaded=!!grid.children.length;
    if (!loaded) {
      grid.innerHTML=Object.entries(colorFields).map(([key,label])=>
        colorField(key,label,details,!!pref.detailColors?.[key])).join("");
    }
    if(icons && !icons.children.length) {
      icons.innerHTML=Object.entries(iconFields).map(([k,[title,icon]])=>
        colorField(k,title,details,!!pref.detailColors?.[k],icon)).join("") +
        `<button type="button" class="btn" id="resetIcons" aria-describedby="iconsTitle">${ic("refresh")}${bhExperienceText("По умолчанию")}</button>`;
      icons.querySelector("#resetIcons").onclick=()=>{
        closeColorPicker(false,false);
        const detailColors={...currentPreferences().detailColors};
        for (const key of Object.keys(iconFields)) delete detailColors[key];
        changeAppearance({detailColors},true);
      };
      mountColorPickers();
    } else if (!loaded) mountColorPickers();
    if (loaded) syncDetails(details,pref.detailColors);
    const family=pref.fontFamily || "";
    if(family && ![...font.options].some(o=>o.value===family)) font.add(new Option(family,family));
    font.value=family;
    sidebarArt.value=pref.sidebarArt===false ? "hide" : "show";
    if(!lastSize) syncResolution(launcherSize);
  }
  function fonts(names) {
    const known=new Set([...font.options].map(o=>o.value));
    const list=document.createDocumentFragment();
    for(const name of names) if(!known.has(name)) list.append(new Option(name,name));
    font.append(list);
  }
  function native() {
    if(nativeLoaded) return;
    nativeLoaded=true;
    fonts(["Segoe UI","Arial","Calibri","Tahoma","Verdana","Consolas","Georgia","Times New Roman"]);
    if(!window.__BH_DESK) return;
    desktop("fonts").then(fonts).catch(report);
    desktop("installationDirectory").then(path=>{
      if(typeof path==="string" && path) $("#installationDirectory").value=path;
    }).catch(report);
    desktop("installed").then(storage.installed).catch(report);
  }
  sidebarArt.onchange=()=>changeAppearance({sidebarArt:sidebarArt.value==="show"},true);
  font.onchange=()=>changeAppearance({fontFamily:font.value},true);
  function render() {
    updates();
    if(page!=="settings" || !model) {
      closeColorPicker();
      return;
    }
    if (pendingPalette) sync(pendingPalette, Classic.pref);
    native();
    ram.disabled=interfaceLocked();
    ram.max=String(Math.max(1024,model.maxMemoryMb || 6144));
    if(!ram.matches(":active")) ram.value=model.memoryMb;
    $("#ramReset").disabled=ram.disabled || model.autoMemory;
    showMemory();
  }
  function showMemory() {
    const pct=(ram.valueAsNumber-Number(ram.min))/Math.max(1,ram.max-ram.min);
    ram.style.setProperty("--fill",pct*100+"%");
    const value=(ram.valueAsNumber/1024)+" "+(window.BlockHarborLanguage?.text("ГБ") || "ГБ");
    $("#ramValue").value=value;
    ram.setAttribute("aria-valuetext",value);
  }
  async function storeMemory(memoryMb) {
    if(memoryMb===(model.autoMemory?0:model.memoryMb)) return;
    try { await commit("preferences",{nickname:model.nickname,memoryMb}); }
    catch(error){ram.value=model.memoryMb; showMemory(); report(error);}
  }
  ram.oninput=showMemory;
  ram.onchange=()=>storeMemory(ram.valueAsNumber);
  $("#ramReset").onclick=()=>storeMemory(0);
  window.addEventListener("bhLanguage",showMemory);
  $("#openWebsite").onclick=()=>desktop("website").catch(report);
  $("#openTelegram").onclick=()=>desktop("telegram").catch(report);
  return {sync,render,tab};
}
// Apply the saved theme and font on Home as usual. Only the settings
// editor itself can wait. No promise or network request on navigation.
window.Preferences19 = (() => {
  let editor, latest;
  function open() {
    if (!editor) {
      editor = bindSettings();
      if (latest) editor.sync(latest, Classic.pref);
      latest = null;
    }
    return editor;
  }
  return {
    sync(details,pref) {
      if (editor) editor.sync(details,pref);
      else latest=details;
    },
    render() {
      if (page==="settings") open().render();
      else editor?.render();
    },
    tab(name) { open().tab(name); }
  };
})();
window.Preferences19.render();
if (model) Classic.colors();
