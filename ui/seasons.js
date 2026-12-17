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
      '<div class="season-head"><h3 id="seasonTitle">' + text("Время года") + '</h3>' +
      '<button type="button" class="season-auto" data-experience="season" data-season-choice="auto" aria-pressed="false">' +
      '<svg aria-hidden="true" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.7" fill="none" stroke-linecap="round">' +
      '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M7 3v4m10-4v4M3 10h18m-13 5h3m3 0h2"/></svg>' +
      text("Авто") + '<span data-season-today></span></button></div>' +
      '<div class="season-choices">' + keys.map(card).join("") + '</div></section>';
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
  function sync(choice, redraw) {
    if (!listening) {
      window.addEventListener("focus", checkDate);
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
      button.setAttribute("aria-pressed", String(pick === value));
      const canvas = button.querySelector("canvas");
      if (canvas && !canvas.dataset.drawn) {
        window.HarborArt.draw(canvas, value, true);
        canvas.dataset.drawn = "1";
      }
    }
    const label = document.querySelector("[data-season-today]");
    if (label) label.textContent = pick === "auto" ? " · " + text(names[season]) : "";
    const welcome = document.querySelector(".welcome-panel");
    if (welcome && !welcome.querySelector("#harborScene")) {
      const art = document.createElement("div");
      art.className = "hero season-welcome";
      art.setAttribute("aria-hidden", "true");
      const panorama = document.createElement("canvas");
      panorama.id = "harborScene";
      art.appendChild(panorama);
      welcome.prepend(art);
    }
    const hero = document.querySelector(".hero");
    if (hero && !hero.querySelector(".season-air")) {
      const air = document.createElement("div");
      air.className = "season-air";
      air.setAttribute("aria-hidden", "true");
      for (let i = 0; i < 16; i++) {
        const flake = document.createElement("i");
        flake.style.setProperty("--x", ((i * 23 + 7) % 101) + "%");
        flake.style.setProperty("--time", (8 + (i * 7) % 9) + "s");
        flake.style.setProperty("--delay", (-((i * 863) % 7500) / 1000) + "s");
        air.appendChild(flake);
      }
      hero.appendChild(air);
    }
    if (changed && hero) window.drawHarbor(hero.querySelector("#harborScene"));
    let shore = document.querySelector(".season-shore");
    const footer = document.querySelector("aside .aside-bottom");
    if (footer && !shore) {
      shore = document.createElement("canvas");
      shore.className = "season-shore";
      shore.setAttribute("aria-hidden", "true");
      shore.width = 192;
      shore.height = 92;
      footer.before(shore);
    }
    if (shore && shore.dataset.drawn !== season) {
      window.HarborArt.shore(shore, season);
      shore.dataset.drawn = season;
    }
  }
  return {current, selected, palette, panel, sync};
});
