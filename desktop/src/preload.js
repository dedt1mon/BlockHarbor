// Start decoding the selected local panorama during HTML parsing. No HTTP
// request is needed outside the launcher's own virtual origin.
(() => {
  const name = ["winter","spring","summer","autumn"][window.__BH_ART];
  if (!name || window.top !== window || location.protocol === "about:") return;
  const image = new Image();
  image.decoding = "async";
  image.fetchPriority = "high";
  image.src = "opening-harbor-" + name + ".png";
  window.__BH_SHEET = { name, image, ready:image.decode().catch(() => {}) };
})();

// Start independent reads as soon as the bridge is ready. Tauri can return
// them while the UI bundle is still arriving or compiling. Only the first
// idle status may be reused. Never request data from another origin or frame.
(() => {
  if (!window.__BH_DESK || window.top !== window ||
      location.origin !== "http://tauri.localhost") return;
  function begin() {
    const api=window.__TAURI_INTERNALS__;
    if (!api?.invoke && document.readyState==="loading") return;
    document.removeEventListener("readystatechange", begin);
    if (!api?.invoke || window.__BH_OPENING) return;
    const read=(command,args)=>Promise.resolve().then(()=>api.invoke(command,args)).then(value=>({value}),()=>null);
    window.__BH_OPENING={
      state:read("state"),
      preferences:read("hub",{op:{kind:"preferences"}}),
      progress:read("progress"),
      requestedAt:performance.now(),
    };
  }
  if (document.readyState==="loading") document.addEventListener("readystatechange",begin);
  begin();
})();
