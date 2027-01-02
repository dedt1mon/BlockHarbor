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
    // The launcher has its own WebView data directory and size preference.
    // Send no profile or game settings. Native code clamps on the current monitor.
    try {
      const size=JSON.parse(localStorage.getItem("bh.launcherSize.420"));
      if (size?.width && size.height) read("desk",{op:{kind:"launcherSize",width:size.width,height:size.height}});
    } catch {}
    window.__BH_OPENING={
      state:read("state"),
      preferences:read("hub",{op:{kind:"preferences"}}),
      progress:read("progress"),
      requestedAt:performance.now(),
    };
    // Preload, never execute or activate, the saved first-party language.
    // Use the native preference, not a possibly stale localStorage value.
    window.__BH_OPENING.preferences.then(result=>{
      const lang=result?.value?.language;
      if (!["en","de","es","fr","pt-BR","pl","zh-Hans","ja","ar"].includes(lang)) return;
      const preload=()=>{
        for (const name of ["translation-base.js","locale-"+lang+".js"]) {
          const link=document.createElement("link");
          link.rel="preload"; link.as="script"; link.href=name;
          document.head.append(link);
        }
      };
      if (document.head) preload();
      else document.addEventListener("DOMContentLoaded",preload,{once:true});
    });
  }
  if (document.readyState==="loading") document.addEventListener("readystatechange",begin);
  begin();
})();
