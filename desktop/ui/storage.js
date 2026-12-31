"use strict";

// The UI can request a read or one of three bounded cleanups. Paths and
// eligibility are checked in Rust. A successful cleanup includes a fresh scan.
function bindStorage(desktop) {
  // Static nodes survive tab switches. Avoid resolving the same ids again
  // on both edges of every foreground refresh.
  const nodes=Object.create(null);
  const ui=key=>nodes[key] ??= document.getElementById("storage"+key);
  const categories = Object.entries({cache:"Cache", runtimes:"Runtimes", logs:"Logs"});
  const uninstall = $("#removeDev");
  let wizardOpened=false;
  const panel=ui("Panel"), meter=ui("Meter"), volume=ui("Volume");
  let visible=false, installed=false, localLock=false, pending=false, stats;
  let recheck=false, serverBusy=false, timer=0, backoff=1500;

  let locale, formatter;
  function bytes(n) {
    if (!Number.isFinite(n)) return "—";
    const lang=document.documentElement.lang;
    if (!formatter || locale!==lang) {
      formatter=new Intl.NumberFormat(lang || undefined,{maximumFractionDigits:1});
      locale=lang;
    }
    const index = n>=2**30 ? 3 : n>=2**20 ? 2 : n>=1024 ? 1 : 0;
    return formatter.format(n/1024**index)
      +" "+["Б","КиБ","МиБ","ГиБ"][index];
  }
  function label(id,value) {
    const node=ui(id);
    if (node.textContent===value) return;
    if (value && node.firstChild?.nodeType===Node.TEXT_NODE) node.firstChild.data=value;
    else node.textContent=value;
  }
  // Keep one raw value per field. The locale observer may have translated
  // the displayed units in place. Do not replace those nodes on every read.
  const figures=new Map();
  function amount(id,n) {
    if (figures.has(id) && figures.get(id)===n) return;
    figures.set(id,n);
    label(id,bytes(n));
  }
  // Keep translated captions separate from user-specific values, so that
  // switching language never requires a rescan.
  function message(id, ...parts) {
    const node=ui(id);
    if (!parts.length && node.hidden && !node.firstChild) return;
    node.hidden=!parts.length;
    node.replaceChildren(...parts.flatMap((part,index)=>{
      const span=document.createElement("span");
      span.textContent=String(part);
      return index ? [" ",span] : [span];
    }));
  }
  let skipped=0, drawnLocale;
  function display() {
    const lang=document.documentElement.lang;
    if (drawnLocale!==lang) {
      figures.clear();
      drawnLocale=lang;
    }
    for (const [key, name] of categories)
      amount(name+"Size",stats?.[key]);
    for (const name of ["Total","Free","Capacity","Instances"])
      amount(name,stats?.[name.toLowerCase()]);
    if (!figures.has("Count") || figures.get("Count")!==stats?.count) {
      figures.set("Count",stats?.count);
      label("Count",stats ? String(stats.count) : "");
    }
    amount("Reclaim",stats && (stats.cache+(stats.runtimes??0)+stats.logs));
    const free=stats?.free, size=stats?.capacity;
    const hidden=!(Number.isFinite(free) && size>0);
    if (meter.hidden!==hidden) volume.hidden=meter.hidden=hidden;
    if (!hidden) {
      const used=Math.max(0,size-free);
      if (meter.max!==size) meter.max=size;
      if (meter.value!==used || !meter.hasAttribute("value")) meter.value=used;
    }
    if (skipped!==(stats?.skipped || 0)) {
      skipped=stats?.skipped || 0;
      if (skipped) message("Skipped","Пропущено объектов",skipped);
      else message("Skipped");
    }
  }
  function running() {
    return !!job || Coop.selectionLocked() || !!model?.profiles.some(p=>Coop.owns(p.id));
  }
  function controls() {
    const locked=localLock || serverBusy || !!stats?.locked;
    const blocked=locked || pending || !stats;
    if (ui("Locked").hidden===locked) ui("Locked").hidden=!locked;
    if (panel.getAttribute("aria-busy")!==String(pending)) panel.setAttribute("aria-busy",String(pending));
    for (const [key, name] of categories) {
      const button=ui(name), disabled=blocked || !(stats[key]>0);
      if (button.disabled!==disabled) button.disabled=disabled;
    }
    const disabled=locked || pending || !installed || wizardOpened;
    if (uninstall.disabled!==disabled) uninstall.disabled=disabled;
  }
  function error() {
    ui("Status").setAttribute("data-error","");
    message("Status");
    DownloadDock.warn("Операция не завершена. Открой хранилище ещё раз.","storage");
  }
  // A Rust-only busy state (e.g. a previously running JVM) does not always
  // generate a UI event. Retry reads only while the panel is in view. Never
  // replay a cleanup, and coalesce repeated tab/focus changes during a read.
  function schedule(delay) {
    clearTimeout(timer);
    if (visible && !document.hidden) timer=setTimeout(scan,delay);
  }
  function finish(refresh=false) {
    pending=false;
    // A queued scan supersedes this result. Do not transiently unlock
    // cleanup or paint obsolete totals while the read is being repeated.
    const again=recheck && visible && !document.hidden;
    recheck=false;
    if (again) return scan();
    if (refresh) display();
    controls();
    if ((serverBusy || stats?.locked) && !localLock) {
      schedule(backoff);
      backoff=Math.min(backoff*2,12000);
    } else backoff=1500;
  }
  async function request(op) {
    if (pending || !visible || (op.action!=="stats" && running())) return;
    clearTimeout(timer);
    const reading=op.action==="stats";
    pending=true;
    controls();
    if (ui("Status").hasAttribute("data-error")) ui("Status").removeAttribute("data-error");
    let notice;
    if (!reading) message("Status","Очищаем…");
    else {
      message("Status");
      // Busy semantics and control locks are immediate. Avoid shifting
      // the other two panels down and back up on a quick initial scan.
      if (!stats) notice=setTimeout(()=>message("Status","Считаем объём данных…"),100);
    }
    try {
      const result=await invoke("storage",{op});
      if (!Number.isFinite(result?.total)) throw Error("STORAGE_FAILED");
      serverBusy=false;
      stats=result;
      if (reading) message("Status");
      else message("Status","Освобождено",bytes(stats.removed));
    } catch (e) {
      serverBusy=String(e?.message || e)==="STORAGE_BUSY";
      if (serverBusy) {
        // A refused read is not a current measurement. Do not expose
        // earlier totals after a failed refresh while waiting for a retry.
        if (reading) stats=null;
        message("Status");
      }
      else {
        stats=null;
        error();
      }
    } finally {
      clearTimeout(notice);
      finish(true);
    }
  }
  function scan() {
    if (!visible || document.hidden) return;
    if (pending) recheck=true;
    else request({action:"stats"});
  }
  for (const [category,name] of categories)
    ui(name).onclick=()=>request({action:"clean",category});

  // The native wizard owns the removal choices. Dispatch once, even when
  // a double click lands before the native close event reaches this WebView.
  uninstall.onclick=async()=>{
    if (!visible || pending || uninstall.disabled || running()) return;
    clearTimeout(timer);
    pending=true;
    controls();
    DownloadDock.clearAlert("uninstall");
    try {
      await desktop("uninstall");
      wizardOpened=true;
    } catch (e) {
      const closing=String(e?.message || e)==="Закрой лаунчер перед удалением.";
      wizardOpened=closing;
      DownloadDock.warn(closing ? "Закрой лаунчер, чтобы продолжить удаление."
        : "Не удалось открыть деинсталлятор. Повтори попытку.","uninstall");
    } finally { finish(); }
  };
  function sync(active) {
    const entered=active && !visible;
    visible=active;
    if (!active) {
      blur();
      clearTimeout(timer);
      recheck=false;
      return;
    }
    const next=running();
    if (!entered && next===localLock) return;
    const finished=localLock && !next;
    localLock=next;
    if ((entered || finished) && !document.hidden) {
      backoff=1500;
      if (!pending) return scan();
      recheck=true;
    }
    controls();
  }
  // A WebView restore can post visibilitychange and focus together.
  // Start on the leading edge. Only suppress its complementary event;
  // independent focus changes during a scan still get a fresh reading.
  // A busy compositor can deliver the two events more than 32 ms apart
  // without ever painting a frame. Expire only the matching event after
  // the first restored paint. A real blur always starts a new cycle.
  let firstEvent="", pairFrame=0;
  function blur() {
    firstEvent="";
    if (pairFrame) cancelAnimationFrame(pairFrame);
    pairFrame=0;
  }
  function refocus(event) {
    if (!visible || document.hidden) {
      clearTimeout(timer);
      blur();
      return;
    }
    const paired=firstEvent && firstEvent!==event.type;
    blur();
    if (paired) return;
    firstEvent=event.type;
    pairFrame=requestAnimationFrame(()=>{ pairFrame=requestAnimationFrame(blur); });
    scan();
  }
  window.addEventListener("blur",blur);
  window.addEventListener("focus",refocus);
  document.addEventListener("visibilitychange",refocus);
  return {
    sync,
    installed(ok) {
      installed=!!ok;
      if (ok) ui("Installer").textContent="Деинсталлятор";
      controls();
    }
  };
}
