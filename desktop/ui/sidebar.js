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

  // Native title popups are disabled in the shell. Reuse its localized
  // accessibility names when the text is hidden or clipped.
  const hint = document.getElementById("sidebarHint");
  function hideHint() { hint.hidden = true; }
  function showHint(node) {
    const label = node.querySelector(".tab-label");
    if (drag || (label && label.offsetWidth && label.scrollWidth <= label.offsetWidth)) return;
    const text = node.getAttribute("aria-label");
    const box = node.getBoundingClientRect();
    hint.textContent = node === split
      ? text + " · " + BlockHarborLanguage.text(icons ? "Развернуть" : "Свернуть")
      : text;
    hint.style.top = Math.min(innerHeight - 28, Math.max(64, box.y + box.height/2)) + "px";
    hint.hidden = false;
  }
  for (const node of [split, ...side.querySelectorAll(".nav")]) {
    node.addEventListener("pointerenter", e => { if (e.pointerType !== "touch") showHint(node); });
    node.addEventListener("focus", () => { if (node.matches(":focus-visible")) showHint(node); });
    for (const event of ["blur","pointerleave","pointerdown"])
      node.addEventListener(event,hideHint);
  }
  window.addEventListener("resize", hideHint);
  side.addEventListener("scroll",hideHint);
  new MutationObserver(hideHint).observe(document.documentElement, {attributeFilter:["lang"]});

  function paint(size) {
    hideHint();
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
  new ResizeObserver(() => split.setAttribute("aria-valuenow", side.offsetWidth)).observe(side);
  const direction = () => document.documentElement.dir === "rtl" ? -1 : 1;
  const clamp = n => Math.max(compact, Math.min(full, Math.round(n)));
  split.onpointerdown = e => {
    if (!e.isPrimary || e.button || drag) return;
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
    commit(size ?? (icons ? width : compact));
  };
  split.onlostpointercapture = split.onpointercancel = cancel;
  window.addEventListener("blur", cancel);
  window.addEventListener("resize", cancel);
  split.onkeydown = e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Escape") { hideHint(); return cancel(); }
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
