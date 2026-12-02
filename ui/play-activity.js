/* One calendar square per local date; the backend owns the observed history.
   This renderer never infers play from an open launcher or a pending launch. */
((root, factory) => {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.PlayActivityUI = api;
})(typeof window === "object" ? window : globalThis, () => {
  "use strict";
  const DAY = 86400000;
  const WINDOW = 20;
  const colors = [
    { threshold: 100, name: "green", title: "Зелёное" },
    { threshold: 75, name: "purple", title: "Фиолетовое" },
    { threshold: 50, name: "blue", title: "Синее" },
    { threshold: 25, name: "red", title: "Красное" },
    { threshold: 10, name: "orange", title: "Оранжевое" },
  ];
  const dateFormat = new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "long", year: "numeric", timeZone: "UTC",
  });
  const numberFormat = new Intl.NumberFormat("ru-RU");
  const escape = value => String(value).replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);

  function dateValue(value) {
    if (typeof value !== "string" || !/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value)
        || value.startsWith("0000")) return null;
    const date = new Date(value + "T12:00:00Z");
    if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) return null;
    return date;
  }

  function dayWord(value) {
    const tens = value % 100, units = value % 10;
    if (tens >= 11 && tens <= 14) return "дней";
    if (units === 1) return "день";
    return units >= 2 && units <= 4 ? "дня" : "дней";
  }

  function flame(value) {
    const color = colors.find(row => value >= row.threshold);
    if (!color) return "";
    const label = `${color.title} пламя: от ${color.threshold} дней подряд`;
    return `<svg class="play-activity__flame play-activity__flame--${color.name}" viewBox="0 0 24 28" role="img" aria-label="${label}"><title>${label}</title><path fill="currentColor" d="M13.6 1.8c.7 4.5-1.9 6.4-3.4 8.9C8.6 8.7 8.2 7.1 8.3 5.5 4.1 9.1 2.7 12.7 3.3 16.8c.7 5 4.4 8.7 9.2 8.7 5.2 0 9-3.9 9-9 .1-3.7-1.6-6.9-4.1-8.9.2 3-1 4.4-2.3 5.5.4-3.8.6-6.4-1.5-11.3Z"/><path fill="currentColor" class="play-activity__flame-core" d="M12.2 13.1c.3 2.6-2.9 4.2-2.9 6.5 0 1.9 1.3 3.1 3.1 3.1s3.2-1.4 3.2-3.3c0-2.1-1.3-4.1-3.4-6.3Z"/></svg>`;
  }

  function unavailable() {
    return '<div class="play-activity play-activity--unavailable"><p>История дней временно недоступна</p></div>';
  }

  function render(activity) {
    if (!activity || typeof activity !== "object") return "";
    if (activity.available === false) return unavailable();
    const today = dateValue(activity.today);
    const streak = activity.streakDays;
    if (!today || !Array.isArray(activity.days) || !Number.isSafeInteger(streak) || streak < 0) return unavailable();
    const first = today.getTime() - (WINDOW - 1) * DAY;
    if (new Date(first).getUTCFullYear() < 1) return unavailable();
    const observed = new Map();
    for (const row of activity.days) {
      if (!row || typeof row !== "object") continue;
      const day = dateValue(row.date);
      if (!day || day.getTime() < first || day > today) continue;
      const previous = observed.get(row.date);
      const played = row.played === true || previous?.played === true;
      const anyPlayed = played || row.anyPlayed === true || previous?.anyPlayed === true;
      observed.set(row.date, { played, anyPlayed });
    }
    const dates = Array.from({ length: WINDOW }, (_, index) => {
      // UTC arithmetic formats a pure calendar date without applying another
      // timezone to the local date already supplied by the launcher.
      const date = new Date(first + index * DAY);
      const key = date.toISOString().slice(0, 10);
      const row = observed.get(key);
      const played = row?.played === true;
      const current = key === activity.today;
      const status = played ? "играл в этой сборке" : row?.anyPlayed ? "играл в другой сборке" : current ? "ещё не играл" : "не играл";
      const label = escape(`${dateFormat.format(date)}${current ? " — сегодня" : ""}: ${status}`);
      return `<span class="play-activity__day${played ? " is-played" : ""}" role="listitem" data-date="${key}" data-played="${played}" aria-label="${label}" title="${label}"${current ? ' aria-current="date"' : ""}></span>`;
    }).join("");
    const summary = `${numberFormat.format(streak)} ${dayWord(streak)} подряд`;
    const detail = "Считается игра в любой сборке. Серия сбрасывается после целого дня без игры.";
    return `<section class="play-activity" aria-label="Дни в Minecraft"><div class="play-activity__layout"><div class="play-activity__calendar"><div class="play-activity__label">Дни в этой сборке</div><div class="play-activity__days" role="list" aria-label="Последние ${WINDOW} дней в выбранной сборке">${dates}</div></div><div class="play-activity__streak" title="${detail}"><div class="play-activity__label">Серия Minecraft</div><div class="play-activity__count" data-streak="${streak}"><strong aria-label="${escape(summary)}">${numberFormat.format(streak)} <span>${dayWord(streak)} подряд</span></strong>${flame(streak)}</div><span class="play-activity__sr">${detail}</span></div></div></section>`;
  }

  function update(activity) {
    const widget = typeof document === "object" ? document.querySelector(".hero-body > .play-activity") : null;
    if (!widget) return false;
    const markup = render(activity);
    if (!markup) return false;
    // Polling replaces only the read-only calendar. It must not reset the
    // hero, its running-game buttons, another page or a settings draft.
    widget.outerHTML = markup;
    return true;
  }

  return Object.freeze({ render, update });
});
