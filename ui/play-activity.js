// Translate only these source literals; interpolated/user values stay unchanged.
function bhPlayActivityText(literal) { return globalThis.BlockHarborI18n?.source(literal) ?? literal; }
function bhPlayActivityHtml(parts, ...values) {
  return globalThis.BlockHarborI18n?.html(parts, ...values) ?? parts.reduce((result, part, index) => result + part + (index < values.length ? values[index] : ""), "");
}
/* Total and streak are per-build counters from the launcher. An open
   window or a pending launch never counts as a played day. */
((root, factory) => {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PlayActivityUI = api;
})(typeof window === "object" ? window : globalThis, () => {
  "use strict";
  const colors = [
    { threshold: 100, name: "green", get title() { return (bhPlayActivityText("Зелёное")); } },
    { threshold: 75, name: "purple", get title() { return (bhPlayActivityText("Фиолетовое")); } },
    { threshold: 50, name: "blue", get title() { return (bhPlayActivityText("Синее")); } },
    { threshold: 25, name: "red", get title() { return (bhPlayActivityText("Красное")); } },
    { threshold: 10, name: "orange", get title() { return (bhPlayActivityText("Оранжевое")); } },
  ];
  const numberFormat = ({format: value => (globalThis.BlockHarborI18n ? globalThis.BlockHarborI18n.number(value) : new Intl.NumberFormat("ru-RU").format(value))});
  const escape = value => String(value).replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);

  function dayWord(value) {
    if (globalThis.BlockHarborI18n) return globalThis.BlockHarborI18n.plural(value,
      {one: "день", few: "дня", many: "дней", other: "дней"});
    const tens = value % 100, units = value % 10;
    if (tens >= 11 && tens <= 14) return (bhPlayActivityText("дней"));
    if (units === 1) return (bhPlayActivityText("день"));
    return units >= 2 && units <= 4 ? (bhPlayActivityText("дня")) : (bhPlayActivityText("дней"));
  }

  function flame(value) {
    const color = colors.find(row => value >= row.threshold);
    if (!color) return "";
    const label = (bhPlayActivityHtml)`${color.title} пламя: от ${color.threshold} дней подряд`;
    return `<svg class="play-activity__flame play-activity__flame--${color.name}" viewBox="0 0 24 28" role="img" aria-label="${label}"><title>${label}</title><path fill="currentColor" d="M13.6 1.8c.7 4.5-1.9 6.4-3.4 8.9C8.6 8.7 8.2 7.1 8.3 5.5 4.1 9.1 2.7 12.7 3.3 16.8c.7 5 4.4 8.7 9.2 8.7 5.2 0 9-3.9 9-9 .1-3.7-1.6-6.9-4.1-8.9.2 3-1 4.4-2.3 5.5.4-3.8.6-6.4-1.5-11.3Z"/><path fill="currentColor" class="play-activity__flame-core" d="M12.2 13.1c.3 2.6-2.9 4.2-2.9 6.5 0 1.9 1.3 3.1 3.1 3.1s3.2-1.4 3.2-3.3c0-2.1-1.3-4.1-3.4-6.3Z"/></svg>`;
  }

  function unavailable() {
    return (bhPlayActivityText('<div class="play-activity play-activity--unavailable"><p>История дней временно недоступна</p></div>'));
  }

  function render(activity) {
    if (!activity || typeof activity !== "object") return "";
    if (activity.available === false) return unavailable();
    const streak = activity.streakDays;
    if (!Number.isSafeInteger(streak) || streak < 0) return unavailable();
    const summary = (bhPlayActivityHtml)`${numberFormat.format(streak)} ${dayWord(streak)} подряд`;
    const count = activity.totalDays;
    const total = Number.isSafeInteger(count) && count >= 0 ? (bhPlayActivityHtml)`
      <div class="play-activity__total">
        <div class="play-activity__label">Всего</div>
        <strong data-total="${count}">${numberFormat.format(count)}</strong>
      </div>` : "";
    const detail = (bhPlayActivityText("Считается игра только в этой сборке. Серия сбрасывается после целого дня без игры."));
    return (bhPlayActivityHtml)`<section class="play-activity" aria-label="Дни в Minecraft">
      <div class="play-activity__label play-activity__title">Дни в этой сборке</div>
      <div class="play-activity__stats">
        ${total}
        <div class="play-activity__streak" title="${escape(detail)}">
          <div class="play-activity__label">Подряд</div>
          <div class="play-activity__count" data-streak="${streak}">
            <strong aria-label="${escape(summary)}">${numberFormat.format(streak)}</strong>${flame(streak)}
          </div>
          <span class="play-activity__sr">${escape(detail)}</span>
        </div>
      </div>
    </section>`;
  }

  function update(activity) {
    const widget = typeof document === "object" ? document.querySelector(".hero .actions > .play-activity") : null;
    if (!widget) return false;
    const markup = render(activity);
    if (!markup) return false;
    // Polling replaces only the read-only counters. It must not reset the
    // hero, its running-game buttons, another page or a settings draft.
    widget.outerHTML = markup;
    return true;
  }

  return Object.freeze({ render, update });
});
