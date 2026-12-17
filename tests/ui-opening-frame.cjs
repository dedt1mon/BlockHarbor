"use strict";
const assert = require("node:assert/strict");
const {test} = require("node:test");
const vm = require("node:vm");
const fs = require("node:fs");
const colors = require("../ui/appearance.js");
const seasons = require("../ui/seasons.js");

function beforeBody(prefs) {
  const dataset = prefs ? {openingPalette: JSON.stringify(prefs)} : {};
  const properties = {};
  const style = {
    setProperty(name, value) { properties[name] = value; },
    removeProperty(name) { delete properties[name]; },
  };
  const context = {document: {documentElement: {dataset, style}}};
  context.window = context;
  for (const script of ["appearance.js", "seasons.js"]) {
    vm.runInNewContext(fs.readFileSync(require.resolve("../ui/" + script), "utf8"), context);
  }
  return {dataset, style, properties};
}

test("the opening frame uses the final palette before body, timers or state fetches exist", () => {
  for (const prefs of [
    ...["auto", "winter", "spring", "summer", "autumn"].map(season => ({season})),
    {season: "winter", themeColor: "#101116", detailColors: {activeTab: "#6205bb"}, scale: 120},
  ]) {
    const {dataset, style, properties} = beforeBody(prefs);
    assert.equal(dataset.season, seasons.current(prefs.season));
    assert.equal(dataset.openingPalette, undefined);
    assert.equal(style.fontSize, (15 * (prefs.scale || 100) / 100) + "px");
    assert.deepEqual(properties, colors.palette(seasons.palette(prefs)).colors);
  }
});

test("the stable document and unmarked windows do not get a development season", () => {
  const {dataset, properties} = beforeBody();
  assert.deepEqual(dataset, {});
  assert.deepEqual(properties, {});
});

test("winter replaces the entire translucent spring shore above settings", () => {
  const calls = [];
  const canvas = {width:192, height:92, getContext: () => ({
    clearRect: (...rect) => calls.push(rect),
    drawImage: () => calls.push("paint"),
  })};
  const window = {}, document = {createElement() {
    return {getContext: () => ({fillRect() {}})};
  }};
  vm.runInNewContext(fs.readFileSync(require.resolve("../ui/harbor-art.js"), "utf8"), {window,document});
  for (const value of ["spring", "winter", "summer", "autumn", "winter"]) {
    calls.length = 0;
    window.HarborArt.shore(canvas,value);
    assert.deepEqual(calls,[[0,0,192,92],"paint"]);
  }
});
