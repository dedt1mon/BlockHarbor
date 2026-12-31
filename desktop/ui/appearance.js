/* User-selected colors. The small pure resolver is shared by the UI and tests. */
(function (root, factory) {
  const colors = factory();
  if (typeof module === "object" && module.exports) module.exports = colors;
  if (root) root.AppearanceColors = colors;
})(typeof window === "object" ? window : null, () => {
  "use strict";
  const legacyThemes = {dark: "#101516", midnight: "#0e1523", violet: "#191420", light: "#edf1f4"};
  const legacyAccents = {green: "#c5f478", blue: "#9bcaff", purple: "#c6afff", orange: "#ffc285", rose: "#ffabc5"};
  const lightAccents = {green: "#36703c", blue: "#235eae", purple: "#7146af", orange: "#965017", rose: "#a43b66"};
  // Preserve the original surfaces when that background is selected. Accent
  // colors and their contrast still follow the user's independent color field.
  const standardSurfaces = {
    "--bg": "#101516", "--side": "#121819", "--card": "#192021", "--card2": "#1d2626",
    "--text": "#f1f3ec", "--muted": "#9ba9a5", "--line": "#2b3434",
    "--control-border": "#3a4642", "--control-fill": "#101717", "--control-hover": "#52615b",
    "--scrollbar-thumb": "#59695d", "--button-fill": "#273131", "--button-hover": "#303b38",
    "--code-fill": "#0f1515", "--backdrop": "#060c0cd9",
  };
  function normalizeHex(value) {
    if (typeof value !== "string") return null;
    let hex = value.trim().replace(/^#/, "");
    if (/^[a-f\d]{3}$/i.test(hex)) hex = [...hex].map(x => x + x).join("");
    return /^[a-f\d]{6}$/i.test(hex) ? "#" + hex.toLowerCase() : null;
  }
  function rgb(hex) { return [1, 3, 5].map(start => parseInt(hex.slice(start, start + 2), 16)); }
  function hexToHsv(value, previousHue = 0) {
    const hex = normalizeHex(value);
    if (!hex) return null;
    const [r, g, b] = rgb(hex).map(channel => channel / 255);
    const high = Math.max(r, g, b), low = Math.min(r, g, b), delta = high - low;
    // Gray and black have no hue of their own. Retain the user's last hue so
    // moving away from either edge of the square does not jump back to red.
    let h = Number.isFinite(previousHue) ? previousHue : 0;
    if (delta) {
      if (high === r) h = 60 * (((g - b) / delta) % 6);
      else if (high === g) h = 60 * ((b - r) / delta + 2);
      else h = 60 * ((r - g) / delta + 4);
    }
    return {h: ((h % 360) + 360) % 360, s: high ? delta / high * 100 : 0, v: high * 100};
  }
  function hsvToHex({h, s, v}) {
    if (![h, s, v].every(Number.isFinite)) return null;
    h = ((h % 360) + 360) % 360 / 60;
    s = Math.max(0, Math.min(100, s)) / 100;
    v = Math.max(0, Math.min(100, v)) / 100;
    const chroma = v * s, x = chroma * (1 - Math.abs(h % 2 - 1)), m = v - chroma;
    const channels = [[chroma, x, 0], [x, chroma, 0], [0, chroma, x], [0, x, chroma], [x, 0, chroma], [chroma, 0, x]][Math.floor(h)];
    return "#" + channels.map(channel => Math.round((channel + m) * 255).toString(16).padStart(2, "0")).join("");
  }
  function mix(first, second, amount) {
    const a = rgb(first), b = rgb(second);
    return "#" + a.map((channel, index) => Math.round(channel + (b[index] - channel) * amount).toString(16).padStart(2, "0")).join("");
  }
  function hueShift(accent) {
    const chosen = hexToHsv(accent), reference = hexToHsv(legacyAccents.green);
    // Black, white and gray do not define a hue. Keep the original artwork
    // rather than flattening all three cube faces to one achromatic color.
    return chosen.s ? Math.round((((chosen.h - reference.h + 540) % 360) - 180) * 1000) / 1000 : 0;
  }
  function rotateHue(color, shift) {
    if (!shift) return color;
    const model = hexToHsv(color);
    return hsvToHex({...model, h: model.h + shift});
  }
  function luminance(hex) {
    const c = rgb(hex).map(channel => {
      const value = channel / 255;
      return value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4;
    });
    return c[0] * .2126 + c[1] * .7152 + c[2] * .0722;
  }
  function contrast(first, second) {
    const a = luminance(first), b = luminance(second);
    return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
  }
  function readable(color, backgrounds, minimum = 4.5) {
    const surfaces = Array.isArray(backgrounds) ? backgrounds : [backgrounds];
    const score = candidate => Math.min(...surfaces.map(surface => contrast(candidate, surface)));
    if (score(color) >= minimum) return color;
    const end = score("#ffffff") >= score("#000000") ? "#ffffff" : "#000000";
    if (score(end) < minimum) return end;
    let low = 0, high = 1;
    for (let i = 0; i < 20; i++) {
      const amount = (low + high) / 2;
      if (score(mix(color, end, amount)) >= minimum) high = amount;
      else low = amount;
    }
    return mix(color, end, high);
  }
  function legacyResolve(preferences = {}) {
    return {
      themeColor: normalizeHex(preferences.themeColor) || legacyThemes[preferences.theme] || legacyThemes.dark,
      accentColor: normalizeHex(preferences.accentColor) || (preferences.theme === "light" ? lightAccents : legacyAccents)[preferences.accent] || (preferences.theme === "light" ? lightAccents.green : legacyAccents.green),
    };
  }
  function legacyPalette(preferences) {
    const {themeColor: base, accentColor: accent} = legacyResolve(preferences);
    const neutral = base === standardSurfaces["--bg"] ? standardSurfaces : {};
    const light = contrast("#000000", base) >= contrast("#ffffff", base);
    const text = neutral["--text"] || readable(light ? "#17212a" : "#f1f3ec", base, 7);
    const surface = amount => readable(mix(base, "#ffffff", amount), text, 4.5);
    const side = neutral["--side"] || surface(light ? .4 : .015);
    const card = neutral["--card"] || surface(light ? .7 : .04);
    const card2 = neutral["--card2"] || surface(light ? .25 : .065);
    const surfaces = [base, side, card, card2];
    const accentText = readable(accent, surfaces);
    const muted = readable(mix(text, card, .36), surfaces);
    const danger = readable(light ? "#a63832" : "#ffb5a9", surfaces);
    const warning = readable(light ? "#875c10" : "#e9cd87", surfaces);
    const info = readable(light ? "#2b6178" : "#93cbd9", surfaces);
    const purple = readable(light ? "#6846a4" : "#c5aaef", surfaces);
    const line = neutral["--line"] || mix(card, text, .15), border = mix(card, text, .28);
    const ink = readable("#172119", accent, 7);
    const tint = (color, amount) => readable(mix(card, color, amount), color);
    return {mode: light ? "light" : "dark", colors: {
      "--bg": base, "--side": side, "--card": card, "--card2": card2,
      "--text": text, "--muted": muted, "--line": line,
      "--control-border": border, "--control-fill": surface(light ? .55 : .015),
      "--control-hover": mix(card, text, .4), "--scrollbar-thumb": mix(card, text, .38),
      "--button-fill": surface(light ? .2 : .075), "--button-hover": surface(light ? .1 : .11),
      "--code-fill": mix(base, light ? "#ffffff" : "#000000", .1),
      "--lime": accentText, "--accent-fill": accent, "--accent-rgb": rgb(accent).join(", "),
      "--ink": ink, "--accent-hover": readable(mix(accent, light ? "#000000" : "#ffffff", .09), ink),
      "--selection-fill": readable(mix(card, accentText, .065), [text, accentText]), "--selection-border": mix(line, accentText, .28),
      "--focus-ring": readable(accent, surfaces, 3),
      "--danger-text": danger, "--danger-fill": tint(danger, .08), "--danger-border": mix(line, danger, .35), "--danger-hover": tint(danger, .15),
      "--warning-text": warning, "--warning-fill": tint(warning, .09), "--warning-border": mix(line, warning, .4),
      "--info-text": info, "--info-fill": tint(info, .09),
      "--purple-text": purple, "--purple-fill": tint(purple, .09),
      "--backdrop": mix(base, "#000000", .5) + (light ? "99" : "d9"),
      ...neutral,
    }};
  }
  function resolve(preferences = {}) {
    const previous = legacyPalette(preferences).colors;
    return {
      ...legacyResolve(preferences),
      surfaceColor: normalizeHex(preferences.surfaceColor) || previous["--card"],
      textColor: normalizeHex(preferences.textColor) || previous["--text"],
    };
  }
  function contextualPalette(palette, requestedText) {
    const colors = palette.colors;
    const shift = hueShift(colors["--accent-fill"]);
    const surfaces = [colors["--side"], colors["--card"], colors["--card2"]];
    for (const key of ["warning", "info", "purple"]) {
      const text = readable(rotateHue(colors[`--${key}-text`], shift), surfaces);
      colors[`--${key}-text`] = text;
      colors[`--${key}-fill`] = readable(mix(colors["--card"], text, .09), text);
      if (key === "warning") colors["--warning-border"] = mix(colors["--line"], text, .4);
    }
    // Keep destructive actions outlined and lightly tinted, like the original
    // controls. Their semantic hue remains independent from the accent fill.
    const lightPanels = contrast("#000000", colors["--card"]) >= contrast("#ffffff", colors["--card"]);
    const deletionInk = readable(lightPanels ? "#a63832" : "#ffb5a9", surfaces);
    const deletionFill = readable(mix(colors["--card"], deletionInk, .08), deletionInk);
    const deletionHover = readable(mix(colors["--card"], deletionInk, .15), deletionInk);
    // The original panorama and its left gradient are fixed artwork. Resolve
    // lettering against that fixed dark scene without recoloring the image.
    const heroSurface = "#25372f";
    const heroText = readable(requestedText, [heroSurface, "#344d44"]);
    const brand = ["#3eb866", "#21824a", "#86eb8d"].map(color => rotateHue(color, shift));
    const brandEdge = readable("#ffffff", colors["--side"], 3);
    Object.assign(colors, {
      "--theme-hue-shift": shift + "deg",
      "--brand-left": brand[0], "--brand-right": brand[1], "--brand-top": brand[2],
      "--brand-filter": brand.some(color => contrast(color, colors["--side"]) < 1.5) ? `drop-shadow(0 0 .7px ${brandEdge})` : "none",
      "--delete-fill": deletionFill, "--delete-hover": deletionHover, "--delete-ink": deletionInk,
      "--delete-border": readable(mix(colors["--line"], deletionInk, .35), surfaces, 3),
      "--notification-color": readable("#f76a70", colors["--bg"], 3),
      "--hero-surface": heroSurface, "--hero-text": heroText,
      "--hero-border": mix(heroSurface, heroText, .3),
      "--hero-hover": readable(mix(heroSurface, heroText, .06), heroText),
      "--selection-text": readable(requestedText, colors["--selection-fill"]),
      "--selection-muted": readable(mix(requestedText, colors["--selection-fill"], .36), colors["--selection-fill"]),
    });
    // Main and panel backgrounds are independent choices. A single foreground
    // cannot remain readable on every combination (e.g. gray next to black).
    // Keep both chosen backgrounds exact and resolve text in its actual region.
    const main = {...colors,
      "--text": readable(requestedText, colors["--bg"]),
      "--accent-border": readable(colors["--accent-fill"], [colors["--side"], colors["--card"], colors["--card2"]], 3),
    };
    for (const key of ["muted", "lime", "danger-text", "warning-text", "info-text", "purple-text", "focus-ring"]) {
      main["--" + key] = readable(colors["--" + key], colors["--bg"], key === "focus-ring" ? 3 : 4.5);
    }
    for (const key of ["text", "muted", "lime", "danger-text", "warning-text", "info-text", "purple-text", "focus-ring"]) {
      main["--main-" + key] = main["--" + key];
      main["--panel-" + key] = colors["--" + key];
    }
    return {...palette, colors: main};
  }
  function basePalette(preferences = {}) {
    const previous = legacyPalette(preferences);
    const {themeColor: base, surfaceColor: card, accentColor: accent, textColor: chosenText} = resolve(preferences);
    // Existing installations retain their whole derived palette until these
    // new fields are saved. Explicit choices then remain independent of the
    // main background, even if they match the old automatically chosen HEX.
    if (!normalizeHex(preferences.surfaceColor) && !normalizeHex(preferences.textColor)) return contextualPalette(previous, chosenText);
    const light = contrast("#000000", base) >= contrast("#ffffff", base);
    const lightPanels = contrast("#000000", card) >= contrast("#ffffff", card);
    const classicSurface = card === standardSurfaces["--card"];
    const classicPanels = classicSurface && chosenText === standardSurfaces["--text"];
    // Derive nearby surfaces from the panel color, never from the text slider.
    // This prevents moving text toward black from unexpectedly turning a dark
    // sidebar white. Constrain derived shades to the panel's readable polarity.
    const anchor = lightPanels ? "#000000" : "#ffffff";
    const side = classicSurface ? standardSurfaces["--side"] : readable(mix(card, "#000000", lightPanels ? .035 : .13), anchor);
    const card2 = classicSurface ? standardSurfaces["--card2"] : readable(mix(card, "#ffffff", lightPanels ? .22 : .06), anchor);
    const surfaces = [side, card, card2];
    const text = readable(chosenText, surfaces);
    const panelDefaults = classicPanels ? {...standardSurfaces} : {};
    delete panelDefaults["--bg"];
    delete panelDefaults["--backdrop"];
    const accentText = readable(accent, surfaces);
    const surface = amount => readable(mix(card, "#ffffff", amount), text);
    const muted = readable(mix(text, card, .36), surfaces);
    const line = classicSurface ? standardSurfaces["--line"] : mix(card, anchor, .15);
    const selectionText = readable(lightPanels ? "#17212a" : "#f1f3ec", surfaces);
    const ink = readable("#172119", accent, 7);
    const danger = readable(lightPanels ? "#a63832" : "#ffb5a9", surfaces);
    const warning = readable(lightPanels ? "#875c10" : "#e9cd87", surfaces);
    const info = readable(lightPanels ? "#2b6178" : "#93cbd9", surfaces);
    const purple = readable(lightPanels ? "#6846a4" : "#c5aaef", surfaces);
    const tint = (color, amount) => readable(mix(card, color, amount), color);
    return contextualPalette({mode: light ? "light" : "dark", colors: {
      "--bg": base, "--side": side, "--card": card, "--card2": card2,
      // Preserve readable choices; otherwise adjust only the rendered text.
      // The picker and saved HEX retain the user's original color.
      "--text": text, "--muted": muted, "--line": line,
      "--control-border": mix(card, text, .28), "--control-fill": surface(lightPanels ? .4 : .015),
      "--control-hover": mix(card, text, .4), "--scrollbar-thumb": mix(card, text, .38),
      "--button-fill": surface(lightPanels ? .2 : .075), "--button-hover": surface(lightPanels ? .1 : .11),
      "--code-fill": readable(mix(card, "#000000", .1), text),
      "--lime": accentText, "--accent-fill": accent, "--accent-rgb": rgb(accent).join(", "),
      "--ink": ink, "--accent-hover": readable(mix(accent, lightPanels ? "#000000" : "#ffffff", .09), ink),
      "--selection-fill": readable(mix(card, accentText, .065), [selectionText, accentText]), "--selection-border": mix(line, accentText, .28),
      "--focus-ring": readable(accent, surfaces, 3),
      "--danger-text": danger, "--danger-fill": tint(danger, .08), "--danger-border": mix(line, danger, .35), "--danger-hover": tint(danger, .15),
      "--warning-text": warning, "--warning-fill": tint(warning, .09), "--warning-border": mix(line, warning, .4),
      "--info-text": info, "--info-fill": tint(info, .09),
      "--purple-text": purple, "--purple-fill": tint(purple, .09),
      "--backdrop": classicPanels && base === standardSurfaces["--bg"] ? standardSurfaces["--backdrop"] : mix(base, "#000000", .5) + (light ? "99" : "d9"),
      ...panelDefaults,
    }}, chosenText);
  }
  // Solid buttons have their own ink and hover shade. Keep the general
  // accent and semantic error colors unchanged, even for monochrome choices.
  function buttonPalette(fill) {
    const ink = readable("#172119", fill, 7);
    return {fill, ink, hover: readable(mix(fill, ink, .09), ink)};
  }
  // Limit each endpoint's ink blend to a safe part of the fill transition.
  // Bound every intermediate RGB channel, including mixed-hue gradients.
  // This runs once per palette, never in a frame callback.
  function playInkRate(fill, other, ink) {
    const direction = luminance(ink) > luminance(fill) ? Math.max : Math.min;
    const a = rgb(fill), b = rgb(other);
    const limit = "#" + a.map((n,i) => direction(n,b[i]).toString(16).padStart(2,"0")).join("");
    // Intentional low-contrast text keeps its original 25% fade. Otherwise
    // reserve a margin above the black/white crossover (~4.58) for rounding.
    if (contrast(ink, fill) < 4.5) return "400%";
    let rate = 4;
    while (rate < 1024 && contrast(ink, mix(fill, limit, 1 / rate)) < 4.65) rate *= 2;
    return rate * 100 + "%";
  }
  function updateSurfaces(result, details, custom) {
    const c = result.colors;
    if (custom.mainBackground) {
      c["--bg"] = details.mainBackground;
      result.mode = contrast("#000000", c["--bg"]) >= contrast("#ffffff", c["--bg"]) ? "light" : "dark";
      c["--notification-color"] = readable("#f76a70", c["--bg"], 3);
    }
    if (custom.panel) {
      c["--card"] = details.panel;
      // Keep hover on the same side of the light/dark contrast threshold.
      const edge = contrast("#000000", details.panel) >= contrast("#ffffff", details.panel) ? "#ffffff" : "#000000";
      c["--card2"] = mix(details.panel, edge, .05);
    }
    const panels = [c["--card"], c["--card2"]];
    if (custom.mainBackground && !custom.mainText) {
      c["--text"] = c["--main-text"] = readable(details.mainText, c["--bg"]);
    }
    if (custom.panel && !custom.mainText) c["--panel-text"] = readable(details.mainText, panels);
    if (custom.panel || custom.mainBackground) {
      for (const key of ["lime", "danger-text", "warning-text", "info-text", "purple-text", "focus-ring"]) {
        const minimum = key === "focus-ring" ? 3 : 4.5;
        if (custom.mainBackground) c["--" + key] = c["--main-" + key] =
          readable(c["--main-" + key], c["--bg"], minimum);
        if (custom.panel) c["--panel-" + key] = readable(c["--panel-" + key], panels, minimum);
      }
    }
    // Warning and error banners carry their own tinted background. Rebuild
    // the tint when a lighter or darker card requires different lettering.
    if (custom.panel) {
      for (const name of ["warning", "info", "purple", "danger"]) {
        const ink = c["--panel-" + name + "-text"];
        c["--" + name + "-fill"] = readable(mix(details.panel, ink, .09), ink);
        if (name === "danger") c["--danger-hover"] = readable(mix(details.panel, ink, .15), ink);
      }
    }
    if (custom.mainBackground && !custom.secondaryText)
      c["--muted"] = c["--main-muted"] = readable(details.secondaryText, c["--bg"]);
    if (custom.panel && !custom.secondaryText) c["--panel-muted"] = readable(details.secondaryText, panels);
  }
  // Keep these three faces in sync with core/src/seasonal/color.rs.
  function logoFaces(color) {
    const shade = mix(color, "#000000", .34);
    const light = mix(color, "#ffffff", .49);
    const top = contrast(light, color) < 1.15 ? color : light;
    const right = contrast(shade, color) < 1.15 ? color : shade;
    const left = top === color || right === color ? mix(shade, light, .37) : color;
    return {"--logo-left": left, "--logo-top": top, "--logo-right": right};
  }
  // The dashboard and the icon editor resolve the same six colours. No
  // interaction with the chosen season, crop, animation or cover is required.
  const iconPairs = {
    iconMods:["#71dfba","#067357"], iconShaders:["#ffd17a","#945c04"],
    iconResources:["#c5a6ff","#7144ac"], iconMaps:["#83d4ff","#046496"],
    iconDatapacks:["#f99dda","#9e337c"], iconErrors:["#ff9a86","#b73520"],
  };
  function dashboardDefaults(card) {
    const tone=contrast("#000000",card)>=contrast("#ffffff",card) ? 1 : 0;
    return Object.fromEntries(Object.entries(iconPairs).map(([key,pair])=>[key,pair[tone]]));
  }
  // Treat earlier global theme choices as read-only inputs. Compute every
  // default before applying overrides so editing one cannot recolor its peers.
  const coopTokens = {
    coopCard:"--coop-card", coopInvite:"--coop-invite", coopOnline:"--coop-online",
    coopOffline:"--coop-offline", coopError:"--coop-error", coopIcon:"--coop-icon", coopArrow:"--coop-arrow"
  };
  const sceneControls = {
    sceneButton:"--scene-button", sceneButtonInk:"--scene-button-ink"
  };
  function palette(preferences = {}) {
    const result = basePalette(preferences), c = result.colors;
    const cube = {winter: "#6cb9e4", spring: "#ef8db2", summer: "#3eb866", autumn: "#f29449"};
    const defaults = {
      mainBackground: c["--bg"], panel: c["--card"], sidebar: c["--side"], divider: c["--line"],
      mainText: normalizeHex(preferences.textColor) || c["--panel-text"], secondaryText: c["--panel-muted"],
      activeLabel: c["--panel-lime"],
      button: c["--button-fill"], primaryButton: c["--accent-fill"], deleteButton: c["--delete-fill"],
      input: c["--control-fill"], toggle: c["--accent-fill"],
      scrollbar: c["--scrollbar-thumb"], progress: c["--lime"], highlight: c["--lime"],
      logo: cube[preferences.season] || cube.summer, slider: c["--panel-lime"],
      hover: c["--panel-lime"], choice: c["--selection-fill"],
      hoverText: c["--panel-text"], choiceText: c["--selection-text"],
      pressed: c["--selection-fill"], pressedText: c["--selection-text"],
      buttonInk: c["--panel-text"], primaryInk: c["--ink"],
      deleteInk: c["--delete-ink"], toggleInk: readable("#172119",c["--accent-fill"],7),
      border: c["--control-border"], focus: c["--focus-ring"],
      tabIndicator: c["--panel-lime"], highlightInk: readable(c["--panel-text"],c["--lime"]),
      topBar: c["--side"], topBarIcons: c["--panel-text"],
      iconNotifications: "#ff675f",
      inactiveLabel: c["--panel-muted"],
      coverIcon: c["--panel-lime"], starIcon: c["--panel-muted"], starFavorite: c["--panel-lime"],
      coopCard: c["--card"], coopInvite: c["--card"], coopOnline: c["--panel-lime"],
      coopOffline: c["--panel-muted"], coopError: c["--panel-danger-text"],
      coopIcon: c["--panel-lime"], coopArrow: c["--panel-lime"],
      sceneBackground: c["--side"], sceneShadow: "#030914",
      sceneButton: c["--button-fill"], sceneButtonInk: c["--panel-text"],
      ...dashboardDefaults(normalizeHex(preferences.detailColors?.panel) || c["--card"]),
    };
    const custom = {}, details = {...defaults};
    for (const key of Object.keys(defaults)) {
      // R71 shared one override between the caption and its controls.
      // Keep that colour for icons only, including previews of older themes.
      const color = normalizeHex(preferences.detailColors?.[key]) ||
        (key === "topBarIcons" && normalizeHex(preferences.detailColors?.topBarText));
      if (color) custom[key] = details[key] = color;
    }
    const text = details.mainText;
    const buttonText = custom.buttonInk || custom.mainText ||
      (custom.button ? readable(text, details.button) : c["--panel-text"]);
    const buttonHover = custom.button ? mix(details.button, readable(text,details.button), .09) : c["--button-hover"];
    const primary = custom.primaryButton ? buttonPalette(custom.primaryButton)
      : {fill: c["--accent-fill"], ink: c["--ink"], hover: c["--accent-hover"]};
    if (custom.deleteButton) {
      const {fill, ink, hover} = buttonPalette(custom.deleteButton);
      Object.assign(c, {"--delete-fill": fill, "--delete-hover": hover, "--delete-ink": ink,
        "--delete-accent": fill, "--delete-action-hover": hover,
        "--delete-border": readable(fill, details.panel, 3)});
    }
    // Resolve control surfaces before updating the page and cards. Their
    // defaults refer to the saved theme, not the user's other overrides.
    Object.assign(c, {
      "--code-ink": readable(text, c["--code-fill"]),
      "--default-progress": defaults.progress, "--default-highlight": defaults.highlight,
      "--default-highlight-ink": readable(text, defaults.highlight),
      "--progress-track": c["--line"], "--line": details.divider, "--scrollbar-thumb": details.scrollbar,
      "--sidebar-fill": details.sidebar,
      "--sidebar-text": custom.sidebar && !custom.mainText ? readable(text, details.sidebar) : c["--panel-text"],
      "--sidebar-muted": custom.sidebar && !custom.secondaryText
        ? readable(details.secondaryText, details.sidebar) : c["--panel-muted"],
      // Legacy selection surfaces (season cards, lists and pills) are not tabs.
      "--nav-fill": c["--selection-fill"], "--nav-border": c["--selection-border"],
      "--active-card-text": c["--selection-text"], "--active-card-muted": c["--selection-muted"],
      "--nav-text": defaults.activeLabel,
      "--tab-label": details.activeLabel,
      "--tab-indicator": details.tabIndicator,
      "--cover-icon": details.coverIcon, "--star-icon": details.starIcon,
      "--star-favorite": details.starFavorite,
      "--regular-button-fill": details.button, "--regular-button-hover": buttonHover,
      "--regular-button-text": buttonText,
      "--welcome-ink": custom.mainText || (custom.panel ? c["--panel-text"] : "#FFFFFF"),
      "--primary-fill": primary.fill, "--primary-ink": primary.ink, "--primary-hover": primary.hover,
      "--primary-border": custom.primaryButton ? readable(primary.fill, details.panel, 3) : c["--accent-border"],
      "--toggle-fill": details.toggle, "--toggle-ink": readable("#172119", details.toggle, 7),
      "--toggle-border": custom.toggle ? readable(details.toggle, details.panel, 3) : c["--accent-border"],
      "--input-fill": details.input,
      "--input-text": custom.input && !custom.mainText ? readable(text, details.input) : c["--panel-text"],
      "--input-muted": custom.input && !custom.secondaryText
        ? readable(details.secondaryText, details.input) : c["--panel-muted"],
    });
    updateSurfaces(result, details, custom);
    if (custom.logo) Object.assign(c, logoFaces(custom.logo));
    if (custom.slider) c["--memory-slider"] = custom.slider;
    // Isolated from sidebar and accent overrides. These are CSS surfaces
    // behind the canvas, never filters applied to a character's texture.
    c["--scene-background"] = details.sceneBackground;
    c["--scene-shadow"] = details.sceneShadow;
    c["--scene-hint"] = readable(details.secondaryText, details.sceneBackground);
    c["--scene-glow"] = custom.sceneBackground ? "none" :
      "radial-gradient(ellipse at 50% 68%," + mix(details.sceneBackground, defaults.activeLabel, .14) + ",transparent 70%)";
    // Prefer explicit HEX values over any derived contrast defaults. Preserve
    // a separate action label when supplied, even for black on a dark card.
    function exact(key,...tokens) {
      if (custom[key]) for (const token of tokens) c["--"+token]=custom[key];
    }
    exact("mainText","text","main-text","panel-text","sidebar-text","hero-text",
      "active-card-text","selection-text","input-text","code-ink");
    exact("secondaryText","muted","main-muted","panel-muted","sidebar-muted",
      "active-card-muted","selection-muted","input-muted");
    exact("primaryInk","primary-ink");
    exact("deleteInk","delete-ink");
    exact("toggleInk","toggle-ink");
    exact("focus","focus-ring","panel-focus-ring","main-focus-ring");
    exact("border","control-border","accent-border","primary-border","delete-border","toggle-border");
    exact("progress","progress-color");
    exact("inactiveLabel","inactive-label");
    // Selection fill and ink are independent even if just one was edited.
    exact("choice", "choice-color");
    exact("choiceText", "choice-ink");
    if (!custom.choiceText) details.choiceText = c["--selection-text"];
    for (const key of ["hover", "pressed"]) {
      const foreground=key+"Text";
      if (custom[key]) c["--"+key+"-color"]=custom[key];
      if (custom[key] || custom[foreground]) {
        c["--"+key+"-ink"]=custom[foreground] || custom.mainText || readable(text,details[key]);
      }
      if (!custom[foreground] && c["--"+key+"-ink"]) details[foreground]=c["--"+key+"-ink"];
    }
    // Home Play has an opaque surface even on hover. The shared hover ink
    // is computed for a different surface, so only explicit inks are final.
    const down = c["--pressed-color"] || mix(c["--card"], "#000000", .22);
    const over = c["--hover-ink"] || primary.fill;
    c["--home-play-ink"] = custom.hoverText || readable(over, down, 5);
    c["--home-play-held"] = custom.pressedText || (c["--pressed-ink"]
      ? readable(c["--pressed-ink"], down, 5) : c["--home-play-ink"]);
    c["--play-start-rate"] = playInkRate(primary.fill, down, c["--primary-ink"]);
    c["--play-end-rate"] = playInkRate(down, primary.fill, c["--home-play-ink"]);
    c["--play-held-rate"] = playInkRate(down, primary.fill, c["--home-play-held"]);
    exact("highlight","text-highlight");
    if (custom.highlight || custom.highlightInk || custom.mainText)
      c["--highlight-ink"]=custom.highlightInk || custom.mainText || readable(text,details.highlight);
    for (const [key,prop] of Object.entries({
      buttonInk:"regular-button-text",primaryInk:"primary-ink",deleteInk:"delete-ink",
      toggleInk:"toggle-ink",highlightInk:"highlight-ink"
    })) if (c["--"+prop]) details[key]=c["--"+prop];
    // Local overrides always win. Unset swatches reflect inherited colours
    // without copying them into the saved preference or another control.
    const inherit = (key, value) => { if (!custom[key]) details[key]=value; };
    inherit("inactiveLabel", c["--panel-muted"]);
    c["--top-bar"]=details.topBar;
    c["--top-bar-icons"]=details.topBarIcons;
    c["--iconNotifications"]=details.iconNotifications;
    inherit("sceneButton", c["--regular-button-fill"]);
    inherit("sceneButtonInk", c["--regular-button-text"]);
    for (const [key,prop] of Object.entries(sceneControls)) c[prop]=details[key];
    inherit("coopCard", c["--card"]);
    inherit("coopInvite", c["--card"]);
    inherit("coopOnline", c["--panel-lime"]);
    inherit("coopOffline", c["--panel-muted"]);
    inherit("coopError", c["--panel-danger-text"]);
    inherit("coopIcon", c["--panel-lime"]);
    inherit("coopArrow", c["--panel-lime"]);
    for (const [key,prop] of Object.entries(coopTokens)) if (custom[key]) c[prop]=custom[key];
    for (const key of Object.keys(iconPairs)) c["--"+key]=details[key];
    return {...result, details};
  }
  function resolveForDisplay(preferences) {
    // Only an exact match may use a precomputed preset. Imported palettes,
    // per-control overrides and unknown future fields use the live resolver.
    if (typeof harborPresets !== "undefined" && preferences &&
        Object.hasOwn(harborPresets, preferences.season)) {
      const {input,output}=harborPresets[preferences.season];
      if (Object.keys(input).every(k=>input[k]===preferences[k]) &&
          Object.keys(preferences).every(k=>Object.hasOwn(input,k) ||
            (k==="detailColors" && !Object.keys(preferences.detailColors||{}).length)))
        return {mode:output.mode, colors:{...output.colors}, details:{...output.details}};
    }
    return palette(preferences);
  }
  function apply(preferences, element = document.documentElement) {
    const resolved = resolveForDisplay(preferences);
    element.dataset.theme = resolved.mode;
    element.dataset.panelTheme = contrast("#000000", resolved.colors["--card"]) >= contrast("#ffffff", resolved.colors["--card"]) ? "light" : "dark";
    element.style.setProperty("--inventory-divider", normalizeHex(preferences?.detailColors?.divider)
      || (element.dataset.panelTheme === "light" ? "#00000059" : "#ffffff70"));
    element.dataset.accent = "custom";
    for (const key of ["hover", "choice", "pressed"]) {
      if (resolved.colors["--"+key+"-color"]) element.dataset[key+"Tone"]="";
      else delete element.dataset[key+"Tone"];
      if (resolved.colors["--"+key+"-ink"]) element.dataset[key+"Ink"]="";
      else delete element.dataset[key+"Ink"];
    }
    for (const key of Object.keys(sceneControls)) {
      if (normalizeHex(preferences?.detailColors?.[key])) element.dataset[key]="";
      else delete element.dataset[key];
    }
    element.style.colorScheme = resolved.mode;
    for (const key of ["--progress-color", "--text-highlight", "--highlight-ink",
        "--logo-left", "--logo-top", "--logo-right", "--memory-slider",
        "--hover-color", "--hover-ink", "--choice-color", "--choice-ink",
        "--pressed-color", "--pressed-ink", "--delete-accent", "--delete-action-hover", "--inactive-label", ...Object.values(coopTokens)]) {
      if (!resolved.colors[key]) element.style.removeProperty?.(key);
    }
    for (const [key, value] of Object.entries(resolved.colors)) element.style.setProperty(key, value);
    return resolved;
  }
  function createAutoSave({save, onStatus = () => {}, delay = 180, schedule = setTimeout, cancel = clearTimeout}) {
    let pending = null, timer = null;
    let revision = 0, savedRevision = 0, failures = 0, savedKey = null;
    const writes = new Map();
    const status = (state, entry, error) => onStatus({state, value: entry?.value, revision: entry?.revision, error});
    const stopTimer = () => { if (timer !== null) cancel(timer); timer = null; };
    const later = wait => {
      stopTimer();
      timer = schedule(() => { timer = null; flush(); }, wait);
    };
    function write(entry) {
      if (pending === entry) pending = null;
      let finish;
      const completed = new Promise(resolve => { finish = resolve; });
      writes.set(entry.revision, {entry, completed});
      status("saving", entry);
      (async () => {
        let failed = false;
        try {
          await save({...entry.value}, {revision: entry.revision});
          if (entry.revision > savedRevision) { savedKey = entry.key; savedRevision = entry.revision; }
          if (entry.revision === revision) { failures = 0; status("saved", entry); }
        } catch (error) {
          failed = true;
          if (entry.revision === revision) {
            pending = entry;
            failures++;
            status("error", entry, error);
            if (failures <= 2) later(failures * 1000);
          }
        } finally {
          writes.delete(entry.revision);
          // A newer edit or Reset always follows the previous write. Neither
          // an old response nor an old failure may discard that latest value.
          if (pending && !writes.size && (!failed || pending.revision > entry.revision)) await flush();
          finish();
        }
      })();
      return completed;
    }
    function flush() {
      stopTimer();
      if (writes.size) return Promise.all([...writes.values()].map(item => item.completed));
      return pending ? write(pending) : Promise.resolve();
    }
    function queue(value) {
      const snapshot = {...value}, key = JSON.stringify(snapshot);
      if (pending?.key === key || (!pending && writes.get(revision)?.entry.key === key)) return;
      if (!pending && !writes.size && savedKey === key) { status("saved", {value: snapshot, revision}); return; }
      pending = {value: snapshot, key, revision: ++revision};
      failures = 0;
      status("pending", pending);
      later(delay);
    }
    function checkpoint() {
      stopTimer();
      // On pagehide a running request's JS continuation may never execute.
      // Send the final value now; the server's session/revision guard prevents
      // an older request arriving later from overwriting this checkpoint.
      return pending ? write(pending) : flush();
    }
    return {queue, flush, checkpoint, retry() { failures = 0; return flush(); }};
  }
  return {normalizeHex, hexToHsv, hsvToHex, resolve, palette, apply, logoFaces, contrast, createAutoSave};
});

// A native tray event also works when the Windows parent is hidden without
// changing visibilityState. Suppress duplicate focus/visibility transitions.
if (typeof window === "object" && typeof document === "object") {
  window.LauncherActivity = (() => {
    const current = () => !!(window.__BH_PARKED || document.hidden);
    let hidden = current();
    function reconcile() {
      const next = current();
      if (next === hidden) return;
      hidden = next;
      window.dispatchEvent(new CustomEvent("bh-activity", {detail:next}));
    }
    document.addEventListener("visibilitychange", reconcile);
    window.addEventListener("bh-tray-state", reconcile);
    window.addEventListener("pageshow", reconcile);
    return {get hidden() {return hidden;}};
  })();
}
