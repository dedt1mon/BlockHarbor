const test = require("node:test");
const assert = require("node:assert/strict");
const colors = require("../ui/appearance.js");

test("HEX input accepts the usual short/full forms and rejects CSS or non-color values", () => {
  assert.equal(colors.normalizeHex(" #AbC "), "#aabbcc");
  assert.equal(colors.normalizeHex("A1B2C3"), "#a1b2c3");
  for (const value of [null, 123, "red", "#ffff", "#f00000;", "var(--bg)", "#gggggg"]) {
    assert.equal(colors.normalizeHex(value), null);
  }
});

test("the color square and hue slider round-trip actual RGB colors without changing the selected HEX", () => {
  for (let r = 0; r <= 255; r += 17) for (let g = 0; g <= 255; g += 17) for (let b = 0; b <= 255; b += 17) {
    const hex = "#" + [r, g, b].map(channel => channel.toString(16).padStart(2, "0")).join("");
    assert.equal(colors.hsvToHex(colors.hexToHsv(hex)), hex);
  }
  for (const [h, hex] of [[0, "#ff0000"], [60, "#ffff00"], [120, "#00ff00"], [180, "#00ffff"], [240, "#0000ff"], [300, "#ff00ff"], [360, "#ff0000"], [-60, "#ff00ff"]]) {
    assert.equal(colors.hsvToHex({h, s: 100, v: 100}), hex);
  }
});

test("achromatic colors keep the last chosen hue and square coordinates stay within gamut", () => {
  for (const hex of ["#000000", "#777777", "#ffffff"]) {
    assert.equal(colors.hexToHsv(hex, 215).h, 215);
    assert.equal(colors.hexToHsv(hex, -60).h, 300);
  }
  assert.equal(colors.hexToHsv("not a color"), null);
  assert.equal(colors.hsvToHex({h: 180, s: -20, v: 120}), "#ffffff");
  assert.equal(colors.hsvToHex({h: 180, s: 150, v: -20}), "#000000");
  assert.equal(colors.hsvToHex({h: NaN, s: 100, v: 100}), null);
});

test("old theme and accent preferences retain their actual dark or light colors", () => {
  for (const [saved, themeColor, accentColor] of [
    [{theme: "midnight", accent: "blue"}, "#0e1523", "#9bcaff"],
    [{theme: "light", accent: "blue"}, "#edf1f4", "#235eae"],
    [{theme: "unknown", accent: "bad"}, "#101516", "#c5f478"],
    [{theme: "light", accent: "green", themeColor: "#203040", accentColor: "#ff5733"}, "#203040", "#ff5733"],
  ]) {
    const resolved = colors.resolve(saved), rendered = colors.palette(saved).colors;
    assert.equal(resolved.themeColor, themeColor);
    assert.equal(resolved.accentColor, accentColor);
    assert.equal(resolved.surfaceColor, rendered["--card"], "New panel picker initially displays the existing panel shade");
    assert.equal(resolved.textColor, rendered["--text"], "New text picker initially displays the existing text shade");
  }
});

test("the original background keeps its established surfaces with any manually chosen accent", () => {
  const expected = {
    "--bg": "#101516", "--side": "#121819", "--card": "#192021", "--card2": "#1d2626",
    "--text": "#f1f3ec", "--muted": "#9ba9a5", "--line": "#2b3434",
    "--control-border": "#3a4642", "--control-fill": "#101717", "--control-hover": "#52615b",
    "--scrollbar-thumb": "#59695d", "--button-fill": "#273131", "--button-hover": "#303b38",
    "--code-fill": "#0f1515", "--backdrop": "#060c0cd9",
  };
  for (const preferences of [{}, {theme: "dark", accent: "blue"}, {themeColor: "#101516", accentColor: "#ff0088"}]) {
    const {mode, colors: palette} = colors.palette(preferences);
    assert.equal(mode, "dark");
    for (const [token, value] of Object.entries(expected)) assert.equal(palette[token], value, token);
    assert.equal(palette["--accent-fill"], colors.resolve(preferences).accentColor);
  }
  const standard = colors.palette({}).colors;
  assert.equal(standard["--selection-fill"], "#242e27", "Keep the requested subtle selection on the restored surfaces");
  assert.equal(standard["--selection-border"], "#566a47");
  const reset = {themeColor: "#101516", surfaceColor: "#192021", accentColor: "#c5f478", textColor: "#f1f3ec"};
  assert.deepEqual(colors.palette(reset), colors.palette({}), "Persisted Reset must restore the actual classic palette exactly");
});

