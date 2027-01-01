"use strict";

// Keep the source labels on their individual DOM nodes. Switching language
// never reloads a view, changes a form value or reissues an IPC request.
(() => {
  const selector = document.getElementById("uiLanguage");
  if (!selector) return;
  const store = "bh4:ui:language";
  const locales = Object.keys(Coop.locales);
  const names = { ...Coop.locales, "pt-BR": "Português (Brasil)" };
  let labels;
  const attributes = ["aria-label", "title", "placeholder", "alt"];
  const originals = new WeakMap();
  const ignore = [
    "script", "style", "svg", "code", "bdi", "textarea", "[translate=no]", "[data-user-text]",
    "[contenteditable]", "#uiLanguage option", "#homeBuild option", "#taskName",
    "#mediaBuild option", "#mediaGrid strong", "#mediaGrid img", "#mediaViewerTitle",
    "#uiFont option:not([value=''])", "#contentSubtitle", ".mod-destination", ".build-row strong",
    "#gameVersion", "#loaderName", ".build-name strong",
    ".mod-info strong", ".mod-info p", ".mod-file", ".mod-hit .mod-info",
    ".pack-head", ".pack-hit p", ".world-info h3", "#worldObject", "#worldFilter option[value]:not([value=''])",
    "#dataTarget option[value]:not([value=''])", "#skinCape option", "#skins h1",
    "#packSource", "#packFilename",
    "#packDescription", "#maintNotes", "#modSyncView", "#syncDialog", "#modSync", "#coopBanner",
    "#coopDialog", "#coop [lang]", "#syncLanguage", "#coopLanguage",
    "#compatRows th", "#compatRows td:nth-child(2)", "option:not([value])"
  ].join(",");
  let current = null;
  let selection = 0;

  function phrase(key) {
    return labels?.get(key) ?? key;
  }
  function translate(source) {
    if (!labels || !/[А-Яа-яЁё]/.test(source)) return source;
    const raw = source.trim();
    const found = labels.get(raw);
    let next;
    if (found) next = found;
    else if (raw.startsWith("Копия сохранена · ")) next = phrase("Копия сохранена") + raw.slice("Копия сохранена".length);
    else if (raw === "· Выдели этот текст") next = "· " + phrase("Выдели этот текст");
    else if (raw === "Сборки / Корзина") next = raw.split(" / ").map(phrase).join(" / ");
    else if (/^Выбрать сборку «.*»$/.test(raw)) next = phrase("Выбрать сборку") + raw.slice("Выбрать сборку".length);
    else if (/^Удалить «.*» навсегда\?$/.test(raw)) next = phrase("Удалить навсегда") + raw.slice(7, -" навсегда?".length) + "?";
    else if (/^Включить мод /.test(raw)) next = phrase("Включить мод") + raw.slice("Включить мод".length);
    else if (/^У каждого дополнительного окна .* [\d.,]+ [ГМ]иБ памяти\.$/.test(raw)) {
      const [,desc,size] = raw.match(/^(.*) ([\d.,]+ [ГМ]иБ) памяти\.$/);
      next = [phrase(desc),translate(size)].join(" ") + ".";
    } else if (/^Ищем проекты для Minecraft /.test(raw)) {
      next = phrase("Ищем проекты для Minecraft") + raw.slice("Ищем проекты для Minecraft".length);
    } else if (/^.+ \(\d+\)$/.test(raw)) next = raw.replace(/^.+?(?= \(\d+\)$)/, phrase);
    // Intl.NumberFormat("ar") can format sizes with Arabic-Indic digits
    // and U+066B / U+066C separators. Keep those, translate only the unit.
    else if (/^[\p{Nd}.,\s\u066B\u066C]+ (ГиБ|МиБ|КиБ|Б)( · Рекомендуется)?$/u.test(raw)) {
      next = raw.replace(/ГиБ|МиБ|КиБ|Б|Рекомендуется/g, phrase);
    } else if (/^Скины \d+ · Копии миров \d+ · Игровые дни \d+$/.test(raw) || /^Выбрано: \d+ · Пропущено \d+$/.test(raw)) {
      next = raw.split(" · ").map(translate).join(" · ");
    } else if (/ — \d+\.|^Недостаточно места\. Освободи ещё \d+ МиБ/.test(raw)) {
      // Migration notes can contain game versions as well as a count.
      // Only replace a count in a known template, leaving the version intact.
      const count = raw.match(/(?: — |ещё )(\d+)/)[1];
      next = labels.get(raw.replace(/( — |ещё )\d+/, "$1{n}"))?.replace("{n}", count);
    } else if (raw.includes(" · ")) {
      next = raw.split(" · ").map((label, index) => {
        if (/^[\p{Nd}.,\s\u066B\u066C]+ (ГиБ|МиБ|КиБ|Б)$/u.test(label)) return translate(label);
        if (index && !/^(?:Установлено|Локальный|Рекомендуется|Не установлено|Готово|Проверка|В игре|В этой сборке|В другой сборке|Ник не задан|Подготовка…|Закрыто|Новая папка|вкл\.|выкл\.|до игры|после игры|Нет|Зима|Весна|Лето|Осень|Шейдеры|Ресурс-паки)$/.test(label)) return label;
        return phrase(label);
      }).join(" · ");
    } else if (/^Успешно подготовлено \d+ из \d+$/.test(raw)) {
      next = phrase("Успешно подготовлено") + " " + raw.match(/\d+/g).join("/");
    } else {
      const match = raw.match(/^(.+?)([ ·:]+)(\d+(?:[.,]\d+)?%?|Minecraft [\d.\-a-z]+|\d+\.\d+[^ ]* \/ [A-Za-z]+)$/);
      if (match) next = phrase(match[1]) + match[2] + match[3];
    }
    return next && next !== raw ? source.replace(raw, () => next) : source;
  }
  // An instance can legitimately be named "Играть" or "Шейдеры". A
  // marquee, a styled word or a bidi wrapper must not change its spelling.
  function userField(el) {
    switch (el.id) {
      case "heroTitle": case "modBuild": case "worldBuild":
      case "visualBuild": case "diagBuild":
        return !!active();
      case "topUser":
        return !!model && !!model.nickname;
      default:
        return false;
    }
  }
  function protectedParent(el) {
    if (!el) return false;
    if (el.closest(ignore)) return true;
    for (; el; el = el.parentElement) if (userField(el)) return true;
    return false;
  }
  function caption(el, raw) {
    // In accessible descriptions only the action is localized. A filename
    // or an instance name can itself include middle dots or status words.
    if (raw.startsWith("Выбрать сборку «")) return translate(raw);
    // A swatch has two translated labels and a live, language-independent hex value.
    if (el.hasAttribute("data-color-picker")) {
      const match = raw.match(/^(.+): выбрать оттенок (#[0-9A-Fa-f]{6})$/);
      if (match) return phrase(match[1]) + phrase(": выбрать оттенок") + " " + match[2];
    }
    const divider = raw.indexOf(" · ");
    if (divider >= 0) {
      if (el.classList.contains("appearance-inherit"))
        return raw.split(" · ").map(phrase).join(" · ");
      if (el.classList.contains("skin-item") && raw.endsWith(" · Выбран для профиля"))
        return raw.slice(0, -"Выбран для профиля".length) + phrase("Выбран для профиля");
      if (el.closest(".build-row,.pack-hit,#mediaGrid"))
        return phrase(raw.slice(0,divider)) + raw.slice(divider);
    }
    return translate(raw);
  }

  function localize(node, attr) {
    if (attr === "title" && node.id === "homeBuild") return;
    const text = attr ? node.getAttribute(attr) : node.data;
    if (!text || text.length > 8192) return;
    const values = originals.get(node);
    const key = attr || "text";
    const previous = values?.[key];
    if (text !== previous?.value && !/[А-Яа-яЁё]/.test(text)) return;
    const raw = previous?.value === text ? previous.raw : text;
    const next = attr ? caption(node,raw) : translate(raw);
    if (text === next) return;
    const record = values || {};
    record[key] = {raw, value:next};
    if (!values) originals.set(node,record);
    if (attr) node.setAttribute(attr, next);
    else node.data = next;
  }

  // Parents have already passed the exclusion check. Do not query their
  // full ancestry for every text node, image and attribute in a new list.
  function process(node) {
    if (node.nodeType === Node.TEXT_NODE) return localize(node);
    if (node.nodeType !== Node.ELEMENT_NODE || userField(node) || node.matches(ignore)) return;
    for (const attr of attributes) if (node.hasAttribute(attr)) localize(node,attr);
    for (let child = node.firstChild; child; child = child.nextSibling) process(child);
  }
  function observe() {
    if (!labels) return;
    observer.observe(document.body, {subtree:true, childList:true, characterData:true,
      attributes:true, attributeFilter:attributes});
  }
  const observer = new MutationObserver(changes => {
    // In one render a row may be inserted, populated and relabelled several
    // times. Visit only the final connected trees before the next paint.
    const roots = new Set();
    const attrs = new Map();
    for (const change of changes) {
      if (change.type === "childList") {
        // versionOptions formats these labels in the current locale itself.
        if (change.target.id === "game") continue;
        if (change.target.id === "loaderVersion") {
          // Literal version IDs are not phrases. Only the automatic row
          // needs translation, including when prepared nodes are reused.
          const first = change.target.options[0];
          if (first && !first.value) roots.add(first);
          continue;
        }
        for (const node of change.addedNodes) if (node.isConnected) roots.add(node);
      } else if (change.target.isConnected) {
        if (change.type === "characterData") roots.add(change.target);
        else {
          if (!attrs.has(change.target)) attrs.set(change.target,new Set());
          attrs.get(change.target).add(change.attributeName);
        }
      }
    }
    if (!roots.size && !attrs.size) return;
    const covered = el => {
      for (; el; el = el.parentElement) if (roots.has(el)) return true;
      return false;
    };
    observer.disconnect();
    try {
      for (const node of roots) {
        if (!covered(node.parentElement) && !protectedParent(node.parentElement)) process(node);
      }
      for (const [el, keys] of attrs) {
        if (!covered(el) && !protectedParent(el))
          for (const attr of keys) localize(el,attr);
      }
    } finally { observe(); }
  });

  function apply(lang, persist) {
    // The Rust preference usually agrees with the browser's startup value.
    // Avoid walking the whole page and resetting the active breadcrumb twice.
    if (current === lang && selector.value === lang) return true;
    const needsTranslation = labels || lang !== "ru";
    observer.disconnect();
    current = lang;
    labels = BlockHarborLocales.labels(lang);
    // Size the home action for its longest caption even when restoring
    // a saved language silently. Font and text scale stay under CSS control.
    const captions = [
      "Играть", "Запустить ещё", "Подготовка…", "Запуск…", "В очереди", "Подождите…"
    ].map(label => translate(label)).join("\n");
    document.getElementById("play").dataset.captions = captions;
    for (const play of document.querySelectorAll("#library .play")) play.dataset.captions=captions;
    selector.value = lang;
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
    if (persist) {
      try { localStorage.setItem(store,lang); } catch { /* In-memory mode. */ }
      Coop.language(lang);
      window.dispatchEvent(new CustomEvent("bhSyncLanguage", {detail:lang}));
      if (model) Coop.sync();
    }
    if (needsTranslation) process(document.body);
    // App navigation derives the crumb from the selected tab’s accessible label.
    const tab = document.querySelector("[data-view][aria-current=page]");
    const crumb = document.getElementById("crumb");
    if (tab && crumb) {
      const title = buildTools.has(page) ? translate("Настройки сборки") : tab.getAttribute("aria-label") || tab.textContent;
      if (crumb.textContent !== title) crumb.textContent = title;
    }
    observe();
    return true;
  }
  function choose(lang, persist=true, notify=false) {
    if (lang === "zh-CN") lang = "zh-Hans";
    if (!locales.includes(lang)) return false;
    const ticket = ++selection;
    const finish = loaded => {
      if (ticket !== selection) return false;
      if (!loaded) {
        selector.value = current || "ru";
        return false;
      }
      apply(lang,persist);
      if (notify) window.dispatchEvent(new CustomEvent("bhLanguage", {detail:current}));
      return true;
    };
    return BlockHarborLocales.has(lang) ? finish(true) : BlockHarborLocales.load(lang).then(finish);
  }
  selector.replaceChildren(...locales.map(code => new Option(names[code],code)));
  selector.onchange = () => choose(selector.value,true,true);

  // Only the authoritative preference initiates a language load. Respect the
  // old independent lobby selection when a setup or saved profile has one.
  const ready = Classic.localePreference.then(async persist => {
    if (selection) return;
    const initial = locales.includes(Classic.pref.language) ? Classic.pref.language : "ru";
    const activated = choose(initial, !!persist);
    const ticket = selection;
    if (!await activated) {
      if (ticket === selection && !current) apply("ru",false);
      return;
    }
    if (ticket === selection && !persist && initial !== "ru" && model) Coop.sync();
  });
  window.BlockHarborLanguage = Object.freeze({set:choose, ready, get code(){return current;}, text:translate});
})();
