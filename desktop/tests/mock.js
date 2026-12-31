// Playwright only. Not part of desktop/ui, not distributed to the WebView.
(() => {
  const saved = JSON.parse(sessionStorage.getItem("recovery"));
  const state = saved?.state || {profiles: [], deleted: [], active: "", season: "winter",
    nickname: "", memoryMb: 4096, recommendedMb: 4096, networkMode: "auto",
    maxMemoryMb: 16384};
  const mock = window.mock = {
    state, calls: [], progress: saved?.progress || {running: false}, nextId: saved?.nextId || 0,
    snapshot() {
      sessionStorage.setItem("recovery", JSON.stringify({state, progress: mock.progress, nextId: mock.nextId}));
    },
    play() {
      Object.assign(mock.progress, {running: false, playing: true, success: true, pid: 12345});
    },
    exit(code, error) {
      Object.assign(mock.progress, {running: false, playing: false, pid: null, exitCode: code,
        success: code === 0, error});
    },
    finish(success, error = null) {
      const current = mock.progress;
      current.running = false;
      current.success = success;
      current.error = error;
      if (success && current.kind === "install") {
        const profile = state.profiles.find(p => p.id === current.id);
        Object.assign(profile, {installed: true, javaMajor: 17, installedVersion: "0.18.6"});
      }
    }
  };
  function apply(op) {
    if (mock.failWrite) throw "Не удалось изменить сборку.";
    const p = state.profiles.find(p => p.id === op.id);
    switch (op.action) {
      case "create": {
        const {name, version, loader, loaderVersion} = op;
        const id = String(++mock.nextId);
        state.profiles.push({id, name, version, loader, loaderVersion, favorite: false,
          installed: false, installedVersion: null, javaMajor: null});
        if (state.active) state.home ??= state.active;
        if (!mock.progress.playing) state.active = id;
        break;
      }
      case "rename":
        if (op.expected !== p.name) throw "Название сборки изменилось.";
        p.name = op.name;
        break;
      case "season": state.season = op.season; break;
      case "starterPreference": state.starterEnabled = op.enabled; break;
      case "favoriteSelected":
        for (const row of state.profiles) if (op.ids.includes(row.id)) row.favorite = op.favorite;
        break;
      case "trashSelected":
        state.deleted.push(...state.profiles.filter(row=>op.ids.includes(row.id)));
        state.profiles=state.profiles.filter(row=>!op.ids.includes(row.id));
        if (op.ids.includes(state.active)) state.active=state.profiles[0]?.id || "";
        break;
      case "favorite": p.favorite = op.favorite; break;
      case "select": delete state.home; state.active = op.id; break;
      case "selectContext":
        state.home ??= state.active;
        state.active = op.id;
        break;
      case "delete":
        state.profiles.splice(state.profiles.indexOf(p), 1);
        state.deleted.push(p);
        if (state.active === p.id) state.active = state.profiles[0]?.id || "";
        break;
      case "restore":
        state.profiles.push(state.deleted.splice(state.deleted.findIndex(item => item.id === op.id), 1)[0]);
        if (!state.active) state.active = op.id;
        break;
      default: throw new Error("Unsupported profile operation");
    }
    if (state.home && !state.profiles.some(p=>p.id===state.home)) state.home=state.profiles[0]?.id;
    if (state.home===state.active) delete state.home;
    return structuredClone(state);
  }
  async function invoke(cmd, args) {
    if (cmd === "hub") {
      if (args.op.kind === "clearTransfers") mock.transfers=(mock.transfers||[]).filter(t=>["downloading","verifying","queued"].includes(t.state));
      if (["transfers","clearTransfers"].includes(args.op.kind)) return structuredClone(mock.transfers||[]);
      if (args.op.kind === "preferences") return mock.hubPrefs || null;
      if (args.op.kind === "save") { mock.hubPrefs = structuredClone(args.op.value); return true; }
      if (args.op.kind === "home" && mock.home) return mock.home(args.op.id);
      return {id: args.op.id, counts: {mods: 0, resourcepacks: 0, shaderpacks: 0, maps: 0, datapacks: 0, diagnostics: 0},
        activity: {totalDays: 0, streakDays: 0, flame: null, days: []}};
    }
    if (cmd === "downloads") return;
    mock.calls.push([cmd, args]);
    if (cmd.startsWith("plugin:window|")) return;
    switch (cmd) {
      case "state": return structuredClone(state);
      case "sessions": return mock.sessions(args.id, args.op);
      case "worlds": return mock.worlds(args.id, args.op);
      case "visual": return mock.visual(args.id, args.op);
      case "packs": return mock.packs(args.op);
      case "skins": return mock.skins(args.op);
      case "maintenance": return mock.maintenance(args.op);
      case "migration": return mock.migration(args.op);
      case "compatibility": return mock.compatibility(args.op);
      case "coop": return mock.coop(args.id, args.op);
      case "mods": return mock.mods(args.id, args.op);
      case "diagnostics":
        if (mock.diagnostics) return mock.diagnostics(args.id, args.op);
        if (args.op.action === "preflight") return {findings: [], active: 0, disabled: 0, approval: null};
        throw "Unexpected diagnostics action";
      case "network":
        if (mock.failWrite) throw "Не удалось сохранить настройки сети.";
        state.networkMode = args.mode;
        return structuredClone(state);
      case "preferences":
        if (mock.failWrite) throw "Не удалось изменить параметры.";
        state.nickname = args.nickname;
        state.memoryMb = args.memoryMb;
        return structuredClone(state);
      case "open_logs":
        if (mock.missingLogs) throw "Папка журналов недоступна.";
        break;
      case "versions":
        if (mock.failCatalog) throw "Не удалось открыть список версий.";
        return window.testCatalog;
      case "apply":
        if (["select","selectContext"].includes(args.op.action) && mock.beforeSelect) await mock.beforeSelect();
        return apply(args.op);
      case "loaders":
        if (args.preview) return [];
        if (args.loader === "forge") {
          await new Promise(resolve => setTimeout(resolve, 270));
          return ["47.4.0"];
        }
        if (args.loader === "quilt") throw "Нет связи с Quilt.";
        if (args.loader === "neoforge") return args.game === "1.21.1" ? ["21.1.80"] : [];
        return ["0.18.6", "0.17.3"];
      case "progress": return structuredClone(mock.progress);
      case "launch":
        if (mock.progress.playing || mock.progress.running) throw "Игра уже запущена.";
        if (mock.rejectLaunch) throw "Проверь файлы сборки.";
        if (state.accountMode === "local" && !state.nickname) throw "Ник не задан.";
        mock.progress = {id: args.id, kind: cmd, running: true, stage: "Проверка Java", done: 1, total: 4};
        break;
      case "install":
        if(args.beside && mock.backgroundInstall) return mock.backgroundInstall(args.id);
        if (mock.progress.running) throw "Загрузка уже идёт.";
        if (mock.rejectInstallation) throw "Папка игры недоступна.";
        mock.progress = {id: args.id, kind: cmd, running: true, stage: "Ресурсы Minecraft", done: 3, total: 25};
        break;
      case "close_game":
        if (!mock.progress.playing || mock.progress.id !== args.id) throw "Игра не запущена.";
        break;
      case "cancel":
        mock.finish(false);
        mock.progress.cancelled = true;
        break;
      default: throw new Error("Unsupported IPC command " + cmd);
    }
  }
  window.__TAURI_INTERNALS__ = {invoke, metadata: {currentWindow: {label: "main"}}};
  // This fallback is replaced by the real JS bundle when Tauri is installed.
  window.__TAURI__ = {core: {invoke}, window: {getCurrentWindow: () => ({
    minimize: () => invoke("plugin:window|minimize"),
    toggleMaximize: () => invoke("plugin:window|toggle_maximize"),
    close: () => invoke("plugin:window|close"),
  })}};
})();
