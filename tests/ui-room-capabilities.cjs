"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const i18n = require("../ui/i18n.js");
const source = fs.readFileSync(path.join(__dirname, "../ui/room-capabilities.js"), "utf8");
const FEATURES = ["transport", "worldDetection", "automaticJoin", "skinDisplay", "liveSkinChange", "voice"];
const feature = (status, reason) => ({status, reason});
const unavailable = reason => Object.fromEntries(FEATURES.map(name => [name, feature("unavailable", reason)]));
function fixture(tcp = false) {
  const ordinary = unavailable("no-catalog-component"), room = unavailable("room-recipe-mismatch"), stream = unavailable("tcp-recipe-mismatch");
  if (tcp) {
    Object.assign(stream, {transport: feature("component", "owned-tcp-component"), worldDetection: feature("manual", "confirm-lan-world"),
      automaticJoin: feature("manual", "manual-loopback-join"), skinDisplay: feature("unavailable", "no-private-appearance"),
      liveSkinChange: feature("unavailable", "no-private-appearance"), voice: feature("unavailable", "tcp-no-udp")});
  } else {
    ordinary.transport = feature("catalog", "pinned-e4steam");
    ordinary.automaticJoin = feature("manual", "e4steam-menu");
    for (const key of FEATURES.slice(0, -1)) room[key] = feature("recipe", key.startsWith("skin") || key === "liveSkinChange"
      ? "owned-appearance-recipe" : "owned-room-recipe");
  }
  ordinary.voice = room.voice = feature("unavailable", "voice-not-verified");
  return {format: "BlockHarborRoomCapabilities/1", selection: {version: "1.21.1", loader: tcp ? "vanilla" : "neoforge", loaderVersion: tcp ? "" : "21.1.267"},
    platform: "windows-x64", liveAcceptance: "NOT_RUN", routes: [
      {id: "e4steam", family: tcp ? "none" : "modern", recipe: null, componentVersion: tcp ? "" : "0.3.8", capabilities: ordinary},
      {id: "room", family: "neoforge", recipe: "minecraft-1.21.1-neoforge-21.1.267", componentVersion: "", capabilities: room},
      {id: "tcp", family: "vanilla", recipe: "minecraft-1.21.1-vanilla-tcp-v1", componentVersion: "", capabilities: stream}
    ]};
}
function harness(language = "ru") {
  i18n.setLanguage(language);
  const context = {BlockHarborI18n: i18n};
  vm.createContext(context);
  vm.runInContext(source, context);
  return context.RoomCapabilitiesUI;
}

test("matrix distinguishes conditional room recipe from ordinary catalog components", () => {
  const ui = harness(), value = fixture(), decoded = ui.decode(value);
  assert.equal(decoded.routes[0].capabilities.transport.status, "catalog");
  assert.equal(decoded.routes[1].capabilities.transport.status, "recipe");
  assert.equal(decoded.liveAcceptance, "NOT_RUN");
  decoded.routes[1].capabilities.transport.reason = "changed";
  decoded.selection.loaderVersion = "changed";
  assert.equal(value.routes[1].capabilities.transport.reason, "owned-room-recipe");
  assert.equal(value.selection.loaderVersion, "21.1.267");
  const html = ui.render(value);
  assert.match(html, /<details class="panel room-capabilities"/);
  assert.doesNotMatch(html, /<details[^>]*\sopen[\s>]/);
  assert.match(html, /data-capability-status="recipe"/);
  assert.match(html, /каталоге/);
  assert.doesNotMatch(html, /data-act=|<button|<script|on\w+=/);
});

test("unknown schema, stronger acceptance or arbitrary status/reason is rejected", () => {
  const ui = harness();
  for (const change of [x => x.extra = true, x => x.liveAcceptance = "PASS", x => x.selection.path = "local",
    x => x.format = "BlockHarborRoomCapabilities/2", x => x.routes.push(x.routes[0]), x => x.routes.reverse(),
    x => x.routes[0].capabilities.transport.status = "connected", x => x.routes[0].capabilities.transport.reason = "<img>",
    x => x.routes[0].capabilities.transport.status = "recipe", x => x.routes[1].recipe = "all-neoforge",
    x => x.routes[1].capabilities.voice = feature("component", "owned-tcp-component")]) {
    const value = fixture(); change(value); assert.equal(ui.decode(value), null);
    assert.match(ui.render(value), /data-room-capabilities-error/);
  }
});