test("the four selected colors are exact and the two background groups are independent", () => {
  const selected = {themeColor: "#111b28", surfaceColor: "#283b49", accentColor: "#e4c56b", textColor: "#e3ecf5"};
  const first = colors.palette(selected).colors;
  for (const [field, variable] of Object.entries({themeColor: "--bg", surfaceColor: "--card", accentColor: "--accent-fill", textColor: "--text"})) {
    assert.equal(first[variable], selected[field]);
  }
  const mainOnly = colors.palette({...selected, themeColor: "#314153"}).colors;
  for (const variable of ["--side", "--card", "--card2", "--text", "--accent-fill"]) assert.equal(mainOnly[variable], first[variable], variable);
  const panelOnly = colors.palette({...selected, surfaceColor: "#404833"}).colors;
  assert.equal(panelOnly["--bg"], first["--bg"]);
  assert.notEqual(panelOnly["--side"], first["--side"]);
  assert.notEqual(panelOnly["--card"], first["--card"]);
  assert.equal(panelOnly["--text"], first["--text"]);
  const defaults = {themeColor: "#101516", surfaceColor: "#192021", accentColor: "#c5f478", textColor: "#f1f3ec"};
  const changedMain = colors.palette({...defaults, themeColor: "#172a38"}).colors;
  for (const variable of ["--side", "--card", "--card2", "--control-fill", "--button-fill"]) {
    assert.equal(changedMain[variable], colors.palette(defaults).colors[variable], variable);
  }
});

test("low-contrast text is corrected per surface without changing the saved selection or panel colors", () => {
  const original = {themeColor: "#192021", surfaceColor: "#192021", accentColor: "#192021", textColor: "#e3b6d8"};
  const surfaces = colors.palette(original).colors;
  for (const textColor of ["#192021", "#ffffff", "#000000", "#e3b6d8"]) {
    const chosen = {...original, textColor};
    const palette = colors.palette(chosen).colors;
    assert.equal(chosen.textColor, textColor);
    assert.equal(colors.resolve(chosen).textColor, textColor, "The HEX picker retains the chosen color");
    for (const background of ["--side", "--card", "--card2"]) assert.equal(palette[background], surfaces[background]);
    assert.ok(colors.contrast(palette["--text"], palette["--bg"]) >= 4.5);
    for (const background of ["--side", "--card", "--card2", "--control-fill", "--button-fill", "--button-hover"]) {
      assert.ok(colors.contrast(palette["--panel-text"], palette[background]) >= 4.5, background);
    }
    assert.ok(colors.contrast(palette["--ink"], palette["--accent-fill"]) >= 4.5);
  }
});

test("moving every picker to the same endpoint leaves text, controls and selection readable", () => {
  for (const color of ["#000000", "#ffffff", "#ff0000", "#00ff00", "#0000ff", "#777777"]) {
    const selected = Object.fromEntries(["themeColor", "surfaceColor", "accentColor", "textColor"].map(key => [key, color]));
    const {colors: palette} = colors.palette(selected);
    for (const token of ["--bg", "--card", "--accent-fill"]) assert.equal(palette[token], color);
    assert.ok(colors.contrast(palette["--text"], palette["--bg"]) >= 4.5);
    for (const background of ["--side", "--card", "--card2", "--control-fill", "--button-fill", "--button-hover", "--code-fill", "--selection-fill"]) {
      assert.ok(colors.contrast(palette["--panel-text"], palette[background]) >= 4.5, `${color} ${background}`);
    }
    assert.ok(colors.contrast(palette["--ink"], palette["--accent-fill"]) >= 4.5);
    assert.ok(colors.contrast(palette["--panel-lime"], palette["--selection-fill"]) >= 4.5);
    for (const background of ["--side", "--card", "--card2"]) {
      assert.ok(colors.contrast(palette["--accent-border"], palette[background]) >= 3);
    }
  }
});

