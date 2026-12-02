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

test("old theme and accent preferences retain their actual dark or light colors", () => {
  assert.deepEqual(colors.resolve({theme: "midnight", accent: "blue"}), {themeColor: "#0e1523", accentColor: "#9bcaff"});
  assert.deepEqual(colors.resolve({theme: "light", accent: "blue"}), {themeColor: "#edf1f4", accentColor: "#235eae"});
  assert.deepEqual(colors.resolve({theme: "unknown", accent: "bad"}), {themeColor: "#101516", accentColor: "#c5f478"});
  assert.deepEqual(colors.resolve({theme: "light", accent: "green", themeColor: "#203040", accentColor: "#ff5733"}), {themeColor: "#203040", accentColor: "#ff5733"});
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
