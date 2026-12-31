/* Development preview. The choice is the only value saved, never its derived colors. */
((root, factory) => {
  const seasons = factory();
  if (typeof module === "object" && module.exports) module.exports = seasons;
  else {
    root.HarborSeasons = seasons;
    // Before parsing the body, use the exact same palette as the settings UI.
    // No timer, extra fetch, hidden body or dependency on the first state call.
    const html = root.document?.documentElement;
    if (html?.dataset?.openingPalette && root.AppearanceColors) {
      const prefs = JSON.parse(html.dataset.openingPalette);
      html.dataset.season = seasons.current(prefs.season);
      root.AppearanceColors.apply(seasons.palette(prefs, html.dataset.season));
      html.style.fontSize = (15 * (prefs.scale || 100) / 100) + "px";
      delete html.dataset.openingPalette;
    }
  }
})(globalThis, () => {
  "use strict";
  const names = {winter: "Зима", spring: "Весна", summer: "Лето", autumn: "Осень"};
  const keys = Object.keys(names);
  const themes = {
    winter: ["#0d1520", "#182534", "#98dcff", "#eef7ff"],
    spring: ["#18151e", "#282130", "#ffbbd4", "#fff3f8"],
    summer: ["#101516", "#192021", "#c5f478", "#f1f3ec"],
    autumn: ["#191411", "#2b211c", "#ffbb73", "#fff3e5"],
  };
  const selected = value => keys.includes(value) ? value : "auto";
  const current = (value, date = new Date()) => selected(value) !== "auto" ? value
    : keys[Math.floor(((date.getMonth() + 1) % 12) / 3)];
  function palette(preferences, season = current(preferences.season)) {
    if (season === "summer") return preferences;
    const p = {...preferences};
    const fields = ["themeColor", "surfaceColor", "accentColor", "textColor"];
    // Retain migrated custom palettes as well as all per-control overrides.
    if (p.theme && p.theme !== "dark" || fields.slice(0, 2).some((k, i) =>
        p[k] && p[k].toLowerCase() !== themes.summer[i])) return p;
    fields.forEach((key, i) => {
      if (!p[key] || p[key].toLowerCase() === themes.summer[i]) p[key] = themes[season][i];
    });
    return p;
  }

  const text = key => globalThis.BlockHarborI18n?.text(key) ?? key;
  function panel() {
    const card = season => '<button type="button" class="season-choice" data-experience="season" data-season-choice="' +
      season + '" aria-pressed="false"><canvas width="384" height="184" aria-hidden="true"></canvas>' +
      '<span class="season-caption">' + text(names[season]) + '<i aria-hidden="true"></i></span></button>';
    return '<section class="panel settings-card season-settings" aria-labelledby="seasonTitle">' +
      '<div class="season-head"><div class="season-tabs" role="tablist" aria-label="Фон главной страницы">' +
      '<button id="seasonTitle" type="button" role="tab" aria-selected="true" aria-controls="seasonPresets"><span class="tab-label">Время года</span></button>' +
      '<button id="customTitle" type="button" role="tab" aria-selected="false" aria-controls="customBackdrop" tabindex="-1"><span class="tab-label">Свой фон</span></button>' +
      '<button id="iconsTitle" type="button" role="tab" aria-selected="false" aria-controls="dashboardIcons" tabindex="-1"><span class="tab-label">Иконки</span></button></div>' +
      '<button type="button" class="season-auto" data-experience="season" data-season-choice="auto" aria-pressed="false">' +
      '<svg aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round">' +
      '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 3v4m10-4v4M3 10h18m-13 5h3m3 0h2"/></svg>' +
      text("Авто") + '<span data-season-today></span></button></div>' +
      '<div class="season-choices" id="seasonPresets" role="tabpanel" aria-labelledby="seasonTitle">' + keys.map(card).join("") + '</div>' +
      '<div id="dashboardIcons" role="tabpanel" aria-labelledby="iconsTitle" hidden></div>' +
      '<div id="customBackdrop" role="tabpanel" aria-labelledby="customTitle" hidden>' +
      '<div class="backdrop-box"><div id="backdropPreview" hidden></div>' +
      '<div id="backdropBlank">' +
      '<svg class="backdrop-outline" aria-hidden="true" focusable="false" fill="none">' +
      '<rect x="1" y="1" rx="10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-dasharray="5 6"/></svg>' +
      ic("image") + '<bdi id="backdropFormats" dir="ltr">GIF, PNG, JPG, WebP</bdi></div>' +
      '<div id="backdropActions" class="actions backdrop-tools">' +
      '<button id="backdropPick" class="btn main" type="button">' + ic("upload") + '<span>Выбрать файл</span></button>' +
      '<button id="backdropEdit" class="btn" type="button" hidden>' + ic("pencil") + '<span>Кадрировать</span></button>' +
      '<button id="backdropRemove" class="btn danger" type="button" hidden>' + ic("trash") + '<span>Удалить</span></button>' +
      '</div></div>' +
      '<div id="backdropCommit" class="actions backdrop-tools" hidden>' +
      '<button id="backdropCancel" class="btn" type="button">Отмена</button>' +
      '<button id="backdropSave" class="btn main" type="button">' + ic("check") + '<span>Сохранить</span></button></div>' +
      '<div id="backdropCrop" hidden>' +
      '<span id="backdropHint">Перемести изображение мышью или стрелками.</span>' +
      '<div class="backdrop-scale"><input id="backdropZoom" type="range" min="100" max="400" step="1" value="100" aria-label="Масштаб изображения">' +
      '<output id="backdropScale" for="backdropZoom" dir="ltr">100%</output>' +
      '<button type="button" id="backdropReset" class="tool" aria-label="Сбросить кадрирование">' + ic("restore") + '</button></div></div>' +
      '<input type="file" id="backdropFile" accept=".gif,.png,.jpg,.jpeg,.webp" hidden>' +
      '</div></section>';
  }

  let timer, latest, refresh, listening = false;
  function checkDate() {
    if (!refresh || latest !== "auto") return;
    if (document.documentElement.dataset.season !== current(latest)) refresh();
    else schedule();
  }
  function schedule() {
    clearTimeout(timer);
    if (latest !== "auto") return;
    // Re-evaluate after sleep or a time-zone change as well as at local midnight.
    const next = new Date();
    next.setHours(24, 0, 0, 50);
    timer = setTimeout(checkDate, Math.min(3600000, Math.max(100, next.getTime() - Date.now())));
  }
  // The settings thumbnails are not part of the initial scene. Wait for
  // pointer/keyboard intent or a direct navigation before loading any other
  // season. One observer also handles programmatic navigation.
  const previews = [];
  let previewScheduled = false, previewWanted = false, watchSettings;
  function requestPreviews() {
    if (previewWanted) return;
    previewWanted=true;
    watchSettings?.disconnect();
    watchSettings=null;
    const target=document.querySelector('[data-view="settings"]');
    target?.removeEventListener("pointerenter",requestPreviews);
    target?.removeEventListener("focus",requestPreviews);
    if (previews.length && !previewScheduled) schedulePreview();
  }
  function awaitSettings() {
    if (previewWanted) return schedulePreview();
    if (watchSettings) return;
    const panel=document.getElementById("settings");
    if (!panel?.hidden) return requestPreviews();
    const target=document.querySelector('[data-view="settings"]');
    target?.addEventListener("pointerenter",requestPreviews);
    target?.addEventListener("focus",requestPreviews);
    watchSettings=new MutationObserver(()=>{if (!panel.hidden) requestPreviews();});
    watchSettings.observe(panel,{attributes:true,attributeFilter:["hidden"]});
  }
  let artworkObserver;
  function trackArtwork(canvas) {
    artworkObserver ??= new ResizeObserver(entries => {
      for (const {target, contentRect} of entries) {
        if (!target.isConnected || !contentRect.width || !contentRect.height) continue;
        const scale = Math.min(window.devicePixelRatio || 1, 2048/contentRect.width, 1024/contentRect.height);
        const w = Math.max(1, Math.round(contentRect.width * scale));
        const h = Math.max(1, Math.round(contentRect.height * scale));
        if (target.width === w && target.height === h) continue;
        target.width = w;
        target.height = h;
        const choice = target.parentElement.dataset.seasonChoice;
        if (choice) window.HarborArt.draw(target, choice, true);
        else if (target.dataset.drawn) window.HarborArt.shore(target, target.dataset.drawn, true);
      }
    });
    artworkObserver.observe(canvas);
  }
  function schedulePreview() {
    previewScheduled = true;
    const run = async () => {
      const item = previews.shift();
      if (item?.canvas.isConnected) {
        if (window.__BH_ART != null) await window.HarborArt.prime(item.value);
        window.HarborArt.draw(item.canvas, item.value, true);
        item.canvas.dataset.drawn = "1";
        trackArtwork(item.canvas);
      }
      previewScheduled = false;
      if (previews.length) schedulePreview();
    };
    requestAnimationFrame(() => {
      if (window.requestIdleCallback) requestIdleCallback(run,{timeout:350});
      else setTimeout(run,16);
    });
  }
  function sync(choice, redraw) {
    if (!listening) {
      window.addEventListener("focus", checkDate);
      window.addEventListener("harbor-pixel-ratio", () => {
        if (!artworkObserver) return;
        artworkObserver.disconnect();
        for (const canvas of document.querySelectorAll(".season-shore,.season-choice canvas[data-drawn]"))
          trackArtwork(canvas);
      });
      window.addEventListener("pageshow", checkDate);
      document.addEventListener("visibilitychange", checkDate);
      listening = true;
    }
    const pick = selected(choice), season = current(pick);
    refresh = redraw;
    const html = document.documentElement, changed = season !== html.dataset.season;
    if (latest !== pick || changed) {
      latest = pick;
      html.dataset.season = season;
      schedule();
    }
    for (const button of document.querySelectorAll("[data-season-choice]")) {
      const value = button.dataset.seasonChoice;
      // Auto stays pressed while the dot follows the season in use.
      button.setAttribute("aria-pressed", String(pick === value));
      if (value === season) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
      const canvas = button.querySelector("canvas");
      if (canvas && !canvas.dataset.drawn && !canvas.dataset.scheduled) {
        canvas.dataset.scheduled = "1";
        previews.push({canvas,value});
      }
    }
    if (previews.length && !previewScheduled) awaitSettings();
    const label = document.querySelector("[data-season-today]");
    if (label) label.textContent = pick === "auto" ? " · " + text(names[season]) : "";
    // A ResizeObserver paints the very first scene with the final layout.
    // Redraw existing canvases here for a manual season switch at fixed size.
    const scene = document.getElementById("harborScene");
    if (changed && (scene?.dataset.panorama || scene?.dataset.pendingScene)) window.drawHarbor(scene);
    syncShore(season);
  }
  let shoreVisible = true;
  function showShore(visible) {
    if (shoreVisible === visible) return;
    shoreVisible = visible;
    syncShore(document.documentElement.dataset.season);
  }
  function syncShore(season) {
    let shore = document.querySelector(".season-shore");
    const footer = document.querySelector("aside .aside-bottom");
    if (footer && !shore) {
      shore = document.createElement("canvas");
      shore.className = "season-shore";
      shore.setAttribute("aria-hidden", "true");
      shore.width = 192;
      shore.height = 92;
      footer.before(shore);
      trackArtwork(shore);
    }
    if (!shore) return;
    if (shore.hidden === shoreVisible) {
      shore.hidden = !shoreVisible;
      if (shore.hidden) for (const fade of shore.getAnimations()) fade.cancel();
    }
    if (shoreVisible && season && shore.dataset.drawn !== season) {
      window.HarborArt.shore(shore, season);
      shore.dataset.drawn = season;
    }
  }
  return {current, selected, palette, panel, sync, showShore};
});