test("independent opposing backgrounds get readable contextual text across gray and saturated extremes", () => {
  const samples = ["#000000", "#ffffff", "#707070", "#777777", "#808080", "#ff0000", "#00ff00", "#0000ff", "#101516"];
  for (const themeColor of samples) for (const surfaceColor of samples) for (const textColor of samples) {
    const chosen = {themeColor, surfaceColor, textColor, accentColor: surfaceColor};
    const {colors: palette} = colors.palette(chosen);
    assert.equal(palette["--bg"], themeColor);
    assert.equal(palette["--card"], surfaceColor);
    const readable = (foreground, background, minimum=4.5) => assert.ok(colors.contrast(palette[foreground], palette[background]) >= minimum,
      `${JSON.stringify(chosen)}: ${foreground} ${palette[foreground]} on ${background} ${palette[background]}`);
    for (const foreground of ["--text", "--muted", "--lime", "--danger-text", "--warning-text", "--info-text", "--purple-text"]) readable(foreground, "--bg");
    for (const background of ["--side", "--card", "--card2"]) {
      for (const foreground of ["--panel-text", "--panel-muted", "--panel-lime", "--panel-danger-text", "--panel-warning-text"]) readable(foreground, background);
    }
    for (const background of ["--control-fill", "--button-fill", "--button-hover", "--code-fill", "--selection-fill"]) readable("--panel-text", background);
    readable("--panel-lime", "--selection-fill");
    readable("--panel-danger-text", "--danger-fill");
    readable("--panel-danger-text", "--danger-hover");
    readable("--panel-warning-text", "--warning-fill");
    readable("--panel-info-text", "--info-fill");
    readable("--panel-purple-text", "--purple-fill");
  }
});

test("arbitrary colors retain the chosen base/accent and readable text on actual surfaces", () => {
  const values = ["#000000", "#ffffff", "#101516", "#edf1f4", "#ff0000", "#00ff00", "#0000ff", "#f0e524", "#931bc8"];
  for (let channel = 0; channel <= 255; channel += 17) values.push("#" + channel.toString(16).padStart(2, "0").repeat(3));
  for (const themeColor of values) for (const accentColor of values) {
    const {colors: palette} = colors.palette({themeColor, accentColor});
    assert.equal(palette["--bg"], themeColor);
    assert.equal(palette["--accent-fill"], accentColor);
    const readable = (foreground, background) => assert.ok(colors.contrast(palette[foreground], palette[background]) >= 4.5,
      `${themeColor}/${accentColor}: ${foreground} ${palette[foreground]} on ${background} ${palette[background]}`);
    for (const background of ["--bg", "--side", "--card", "--card2", "--control-fill", "--button-fill", "--button-hover", "--selection-fill"]) readable("--text", background);
    for (const background of ["--bg", "--side", "--card", "--card2"]) {
      readable("--muted", background);
      readable("--lime", background);
    }
    readable("--ink", "--accent-fill");
    readable("--ink", "--accent-hover");
    readable("--lime", "--selection-fill");
    readable("--danger-text", "--danger-fill");
    readable("--danger-text", "--danger-hover");
    readable("--warning-text", "--warning-fill");
    readable("--info-text", "--info-fill");
    readable("--purple-text", "--purple-fill");
  }
});

test("accent and selected text remain independent in both directions", () => {
  const defaults = {themeColor: "#101516", surfaceColor: "#192021", accentColor: "#c5f478", textColor: "#f1f3ec"};
  const samples = ["#000000", "#ffffff", "#777777", "#ff0044", "#4477ff", "#baff77"];
  for (const surfaceColor of ["#192021", "#eeeeee", "#777777", "#801040"]) {
    const initial = colors.palette({...defaults, surfaceColor}).colors;
    for (const accentColor of samples) {
      const changed = colors.palette({...defaults, surfaceColor, accentColor}).colors;
      for (const token of ["--text", "--muted", "--panel-text", "--panel-muted", "--hero-text"]) {
        assert.equal(changed[token], initial[token], `${token} cannot follow the accent picker`);
      }
    }
    for (const textColor of samples) {
      const changed = colors.palette({...defaults, surfaceColor, textColor}).colors;
      for (const token of ["--accent-fill", "--accent-hover", "--accent-border", "--accent-rgb", "--lime", "--panel-lime",
        "--focus-ring", "--panel-focus-ring", "--selection-fill", "--selection-border", "--delete-fill", "--delete-hover",
        "--delete-border", "--notification-color", "--brand-left", "--brand-right", "--brand-top"]) {
        assert.equal(changed[token], initial[token], `${token} cannot follow the text picker`);
      }
    }
  }
});

test("the default cube matches the favicon and keeps three shaded faces for every accent", () => {
  const source = require("node:fs").readFileSync(require("node:path").join(__dirname, "../ui/icon.svg"), "utf8");
  const original = [...source.matchAll(/fill="(#[a-f\d]{6})"/g)].map(match => match[1]);
  const tokens = ["--brand-left", "--brand-right", "--brand-top"];
  const baseline = colors.palette({}).colors;
  assert.deepEqual(tokens.map(token => baseline[token]), original);
  assert.equal(baseline["--brand-filter"], "none");
  for (const accentColor of ["#000000", "#ffffff", "#777777", "#9bcaff", "#ff0088"]) {
    const changed = colors.palette({accentColor}).colors;
    assert.equal(new Set(tokens.map(token => changed[token])).size, 3);
    assert.ok(colors.hexToHsv(changed["--brand-top"]).v > colors.hexToHsv(changed["--brand-left"]).v);
    assert.ok(colors.hexToHsv(changed["--brand-left"]).v > colors.hexToHsv(changed["--brand-right"]).v);
  }
});

