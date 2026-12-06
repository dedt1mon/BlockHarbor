const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function harness({direction = "ltr", innerWidth = 800, bellBounds = {left: 400, right: 444}} = {}) {
  const classes = new Set(), timers = new Map();
  let sequence = 0;
  const pill = {hidden: true, dataset: {}, style: {}, textContent: "", classList: {add: value => classes.add(value), remove: value => classes.delete(value)}};
  const dot = {hidden: true}, bell = {querySelector: () => dot, setAttribute() {}, getBoundingClientRect: () => bellBounds};
  const documentElement = {dir: direction};
  const context = {
    window: {innerWidth}, innerWidth, state: {experience: {}}, URLSearchParams,
    document: {documentElement, addEventListener() {}, querySelector: selector => selector === ".notification-bell" ? bell : selector === "#notificationArrival" ? pill : null},
    setTimeout: callback => { const id = ++sequence; timers.set(id, callback); return id; },
    clearTimeout: id => timers.delete(id),
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/experience.js"), "utf8"), context);
  return {pill, dot, classes, timers, documentElement, observe: context.window.ExperienceUI.observeNotifications,
    advance() { const [id, callback] = timers.entries().next().value; timers.delete(id); callback(); }};
}
const event = (id, message = "Готово", read = false) => ({id, message, level: "success", read});

test("opening or reloading a window never animates the existing notification history", () => {
  const h = harness();
  h.observe(1, event(12, "Старое уведомление"));
  assert.equal(h.pill.hidden, true);
  assert.equal(h.dot.hidden, false);
  assert.equal(h.timers.size, 0);
  h.observe(1, event(12));
  assert.equal(h.timers.size, 0);
});

test("a new event animates once even if the unread count stays unchanged", () => {
  const h = harness();
  h.observe(1, event(1));
  h.observe(1, event(2, "Сборка установлена"));
  assert.equal(h.pill.hidden, false);
  assert.equal(h.pill.textContent, "Сборка установлена");
  assert.equal(h.timers.size, 1);
  h.observe(1, event(2, "Повторный снимок"));
  h.observe(1, event(1, "Задержавшийся снимок"));
  assert.equal(h.pill.textContent, "Сборка установлена");
  assert.equal(h.timers.size, 1);
  h.advance();
  assert.equal(h.classes.has("is-leaving"), true);
  h.advance();
  assert.equal(h.pill.hidden, true);
  assert.equal(h.timers.size, 0);
});

test("successive arrivals stay ordered and clearing history does not replay old IDs", () => {
  const h = harness();
  h.observe(0, null);
  h.observe(1, event(1, "Первое"));
  h.observe(2, event(2, "Второе"));
  assert.equal(h.pill.textContent, "Первое");
  h.advance(); h.advance();
  assert.equal(h.pill.textContent, "Второе");
  h.advance(); h.advance();
  h.observe(0, null);
  h.observe(1, event(2, "Старое"));
  assert.equal(h.pill.hidden, true);
  h.observe(1, event(3, "После очистки"));
  assert.equal(h.pill.textContent, "После очистки");
});

test("an event already read in another window updates the badge without an arrival", () => {
  const h = harness();
  h.observe(0, null);
  h.observe(0, event(2, "Прочитано", true));
  assert.equal(h.pill.hidden, true);
  assert.equal(h.dot.hidden, true);
});

test("notification width follows the available side of the bell after an RTL switch", () => {
  const h = harness({innerWidth: 800, bellBounds: {left: 500, right: 544}});
  h.observe(0, null);
  h.observe(1, event(1, "LTR arrival"));
  assert.equal(h.pill.style.maxWidth, "360px");
  h.advance(); h.advance();
  h.documentElement.dir = "rtl";
  h.observe(2, event(2, "إشعار جديد"));
  assert.equal(h.pill.style.maxWidth, "242px", "RTL uses space to the right of the bell");
  assert.equal(h.pill.textContent, "إشعار جديد");
  assert.equal(h.pill.hidden, false);
  assert.equal(h.timers.size, 1);
});

test("RTL arrival width keeps the existing minimum and maximum limits", () => {
  for (const [left, right, expected] of [[80, 124, "360px"], [700, 744, "110px"]]) {
    const h = harness({direction: "rtl", innerWidth: 800, bellBounds: {left, right}});
    h.observe(0, null);
    h.observe(1, event(1));
    assert.equal(h.pill.style.maxWidth, expected);
    h.advance(); h.advance();
    assert.equal(h.pill.hidden, true);
    assert.equal(h.timers.size, 0);
  }
});