test("a changed or missing pin cannot retain private room capabilities", () => {
  const ui = harness();
  for (const change of [x => x.selection.loaderVersion = "", x => x.selection.loaderVersion = "21.1.266",
    x => x.selection.loader = "fabric", x => x.selection.version = "1.21.1-next"]) {
    const value = fixture(); change(value); assert.equal(ui.decode(value), null);
  }
});

test("TCP is a finite manual route and cannot advertise private skins or UDP voice", () => {
  const ui = harness(), value = fixture(true), decoded = ui.decode(value);
  assert.equal(decoded.routes[2].capabilities.automaticJoin.status, "manual");
  assert.equal(decoded.routes[2].capabilities.skinDisplay.status, "unavailable");
  assert.match(ui.render(value), /UDP/);
  for (const change of [x => x.selection.version = "1.21.2", x => x.selection.loader = "forge",
    x => x.selection.loaderVersion = "0.18.0", x => x.routes[2].capabilities.automaticJoin = feature("recipe", "owned-room-recipe"),
    x => x.routes[2].capabilities.skinDisplay = feature("catalog", "ordinary-skin-source"),
    x => x.routes[2].capabilities.voice = feature("component", "owned-tcp-component"),
    x => x.routes[2].capabilities.transport = feature("unavailable", "tcp-component-pending")]) {
    const invalid = fixture(true); change(invalid); assert.equal(ui.decode(invalid), null);
  }
});

test("unsupported platforms cannot keep an active-looking component", () => {
  const ui = harness(), value = fixture();
  value.platform = "unsupported";
  assert.equal(ui.decode(value), null);
  for (const row of value.routes) row.capabilities = unavailable("platform-unavailable");
  assert.ok(ui.decode(value));
  assert.match(ui.render(value), /Windows x64/);
  value.platform = "windows-x64";
  assert.equal(ui.decode(value), null);
});

test("untrusted strings are bounded and no rendering can inject HTML", () => {
  const ui = harness();
  for (const name of ["version", "loader", "loaderVersion"]) {
    for (const unsafe of ["<img src=x onerror=alert(1)>", "x".repeat(81), {}, 21, "line\nbreak"]) {
      const value = fixture(); value.selection[name] = unsafe;
      assert.equal(ui.decode(value), null);
      assert.doesNotMatch(ui.render(value), /<img|onerror|alert\(/);
    }
  }
  const context = {BlockHarborI18n: {source: () => '<img src=x onerror="alert(1)"> & unsafe'}};
  vm.createContext(context); vm.runInContext(source, context);
  const html = context.RoomCapabilitiesUI.render(fixture());
  assert.doesNotMatch(html, /<img/);
  assert.match(html, /&lt;img/);
  assert.equal(ui.render(undefined), "");
  assert.equal(ui.render(null), "");
});

test("all source-owned matrix messages have every supported translation", () => {
  const sourceLiterals = [...source.matchAll(/"([^"\n]*[А-Яа-яЁё][^"\n]*)"/gu)].map(match => match[1]);
  assert.ok(sourceLiterals.length > 20);
  for (const literal of sourceLiterals) {
    assert.ok(i18n.messages[literal], "Missing message: " + literal);
    for (const language of i18n.languages.filter(item => item.code !== "ru"))
      assert.ok(i18n.messages[literal][language.code]?.trim(), language.code + ": " + literal);
  }
  for (const language of ["en", "de", "ar"]) {
    const ui = harness(language), html = ui.render(fixture()) + ui.render(fixture(true));
    assert.doesNotMatch(html, /[А-Яа-яЁё]/u);
    assert.match(html, /21\.1\.267/);
    assert.match(html, /UDP/);
  }
  i18n.setLanguage("ru");
});