test("deletion keeps a subtle red outline palette while the bell ignores the accent hue", () => {
  const baseline = colors.palette({}).colors;
  const redHue = colors.hexToHsv(baseline["--delete-ink"]).h;
  assert.ok(redHue < 15 || redHue > 345);
  assert.ok(colors.hexToHsv(baseline["--notification-color"]).h > 345);
  assert.equal(baseline["--media-filter"], undefined, "The scene has no palette filter");
  const changed = colors.palette({accentColor: "#9bcaff"}).colors;
  for (const token of ["--delete-fill", "--delete-ink", "--delete-border", "--warning-text", "--info-text", "--purple-text"]) {
    assert.notEqual(changed[token], baseline[token], token);
  }
  assert.equal(changed["--notification-color"], baseline["--notification-color"]);
  assert.notEqual(changed["--delete-fill"], changed["--accent-fill"]);
  for (const palette of [baseline, changed]) for (const background of ["--delete-fill", "--delete-hover"]) {
    assert.ok(colors.contrast(palette["--delete-ink"], palette[background]) >= 4.5);
    assert.ok(colors.contrast(palette[background], palette["--card"]) < (background === "--delete-hover" ? 2 : 1.5),
      "Destructive controls must stay lightly tinted instead of becoming solid colored buttons");
  }
});

test("hero text stays readable on the fixed original scene without changing saved colors", () => {
  for (const textColor of ["#000000", "#ffffff", "#777777", "#00ff00", "#f0d4e9"]) {
    const initial = colors.palette({textColor}).colors;
    for (const surfaceColor of ["#000000", "#ffffff", "#777777", "#ff0000", "#0000ff"]) {
      const palette = colors.palette({surfaceColor, textColor}).colors;
      assert.equal(colors.resolve({surfaceColor, textColor}).textColor, textColor);
      assert.equal(palette["--hero-text"], initial["--hero-text"]);
      assert.equal(palette["--hero-surface"], "#25372f");
      assert.ok(colors.contrast(palette["--hero-text"], palette["--hero-surface"]) >= 4.5);
      assert.ok(colors.contrast(palette["--hero-text"], palette["--hero-hover"]) >= 4.5);
      assert.equal(palette["--media-filter"], undefined);
    }
  }
  assert.equal(colors.palette({textColor: "#f0d4e9"}).colors["--hero-text"], "#f0d4e9");
});

test("the notification badge contrasts with the main header independently of sidebar brightness", () => {
  for (const themeColor of ["#000000", "#ffffff", "#777777", "#ff0000", "#0000ff"]) {
    for (const surfaceColor of ["#000000", "#ffffff", "#777777"]) {
      for (const accentColor of ["#c5f478", "#9bcaff", "#ff0088"]) {
        const palette = colors.palette({themeColor, surfaceColor, accentColor}).colors;
        assert.ok(colors.contrast(palette["--notification-color"], themeColor) >= 3);
      }
    }
  }
});

test("individual colors follow the theme until pinned, then reset without stale rendering", () => {
  const values = {};
  const root = {dataset: {}, style: {
    setProperty(key, value) { values[key] = value; }, removeProperty(key) { delete values[key]; },
  }};
  const baseline = colors.apply({}, root);
  const detailColors = {sidebar: baseline.details.sidebar, input: "#aabbcc", progress: "#ff8800", divider: "#111111"};
  const changed = colors.apply({surfaceColor: "#fff", detailColors}, root);
  assert.equal(changed.details.sidebar, baseline.details.sidebar);
  assert.equal(changed.details.input, "#aabbcc");
  assert.notEqual(changed.details.button, baseline.details.button);
  assert.equal(values["--line"], "#111111");
  assert.equal(values["--progress-color"], "#ff8800");
  assert.equal(values["--card"], "#ffffff");
  colors.apply({detailColors: {}}, root);
  assert.deepEqual(values, baseline.colors);
  assert.deepEqual(colors.palette({detailColors: {button: "url(bad)", unknown: "red"}}), baseline);
});

