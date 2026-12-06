/* Local, source-owned UI messages. No network translation or DOM text guessing. */
(function (root, factory) {
  const core = typeof module === "object" && module.exports ? require("./i18n-core.js") : root.BlockHarborMessagesCore;
  const extra = typeof module === "object" && module.exports ? require("./i18n-extra.js") : root.BlockHarborMessagesExtra;
  const api = factory(root, core || {}, extra || {});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.BlockHarborI18n = api;
})(globalThis, (root, core, extra) => {
  "use strict";
  const languages = Object.freeze([
    {code: "ru", name: "Русский"}, {code: "en", name: "English"},
    {code: "de", name: "Deutsch"}, {code: "es", name: "Español"},
    {code: "fr", name: "Français"}, {code: "pt-BR", name: "Português (Brasil)"},
    {code: "pl", name: "Polski"}, {code: "zh-CN", name: "简体中文"},
    {code: "ja", name: "日本語"}, {code: "ar", name: "العربية"},
  ].map(Object.freeze));
  const allowed = new Set(languages.map(row => row.code));
  const localeCodes = {ru: "ru-RU", en: "en-US", de: "de-DE", es: "es-ES", fr: "fr-FR", "pt-BR": "pt-BR", pl: "pl-PL", "zh-CN": "zh-CN", ja: "ja-JP", ar: "ar"};
  const messages = Object.freeze(Object.assign(Object.create(null), extra, core));
  const formatters = new Map();
  // IDs mirror launcher/catalog_filters.py; unrecognized metadata stays untouched.
  const catalogLabels = {
    "groups": {
      "category": "Категория",
      "feature": "Особенности",
      "resolution": "Разрешение",
      "performance": "Нагрузка на компьютер",
      "renderer": "Загрузчик шейдеров",
      "environment": "Сторона установки",
      "license": "Лицензия",
      "exclude": "Дополнительные исключения",
      "loader": "Загрузчик"
    },
    "options": {
      "adventure": "Приключения",
      "cursed": "Необычные",
      "decoration": "Декор",
      "economy": "Экономика",
      "equipment": "Экипировка",
      "food": "Еда",
      "game-mechanics": "Игровая механика",
      "library": "Библиотеки",
      "magic": "Магия",
      "management": "Управление",
      "minigame": "Мини-игры",
      "mobs": "Мобы",
      "optimization": "Оптимизация",
      "social": "Общение",
      "storage": "Хранение",
      "technology": "Технологии",
      "transportation": "Транспорт",
      "utility": "Утилиты",
      "worldgen": "Генерация мира",
      "client": "Клиент",
      "server": "Сервер",
      "cartoon": "Мультяшные",
      "fantasy": "Фэнтези",
      "realistic": "Реализм",
      "semi-realistic": "Полуреализм",
      "vanilla-like": "В стиле Minecraft",
      "atmosphere": "Атмосфера",
      "bloom": "Свечение",
      "colored-lighting": "Цветное освещение",
      "foliage": "Растительность",
      "path-tracing": "Трассировка путей",
      "pbr": "PBR",
      "reflections": "Отражения",
      "shadows": "Тени",
      "potato": "Минимальная",
      "low": "Низкая",
      "medium": "Средняя",
      "high": "Высокая",
      "screenshot": "Для скриншотов",
      "iris": "Iris",
      "optifine": "OptiFine",
      "vanilla": "Vanilla Shader",
      "canvas": "Canvas",
      "combat": "Бой",
      "modded": "Для модов",
      "simplistic": "Упрощённые",
      "themed": "Тематические",
      "tweaks": "Небольшие изменения",
      "audio": "Звуки",
      "blocks": "Блоки",
      "core-shaders": "Встроенные шейдеры",
      "entities": "Сущности",
      "environment": "Окружение",
      "fonts": "Шрифты",
      "gui": "Интерфейс",
      "items": "Предметы",
      "locale": "Переводы",
      "models": "Модели",
      "8x-": "8× и ниже",
      "512x+": "512× и выше",
      "open_source": "Открытый исходный код",
      "ai_content": "Контент, созданный ИИ",
      "ai_content_code": "Код, созданный ИИ",
      "ai_content_assets": "Ресурсы, созданные ИИ",
      "ai_content_text": "Текст, созданный ИИ",
      "ai_functionality": "Функции ИИ",
      "advertisements": "Реклама",
      "epilepsy_triggers": "Мигающие эффекты",
      "paid_features": "Платные функции",
      "archived": "Архивные проекты",
      "system_interactions": "Взаимодействие с системой",
      "telemetry": "Любая телеметрия",
      "telemetry_opt_in": "Телеметрия по согласию",
      "telemetry_opt_out": "Телеметрия с возможностью отключения",
      "telemetry_always_active": "Неотключаемая телеметрия",
      "plugin": "Плагины",
      "datapack": "Дата-паки"
    },
    "sort": {
      "relevance": "По релевантности",
      "downloads": "По скачиваниям",
      "follows": "По подписчикам",
      "newest": "По дате публикации",
      "updated": "По дате обновления"
    },
    "allowed": {
      "category": [
        "adventure",
        "cartoon",
        "combat",
        "cursed",
        "decoration",
        "economy",
        "equipment",
        "fantasy",
        "food",
        "game-mechanics",
        "library",
        "magic",
        "management",
        "minigame",
        "mobs",
        "modded",
        "optimization",
        "realistic",
        "semi-realistic",
        "simplistic",
        "social",
        "storage",
        "technology",
        "themed",
        "transportation",
        "tweaks",
        "utility",
        "vanilla-like",
        "worldgen"
      ],
      "environment": [
        "client",
        "server"
      ],
      "feature": [
        "atmosphere",
        "audio",
        "blocks",
        "bloom",
        "colored-lighting",
        "core-shaders",
        "entities",
        "environment",
        "equipment",
        "foliage",
        "fonts",
        "gui",
        "items",
        "locale",
        "models",
        "path-tracing",
        "pbr",
        "reflections",
        "shadows"
      ],
      "performance": [
        "high",
        "low",
        "medium",
        "potato",
        "screenshot"
      ],
      "renderer": [
        "canvas",
        "iris",
        "optifine",
        "vanilla"
      ],
      "resolution": [
        "128x",
        "16x",
        "256x",
        "32x",
        "48x",
        "512x+",
        "64x",
        "8x-"
      ],
      "license": [
        "open_source"
      ],
      "exclude": [
        "advertisements",
        "ai_content",
        "ai_content_assets",
        "ai_content_code",
        "ai_content_text",
        "ai_functionality",
        "archived",
        "datapack",
        "epilepsy_triggers",
        "paid_features",
        "plugin",
        "system_interactions",
        "telemetry",
        "telemetry_always_active",
        "telemetry_opt_in",
        "telemetry_opt_out"
      ]
    }
  };
  const normalize = value => typeof value === "string" && allowed.has(value) ? value : "ru";
  let language = "ru";
  try { language = normalize(root.localStorage?.getItem("blockharbor-language")); } catch { /* Private modes can deny storage. */ }
  const escape = value => String(value).replace(/[&<>"']/g, char => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);

  function text(key) {
    if (typeof key !== "string" || language === "ru") return key;
    const entry = messages[key];
    return entry?.[language] || entry?.en || key;
  }

  function catalogLabel(kind, id, fallback, groupId = "") {
    // Translate only our catalog schema IDs, never arbitrary provider text.
    // Options additionally belong to a known group; loader names are brands.
    if (typeof id !== "string") return fallback;
    const table = kind === "group" ? catalogLabels.groups : kind === "sort" ? catalogLabels.sort : kind === "option" ? catalogLabels.options : null;
    if (!table || !Object.hasOwn(table, id)) return fallback;
    if (kind === "option") {
      const options = Object.hasOwn(catalogLabels.allowed, groupId) ? catalogLabels.allowed[groupId] : null;
      if (!options?.includes(id)) return fallback;
    }
    return text(table[id]);
  }

  // Only source literals and template static parts call this function. Dynamic
  // values (instance names, paths, logs and catalog descriptions) are untouched.
  // Partial HTML literals are common in the original renderer, so boundaries
  // include quotes and angle brackets instead of parsing incomplete markup.
  function source(literal) {
    if (language === "ru" || typeof literal !== "string") return literal;
    const html = /[<>]|(?:aria-label|title|alt|placeholder)\s*=/.test(literal);
    return literal.replace(/[^<>"'\n]*[А-Яа-яЁё][^<>"'\n]*/gu, fragment => {
      const key = fragment.trim();
      const translated = text(key);
      if (translated === key) return fragment;
      const start = fragment.length - fragment.trimStart().length;
      const end = fragment.length - fragment.trimEnd().length;
      return fragment.slice(0, start) + (html ? escape(translated) : translated) + (end ? fragment.slice(-end) : "");
    });
  }

  function html(parts, ...values) {
    return parts.reduce((result, part, index) => result + source(part) + (index < values.length ? values[index] : ""), "");
  }

  function applyStatic(container = root.document) {
    if (!container?.querySelectorAll) return;
    for (const node of container.querySelectorAll("[data-i18n]")) node.textContent = text(node.getAttribute("data-i18n"));
    for (const attr of ["title", "aria-label", "placeholder", "alt"]) {
      for (const node of container.querySelectorAll(`[data-i18n-${attr}]`)) node.setAttribute(attr, text(node.getAttribute(`data-i18n-${attr}`)));
    }
  }

  function setLanguage(value) {
    const next = normalize(value), changed = next !== language;
    language = next;
    if (changed) formatters.clear();
    if (root.document?.documentElement) {
      root.document.documentElement.lang = language;
      root.document.documentElement.dir = language === "ar" ? "rtl" : "ltr";
    }
    try { root.localStorage?.setItem("blockharbor-language", language); } catch { /* The backend remains authoritative. */ }
    applyStatic();
    return changed;
  }

  function plural(count, forms) {
    const category = new Intl.PluralRules(localeCodes[language]).select(Number(count));
    // Some languages have categories absent from the Russian source forms
    // (Arabic has zero and two). Keep these forms in the source-owned catalog.
    const localized = messages[forms.one]?.plural?.[language]?.[category];
    if (typeof localized === "string") return localized;
    return text(forms[category] || forms.other || forms.many || forms.one || "");
  }

  function formatter(kind, options) {
    const key = kind + ":" + JSON.stringify(options || {});
    if (!formatters.has(key)) {
      if (formatters.size >= 32) formatters.clear();
      formatters.set(key, new Intl[kind](localeCodes[language], options));
    }
    return formatters.get(key);
  }
  const number = (value, options) => formatter("NumberFormat", options).format(value);
  const date = (value, options) => formatter("DateTimeFormat", options).format(value);
  setLanguage(language);
  return Object.freeze({languages, normalize, text, source, html, applyStatic, setLanguage, plural, number, date, catalogLabel,
    get language() { return language; }, get locale() { return localeCodes[language]; },
    // Exposed for release checks; this is only bundled public interface text.
    messages,
  });
});
