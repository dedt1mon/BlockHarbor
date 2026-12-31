"use strict";

(() => {
  const side = document.getElementById("sidebar");
  const split = document.getElementById("sidebarResize");
  const body = document.body;
  const key = "bh4:ui:sidebar";
  const compact = Number(split.getAttribute("aria-valuemin"));
  const full = Number(split.getAttribute("aria-valuemax"));
  const minimum = 156;
  let icons = false, width = null, drag = null;
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    icons = saved?.icons === true;
    if (Number.isInteger(saved?.width) && saved.width >= minimum && saved.width <= full)
      width = saved.width;
  } catch { /* The default layout also works in a storage-disabled WebView. */ }

  function paint(size) {
    const narrow = size !== null && size < minimum;
    body.toggleAttribute("data-sidebar-icons", narrow);
    body.toggleAttribute("data-sidebar-size", size !== null);
    if (size === null) body.style.removeProperty("--sidebar-size");
    else body.style.setProperty("--sidebar-size", size+"px");
  }
  function restore() { paint(icons ? compact : width); }
  function commit(size) {
    icons = size !== null && size < minimum;
    if (!icons) width = size;
    restore();
    try { localStorage.setItem(key, JSON.stringify({icons,width})); } catch { /* Session only. */ }
  }
  restore();
  new ResizeObserver(() => {
    // At fractional Windows scales a 1px border can be narrower in CSS pixels.
    const border = getComputedStyle(side).borderInlineEndWidth;
    split.setAttribute("aria-valuenow", side.offsetWidth);
    split.style.setProperty("--rail-border", border);
  }).observe(side);
  const direction = () => document.documentElement.dir === "rtl" ? -1 : 1;
  const clamp = n => Math.max(compact, Math.min(full, Math.round(n)));
  // Touch hit testing can choose a nearby control. Only the painted grip
  // can begin a drag, and a click must also finish on it.
  const onGrip = e => document.elementFromPoint(e.clientX, e.clientY) === split;
  split.onpointerdown = e => {
    if (!e.isPrimary || e.button || drag || !onGrip(e)) return;
    split.setPointerCapture(e.pointerId);
    drag = {id:e.pointerId, x:e.clientX, y:e.clientY, start:side.offsetWidth, sign:direction(), moved:false};
    split.toggleAttribute("data-dragging", true);
  };
  function move(e) {
    if (drag?.id !== e.pointerId) return;
    const dx = e.clientX - drag.x;
    if (!drag.moved && Math.abs(dx) < 4 && Math.abs(e.clientY - drag.y) < 4) return;
    drag.moved = true;
    const size = clamp(drag.start + drag.sign * dx);
    paint(size);
    return size;
  }
  split.onpointermove = move;
  function stop() {
    const id = drag.id;
    drag = null;
    split.removeAttribute("data-dragging");
    if (split.hasPointerCapture(id)) split.releasePointerCapture(id);
  }
  function cancel() {
    if (!drag) return;
    stop();
    restore();
  }
  split.onpointerup = e => {
    if (drag?.id !== e.pointerId) return;
    const size = move(e);
    stop();
    if (size != null) commit(size);
    else if (onGrip(e)) commit(icons ? width : compact);
  };
  split.onlostpointercapture = split.onpointercancel = cancel;
  window.addEventListener("blur", cancel);
  window.addEventListener("resize", cancel);
  split.onkeydown = e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape") return cancel();
    if (drag) return;
    let size;
    switch (e.key) {
      case "Enter": case " ": size = icons ? width : compact; break;
      case "Home": size = compact; break;
      case "End": size = null; break;
      case "ArrowLeft": case "ArrowRight": {
        const step = (e.key === "ArrowRight" ? 1 : -1) * direction();
        size = icons && step > 0 ? minimum : clamp(side.offsetWidth + step*12);
        break;
      }
      default: return;
    }
    e.preventDefault();
    commit(size);
  };
})();