test("secondary text, sidebar, tab, button and input text use the actual local background", () => {
  for (const color of ["#000000", "#ffffff", "#777777", "#ee2233", "#00cc77"]) {
    const detailColors = {sidebar: color, activeTab: color, secondaryText: color,
      button: color, input: color, scrollbar: color, progress: color};
    const {colors: c, details} = colors.palette({textColor: color, accentColor: color, detailColors});
    assert.equal(details.secondaryText, color, "The picked value survives contrast correction");
    for (const key of ["--sidebar-fill", "--nav-fill", "--regular-button-fill", "--input-fill",
      "--scrollbar-thumb", "--progress-color"]) assert.equal(c[key], color);
    for (const [text, fill] of [["--sidebar-muted", "--sidebar-fill"], ["--sidebar-text", "--sidebar-fill"],
      ["--nav-text", "--nav-fill"], ["--regular-button-text", "--regular-button-fill"],
      ["--regular-button-text", "--regular-button-hover"], ["--input-text", "--input-fill"],
      ["--input-muted", "--input-fill"], ["--panel-muted", "--card"], ["--main-muted", "--bg"]]) {
      assert.ok(colors.contrast(c[text], c[fill]) >= 4.5, color + " " + text + " on " + fill);
    }
  }
});

test("editing any single color leaves all other controls and the previous base theme unchanged", () => {
  const legacy = {themeColor:"#18263b", surfaceColor:"#0a2328", accentColor:"#ee88dd", textColor:"#eeeeee"};
  const initial = colors.palette(legacy);
  for (const name of Object.keys(initial.details)) {
    const detailColors = {[name]: "#e04499"};
    const changed = colors.palette({...legacy, detailColors});
    assert.deepEqual(changed.details, {...initial.details, ...detailColors});
    if (!["mainBackground", "mainText"].includes(name)) assert.equal(changed.colors["--text"], initial.colors["--text"]);
    for (const token of ["--accent-fill", "--progress-track", "--default-progress", "--default-highlight"]) {
      assert.equal(changed.colors[token], initial.colors[token], name + ": " + token);
    }
    for (const [owner, token] of Object.entries({sidebar: "--sidebar-fill", activeTab: "--nav-fill",
      mainBackground: "--bg", panel: "--card", primaryButton: "--primary-fill",
      deleteButton: "--delete-fill", toggle: "--toggle-fill",
      input: "--input-fill", button: "--regular-button-fill", progress: "--progress-color",
      divider: "--line", scrollbar: "--scrollbar-thumb", highlight: "--text-highlight"})) {
      assert.equal(changed.colors[token], owner === name ? "#e04499" : initial.colors[token], token);
    }
  }
});

test("custom surfaces, active tabs and action states stay readable on opposing backgrounds", () => {
  for (const color of ["#ffffff", "#000000", "#777777", "#e6789a", "#3388cc"]) {
    for (const background of ["#ffffff", "#000000", "#777777", color]) {
      const detailColors = {mainText:color, mainBackground:background, panel:color,
        activeLabel:color, activeTab:background, primaryButton:background, deleteButton:color, toggle:color};
      const {colors:c} = colors.palette({detailColors});
      for (const [text, fill] of [["--main-text", "--bg"], ["--panel-text", "--card"], ["--panel-text", "--card2"],
        ["--active-card-text", "--nav-fill"], ["--active-card-muted", "--nav-fill"],
        ["--panel-warning-text", "--warning-fill"], ["--panel-danger-text", "--danger-fill"],
        ["--panel-info-text", "--info-fill"], ["--panel-purple-text", "--purple-fill"],
        ["--nav-text", "--nav-fill"], ["--primary-ink", "--primary-fill"], ["--primary-ink", "--primary-hover"],
        ["--delete-ink", "--delete-fill"], ["--delete-ink", "--delete-hover"], ["--toggle-ink", "--toggle-fill"]]) {
        assert.ok(colors.contrast(c[text], c[fill]) >= 4.5, color + " " + text + " on " + fill);
      }
    }
  }
});

test("selection colors use contrasting native text and release their override on reset", () => {
  const values = {};
  const root = {dataset: {}, style: {
    setProperty: (name, value) => { values[name] = value; },
    removeProperty: name => { delete values[name]; },
  }};
  for (const highlight of ["#050505", "#ffffff", "#777777", "#ff5400"]) {
    colors.apply({detailColors: {highlight}}, root);
    assert.equal(values["--text-highlight"], highlight);
    assert.ok(colors.contrast(values["--highlight-ink"], highlight) >= 4.5);
    colors.apply({detailColors: {}}, root);
    assert.ok(!("--text-highlight" in values) && !("--highlight-ink" in values));
  }
});
