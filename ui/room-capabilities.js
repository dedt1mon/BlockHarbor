"use strict";
// Static capability advice does not carry room authority or drive actions.
(function (root, factory) {
  const value = factory(root);
  if (typeof module === "object" && module.exports) module.exports = value;
  else root.RoomCapabilitiesUI = value;
})(globalThis, root => {
  const features = ["transport", "worldDetection", "automaticJoin", "skinDisplay", "liveSkinChange", "voice"];
  const statuses = {recipe: "После проверки компонентов", catalog: "Есть в каталоге", component: "Есть компонент",
    manual: "Вручную", unavailable: "Недоступно"};
  const labels = {transport: "Подключение", worldDetection: "Обнаружение мира", automaticJoin: "Автоматический вход",
    skinDisplay: "Отображение скинов", liveSkinChange: "Смена скина в игре", voice: "Голосовой канал"};
  const titles = {e4steam: "Компоненты обычной игры", room: "Комнаты и отдельные скины окон", tcp: "Соединение Vanilla через Steam"};
  const explanations = {
    "pinned-e4steam": "e4steam подготавливается при запуске поддержанной сборки.",
    "read-only-status": "Адаптер показывает состояние комнаты, но не подтверждает вход в выбранный мир.",
    "e4steam-menu": "Вход выполняется через меню e4steam в Minecraft.",
    "ordinary-skin-source": "Обычный источник скинов; отдельная внешность окон требует адаптера комнаты.",
    "quickskin-menu": "Выбор через меню Quick Skin после подготовки компонентов.",
    "skinss-menu": "Выбор через меню Skinss+ после подготовки компонентов.",
    "skinss-command": "Выбор через команды Skinss+ после подготовки компонентов.",
    "voice-not-verified": "Работа голосового канала для этого сочетания не подтверждена.",
    "no-catalog-component": "Для выбранной версии нет проверенного компонента в каталоге.",
    "no-world-adapter": "Для выбранной версии нет адаптера обнаружения мира.",
    "no-skin-selector": "Для выбранной версии нет проверенного игрового меню скинов.",
    "room-recipe-mismatch": "Для комнат и отдельных скинов окон нужны Minecraft 1.21.1 и NeoForge 21.1.267.",
    "loader-pin-required": "Сначала подготовь сборку, чтобы подтвердить точную версию загрузчика.",
    "owned-room-recipe": "Доступно после проверки компонентов, текущего мира и разрешения хозяина.",
    "owned-appearance-recipe": "Нужны Quick Skin 5.0.2, Architectury 13.0.12 и подтверждение игрового окна.",
    "platform-unavailable": "Эти возможности подготовлены для Windows x64.",
    "tcp-recipe-mismatch": "Этот способ соединения подготовлен только для Minecraft 1.21.1 Vanilla.",
    "tcp-component-pending": "Отдельный компонент соединения ещё не включён в этой сборке лаунчера.",
    "owned-tcp-component": "Передаётся обычное соединение Minecraft; проверка аккаунта остаётся в игре.",
    "confirm-lan-world": "Хозяин открывает мир для сети и подтверждает выбранный мир в лаунчере.",
    "manual-loopback-join": "Гость вручную вводит локальный адрес, показанный лаунчером.",
    "no-private-appearance": "Отдельная внешность окон через этот способ соединения недоступна.",
    "tcp-no-udp": "Отдельный UDP-канал голосовых модов через TCP не передаётся."
  };
  const expectedStatus = {
    "pinned-e4steam": "catalog", "read-only-status": "component", "e4steam-menu": "manual",
    "ordinary-skin-source": "catalog", "quickskin-menu": "catalog", "skinss-menu": "catalog", "skinss-command": "catalog",
    "owned-room-recipe": "recipe", "owned-appearance-recipe": "recipe", "owned-tcp-component": "component",
    "confirm-lan-world": "manual", "manual-loopback-join": "manual"
  };
  const fields = (value, names) => value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));
  const token = value => typeof value === "string" && (value === "" || /^[A-Za-z0-9._+\-]{1,80}$/.test(value));
  const escape = value => String(value).replace(/[&<>"']/g, character => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[character]);
  const text = value => root.BlockHarborI18n?.source(value) ?? value;

  function decode(value) {
    if (!fields(value, ["format", "selection", "platform", "liveAcceptance", "routes"]) ||
        value.format !== "BlockHarborRoomCapabilities/1" || value.liveAcceptance !== "NOT_RUN" ||
        !["windows-x64", "unsupported"].includes(value.platform) ||
        !fields(value.selection, ["version", "loader", "loaderVersion"]) ||
        !Object.values(value.selection).every(token) || !Array.isArray(value.routes) || value.routes.length !== 3) return null;
    const selection = {...value.selection}, routes = [];
    for (let index = 0; index < 3; index++) {
      const row = value.routes[index], id = ["e4steam", "room", "tcp"][index];
      if (!fields(row, ["id", "family", "recipe", "componentVersion", "capabilities"]) || row.id !== id ||
          !token(row.componentVersion) || !fields(row.capabilities, features)) return null;
      if (id === "e4steam" && (!["modern", "retro", "none"].includes(row.family) || row.recipe !== null) ||
          id === "room" && (row.family !== "neoforge" || row.recipe !== "minecraft-1.21.1-neoforge-21.1.267" || row.componentVersion !== "") ||
          id === "tcp" && (row.family !== "vanilla" || row.recipe !== "minecraft-1.21.1-vanilla-tcp-v1" || row.componentVersion !== "")) return null;
      const capabilities = {};
      for (const feature of features) {
        const item = row.capabilities[feature];
        if (!fields(item, ["status", "reason"]) || !Object.hasOwn(statuses, item.status) ||
            !Object.hasOwn(explanations, item.reason) || item.status !== (expectedStatus[item.reason] || "unavailable") ||
            value.platform === "unsupported" && item.reason !== "platform-unavailable" ||
            value.platform !== "unsupported" && item.reason === "platform-unavailable" ||
            feature === "voice" && item.status !== "unavailable" ||
            id === "e4steam" && item.status === "recipe") return null;
        capabilities[feature] = {...item};
      }
      if (id === "room") {
        const exact = selection.version === "1.21.1" && selection.loader === "neoforge" && selection.loaderVersion === "21.1.267";
        if (features.some(feature => capabilities[feature].status !== "unavailable" &&
            (!exact || feature === "voice" || capabilities[feature].status !== "recipe"))) return null;
      }
      if (id === "tcp") {
        const exact = selection.version === "1.21.1" && selection.loader === "vanilla" && selection.loaderVersion === "";
        if (features.some(feature => capabilities[feature].status !== "unavailable" &&
            (!exact || !["transport", "worldDetection", "automaticJoin"].includes(feature))) ||
            features.some(feature => capabilities[feature].status !== "unavailable") && (capabilities.transport.reason !== "owned-tcp-component" ||
              capabilities.worldDetection.reason !== "confirm-lan-world" || capabilities.automaticJoin.reason !== "manual-loopback-join")) return null;
      }
      routes.push({...row, capabilities});
    }
    return {format: value.format, selection, platform: value.platform, liveAcceptance: value.liveAcceptance, routes};
  }

  function render(input) {
    if (input === undefined || input === null) return "";
    const value = decode(input);
    if (!value) return '<p class="note" data-room-capabilities-error>' + escape(text("Не удалось прочитать матрицу возможностей.")) + '</p>';
    const selected = [value.selection.version, value.selection.loader, value.selection.loaderVersion].filter(Boolean).join(" · ");
    const rows = value.routes.map(row => {
      const active = features.some(feature => row.capabilities[feature].status !== "unavailable");
      const content = active ? '<ul class="room-capabilities-list">' + features.map(feature => {
        const item = row.capabilities[feature];
        return '<li data-capability="' + feature + '" data-capability-status="' + item.status + '"><strong>' +
          escape(text(labels[feature])) + '</strong> · ' + escape(text(statuses[item.status])) + '<p class="note">' +
          escape(text(explanations[item.reason])) + '</p></li>';
      }).join("") + '</ul>' : '<p class="note">' + escape(text(explanations[row.capabilities.transport.reason])) + '</p>';
      return '<section class="room-capability-route" data-capability-route="' + row.id + '"><h4>' + escape(text(titles[row.id])) +
        (row.componentVersion ? ' · e4steam ' + escape(row.componentVersion) : '') + '</h4>' + content + '</section>';
    }).join("");
    return '<details class="panel room-capabilities" data-room-capabilities><summary>' +
      escape(text("Возможности выбранной сборки")) + '</summary><p class="note" data-capability-selection>' +
      escape(selected || text("Сборка не выбрана")) + '</p><p class="note">' +
      escape(text("Наличие компонента в каталоге не подтверждает его работу в текущем игровом окне.")) + '</p>' + rows +
      '<p class="note" data-capability-acceptance>' + escape(text("Отдельная проверка этих сочетаний на двух компьютерах пока не подтверждена.")) +
      '</p></details>';
  }

  return Object.freeze({decode, render});
});
