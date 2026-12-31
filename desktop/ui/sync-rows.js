"use strict";

// The file workflow and live Steam sessions show the same Rust plan and proof.
// Keep their plan tokens and edit state isolated, sharing only row rendering.
function createSyncRows({el, t, size, getView}) {
  function sourceLabel(file) {
    return file.sources.map(s => s.type === "github" ? "GitHub" : "Modrinth").join(", ") || t("noSource");
  }
  function proof(file) {
    const meta = el("div", "", "sync-proof");
    const sha = file.hashes?.sha512 || file.sha512;
    if (sha) meta.append(el("small", "SHA-512 · " + sha));
    for (const source of file.sources || []) {
      meta.append(el("small", source.url));
    }
    meta.dir = "ltr";
    return meta;
  }
  // The host and the local side can share an ID but have different hashes.
  // Show the exact file each action affects. In particular a replacement
  // consists of quarantining the old file and providing its replacement.
  function actionRow(item, compact = false) {
    const reportView = getView();
    const {manifest, locals} = reportView;
    const local = locals[item.local], target = manifest.files[item.target];
    const remove = item.action === "quarantine";
    const file = remove || !target || (local && item.status === "optional") ? local : target;
    const name = file.modId || file.ids?.[0] || file.path;
    const source = item.action === "download" || item.action === "manual"
      ? sourceLabel(file) : local ? t("local") : sourceLabel(file);
    const original = local?.path || file.path;
    const dest = !remove && target && reportView.destinations?.[target.path];
    const path = dest && dest !== original ? original + " → " + dest : original;
    const row = el("div", "", "sync-row");
    const text = el("div", "", "sync-file-info");
    const head = el("div", "", "sync-inline");
    const id = el("strong", [name, file.version].filter(Boolean).join(" · "));
    id.dir = "auto";
    const pathLine = el("small", [path, size(file.size), source].join(" · "));
    pathLine.dir = "auto";
    head.append(id);
    if (item.action !== "none") {
      const key = item.action === "enable" ? "actEnable" : item.action;
      const tag = el("b", t(key), "sync-action");
      if (remove || key === "manual") tag.classList.add("sync-attention");
      head.append(tag);
    }
    text.append(head, pathLine);
    row.append(text);
    if (!compact || item.action === "download") {
      const details = el("details", "", "sync-detail");
      details.append(el("summary", t("more")), proof(file));
      row.append(details);
    }
    return row;
  }
  function groupRows(items, section) {
    const reportView = getView();
    const groups = new Map();
    for (const item of items) {
      const key = item.action === "manual" ? "manual"
        : item.status === "client-only" ? "clientOnly"
        : item.status === "server" ? "skipped" : item.status;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    for (const key of ["manual", "missing", "mismatch", "enable", "forbidden", "duplicate",
      "extra", "unknown", "clientOnly", "optional", "skipped", "ok"]) {
      const rows = groups.get(key);
      if (!rows) continue;
      const group = el("details", "", "panel sync-group");
      group.dataset.group = key;
      const count = key === "mismatch" ? new Set(rows.map(item => item.target)).size : rows.length;
      const title = el("summary", t(key) + " · " + count);
      const n = rows.reduce((total, item) =>
        total + (item.action === "download" ? reportView.manifest.files[item.target].size : 0), 0);
      if (n) title.append(el("small", size(n)));
      group.append(title);
      if (key === "manual") group.append(el("p", t("manualHelp"), "sync-attention"));
      if (key === "unknown") group.append(el("p", t("warn")));
      group.open = !["ok", "clientOnly", "optional", "skipped"].includes(key);
      const display = () => {
        if (!group.open || getView() !== reportView || group.dataset.loaded) return;
        group.dataset.loaded = "1";
        group.append(...rows.map(item => actionRow(item)));
      };
      if (group.open) display();
      else group.ontoggle = () => { if (group.isConnected) display(); };
      section.append(group);
    }
  }
  return {sourceLabel, proof, actionRow, groupRows};
}
