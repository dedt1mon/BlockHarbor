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

function squares(html) {
  return Array.from(html.matchAll(/<span class="play-activity__day(?: is-played)?"[^>]*><\/span>/g), match => match[0]);
}

test("selected-build calendar has 20 ordered dates ending on local today", () => {
  const html = render(activity());
  const items = squares(html);
  assert.equal(items.length, 20);
  assert.match(items[0], /data-date="2026-11-13"/);
  assert.match(items.at(-1), /data-date="2026-12-02"/);
  assert.equal(items.filter(item => item.includes('data-played="true"')).length, 1);
  assert.equal(items.filter(item => item.includes('aria-current="date"')).length, 1);
  assert.match(items.at(-1), /2 декабря 2026/);
  assert.match(items.at(-1), /сегодня: играл в этой сборке/);
  assert.match(html, /Дни в этой сборке/);
  assert.match(html, /aria-label="Последние 20 дней в выбранной сборке"/);
  assert.match(html, /Серия Minecraft/);
  assert.match(html, /data-streak="1"/);
  assert.match(html, /1 день подряд/);
  assert.doesNotMatch(html, /<button|tabindex=|<svg/);
});

test("global series does not fill a different build's square", () => {
  const html = render(activity({ streakDays: 25, days: [
    { date: "2026-12-01", played: true, anyPlayed: true },
    { date: "2026-12-02", played: false, anyPlayed: true },
  ] }));
  const items = squares(html);
  assert.match(items.at(-2), /data-played="true"/);
  assert.match(items.at(-1), /data-played="false"/);
  assert.match(items.at(-1), /играл в другой сборке/);
  assert.match(html, /data-streak="25"/);
  assert.match(html, /Считается игра в любой сборке/);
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
  for (const snapshot of [activity({ available: false }), {}, activity({ today: "2026-02-30" }),
    activity({ days: null }), activity({ streakDays: -1 }), activity({ streakDays: 1.5 }), activity({ streakDays: Infinity })]) {
    const html = render(snapshot);
    assert.match(html, /История дней временно недоступна/);
    assert.doesNotMatch(html, /data-streak=|play-activity__day|<svg|role="alert"/);
  }
});

test("malformed and future dates cannot inject markup or invent additional squares", () => {
  const html = render(activity({ profileId: '<img src=x onerror="evil()">', days: [
    { date: '2026-12-02"><img src=x onerror="evil()">', played: true },
    { date: "2026-12-03", played: true }, { date: "2026-02-30", played: true },
    { date: "2026-11-12", played: true }, { date: "2026-12-02", played: "true" },
    null, "2026-12-02", { date: "2026-12-02", played: false },
  ] }));
  assert.equal(squares(html).length, 20);
  assert.equal(squares(html).filter(item => item.includes('data-played="true"')).length, 0);
  assert.doesNotMatch(html, /<img|onerror|evil|style=|onclick=/);
  assert.match(squares(html).at(-1), /сегодня: ещё не играл/);
});

test("duplicate observed dates merge while leaving one square per day", () => {
  const html = render(activity({ days: [
    { date: "2026-12-02", played: true }, { date: "2026-12-02", played: false },
  ] }));
  assert.equal(squares(html).length, 20);
  assert.equal(squares(html).filter(item => item.includes('data-played="true"')).length, 1);
});

test("leap-day labels follow the supplied calendar date in any host timezone", () => {
  const previous = process.env.TZ;
  try {
    for (const timezone of ["Pacific/Kiritimati", "America/Los_Angeles", "UTC"]) {
      process.env.TZ = timezone;
      const items = squares(render(activity({ today: "2024-03-01", days: [
        { date: "2024-02-29", played: true, anyPlayed: true },
      ] })));
      assert.match(items.at(-2), /data-date="2024-02-29"/);
      assert.match(items.at(-2), /29 февраля 2024/);
      assert.match(items.at(-1), /data-date="2024-03-01"/);
    }
  } finally {
    if (previous === undefined) delete process.env.TZ;
    else process.env.TZ = previous;
  }
});

test("browser export is pure and does not register notifications or launch timers", () => {
  const context = { window: {}, Intl };
  const source = fs.readFileSync(path.join(__dirname, "../ui/play-activity.js"), "utf8");
  vm.runInNewContext(source, context);
  assert.equal(typeof context.window.PlayActivityUI.render, "function");
  assert.equal(Object.isFrozen(context.window.PlayActivityUI), true);
  assert.equal(context.window.PlayActivityUI.render(activity()), render(activity()));
});

test("a poll updates only an existing Home calendar, including unavailable recovery", () => {
  let widget = { outerHTML: "initial" };
  const context = { window: {}, Intl, document: {
    querySelector(selector) {
      assert.equal(selector, ".hero-body > .play-activity");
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
  assert.equal(squares(widget.outerHTML).length, 20);
  widget = null;
  assert.equal(update(activity()), false);
});
