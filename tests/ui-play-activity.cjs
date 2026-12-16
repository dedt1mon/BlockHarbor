"use strict";
const assert = require("node:assert/strict");
const { test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { render } = require("../ui/play-activity.js");

function activity(changes = {}) {
  return {
    available: true, today: "2026-12-02", profileId: "profile-a",
    days: [{ date: "2026-12-02", played: true, anyPlayed: true }],
    streakDays: 1, flame: null, playedToday: true, totalDays: 1,
    ...changes,
  };
}

test("Home shows the build's total and streak without the former calendar", () => {
  const html = render(activity());
  assert.doesNotMatch(html, /play-activity__day|data-date=|is-played|role="list|Последние|сегодня/);
  assert.match(html, />Дни в этой сборке<\/div>/);
  assert.match(html, />Всего<\/div>/);
  assert.match(html, /data-total="1">1<\/strong>/);
  assert.match(html, />Подряд<\/div>/);
  assert.doesNotMatch(html, /Серия сборки/);
  assert.match(html, /data-streak="1"/);
  assert.match(html, /1 день подряд/);
  assert.doesNotMatch(html, /<button|tabindex=|<svg/);
});

test("lifetime total and current streak come from separate per-build counters", () => {
  const html = render(activity({totalDays: 546, streakDays: 17}));
  assert.match(html, /data-total="546">546<\/strong>/);
  assert.match(html, /data-streak="17"/);
  assert.match(html, /aria-label="17 дней подряд">17<\/strong>/);
  assert.doesNotMatch(html, /data-date/);
  assert.match(render(activity({totalDays: 0, streakDays: 0})), /data-total="0">0<\/strong>/);
  for (const totalDays of [undefined, NaN, -1, 2.5, '"><img src=x>']) {
    const partial = render(activity({totalDays}));
    assert.doesNotMatch(partial, /data-total|Всего|<img/);
    assert.match(partial, /data-streak="1"/);
  }
});

test("a day in a different build cannot change these counters", () => {
  const original = activity({totalDays: 47, streakDays: 25});
  const html = render({...original, days: [
    { date: "2026-12-02", played: false, anyPlayed: true },
  ]});
  assert.equal(html, render(original));
  assert.match(html, /data-total="47"/);
  assert.match(html, /data-streak="25"/);
  assert.match(html, /Считается игра только в этой сборке/);
  assert.match(html, /Серия сбрасывается после целого дня без игры/);
});

test("flame has each exact threshold, only the highest color and smooth SVG paths", () => {
  for (const [count, color] of [
    [0, null], [9, null], [10, "orange"], [24, "orange"], [25, "red"],
    [49, "red"], [50, "blue"], [74, "blue"], [75, "purple"],
    [99, "purple"], [100, "green"], [101, "green"],
  ]) {
    const html = render(activity({ streakDays: count, flame: '" onclick="evil()' }));
    const matches = Array.from(html.matchAll(/play-activity__flame--([a-z]+)/g), match => match[1]);
    assert.deepEqual(matches, color ? [color] : [], String(count));
    if (color) {
      assert.match(html, /<svg[^>]*role="img"[^>]*aria-label=/);
      assert.match(html, /<path[^>]*d="[^"]*[cC]/);
    }
    assert.doesNotMatch(html, /🔥|onclick|evil/);
  }
});

test("Russian day endings cover zero, singular, teens and hundreds", () => {
  for (const [count, word] of [[0, "дней"], [1, "день"], [2, "дня"], [4, "дня"], [5, "дней"],
    [11, "дней"], [12, "дней"], [14, "дней"], [21, "день"], [22, "дня"], [100, "дней"], [111, "дней"], [121, "день"]]) {
    assert.match(render(activity({ streakDays: count })), new RegExp(`${count} ${word} подряд`));
  }
});

test("unknown history is never presented as zero played days", () => {
  assert.equal(render(), "");
  assert.equal(render(null), "");
  for (const snapshot of [activity({ available: false }), {}, activity({ streakDays: null }), activity({ streakDays: -1 }), activity({ streakDays: 1.5 }), activity({ streakDays: Infinity })]) {
    const html = render(snapshot);
    assert.match(html, /История дней временно недоступна/);
    assert.doesNotMatch(html, /data-streak=|play-activity__day|<svg|role="alert"/);
  }
});

test("only validated counters reach Home, even for malformed history", () => {
  const marker = '<img src=x onerror="evil()">';
  const html = render(activity({profileId: marker, today: marker, days: [{date:marker, played:true}]}));
  assert.equal(html, render(activity()));
  assert.doesNotMatch(html, /<img|onerror|evil|style=|onclick=/);
  assert.match(render(activity({streakDays: marker})), /История дней временно недоступна/);
});

test("only the two numbers are needed, even across local date changes", () => {
  const compact = {totalDays: 127, streakDays: 10};
  assert.equal(render(compact), render(activity(compact)));
  assert.match(render(compact), /play-activity__flame--orange/);
  assert.match(render({totalDays:127, streakDays:0}), /data-total="127"/);
  assert.doesNotMatch(render({totalDays:127, streakDays:0}), /<svg/);
});

test("browser export is pure and does not register notifications or launch timers", () => {
  const context = { window: {}, Intl };
  const source = fs.readFileSync(path.join(__dirname, "../ui/play-activity.js"), "utf8");
  vm.runInNewContext(source, context);
  assert.equal(typeof context.window.PlayActivityUI.render, "function");
  assert.equal(Object.isFrozen(context.window.PlayActivityUI), true);
  assert.equal(context.window.PlayActivityUI.render(activity()), render(activity()));
});

test("a poll updates only an existing Home counters, including unavailable recovery", () => {
  let widget = { outerHTML: "initial" };
  const context = { window: {}, Intl, document: {
    querySelector(selector) {
      assert.equal(selector, ".hero .actions > .play-activity");
      return widget;
    },
  } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../ui/play-activity.js"), "utf8"), context);
  const { update } = context.window.PlayActivityUI;
  assert.equal(update(null), false);
  assert.equal(widget.outerHTML, "initial");
  assert.equal(update(activity({ available: false })), true);
  assert.match(widget.outerHTML, /История дней временно недоступна/);
  assert.equal(update(activity({ streakDays: 10 })), true);
  assert.match(widget.outerHTML, /data-streak="10"/);
  assert.doesNotMatch(widget.outerHTML, /data-date/);
  widget = null;
  assert.equal(update(activity()), false);
});
