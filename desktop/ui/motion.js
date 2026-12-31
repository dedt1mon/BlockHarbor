"use strict";

// A dialog can return focus programmatically after a pointer click. Keep
// button focus visible for keyboard users without showing a ring on return.
(() => {
  const root=document.documentElement;
  document.addEventListener("pointerdown",()=>root.toggleAttribute("data-pointing",true),true);
  document.addEventListener("keydown",event=>{
    if (!event.isComposing && !["Shift","Control","Alt","Meta"].includes(event.key))
      root.removeAttribute("data-pointing");
  },true);
})();

// A single line already hugs its content in CSS. A wrapped flex item can
// have spare space on either side. Measure the entire label (including
// any addon count) only on changes to its content or layout.
(() => {
  const range = document.createRange();
  function fit(label) {
    if (!label.isConnected || !label.getClientRects().length) return;
    range.selectNodeContents(label);
    // A nested count creates another client rect on the same line.
    // Keep the CSS width for that common case.
    const lines = range.getClientRects();
    if (lines.length > 1 && lines[lines.length-1].top > lines[0].top) {
      const ink = range.getBoundingClientRect(), frame = label.getBoundingClientRect();
      label.style.setProperty("--label-left", (ink.left-frame.left)+"px");
      label.style.setProperty("--label-width", ink.width+"px");
    } else if (label.style.getPropertyValue("--label-width")) {
      label.style.removeProperty("--label-left");
      label.style.removeProperty("--label-width");
    }
  }
  const resized = new ResizeObserver(entries=>{
    for (const {target,contentRect} of entries) if (contentRect.width) fit(target);
  });
  const translated = new MutationObserver(records=>{
    const changed = new Set();
    for (const {target} of records) {
      const element = target.nodeType===Node.TEXT_NODE ? target.parentElement : target;
      const label = element?.closest(".tab-label");
      if (label) changed.add(label);
    }
    for (const label of changed) fit(label);
  });
  function track(panel) {
    for (const label of panel.querySelectorAll(".tab-label")) {
      resized.observe(label);
      translated.observe(label,{childList:true,subtree:true,characterData:true});
    }
  }
  track(document);
  // The season settings are created once, on the first settings visit.
  const themes=document.getElementById("themes");
  if (themes && !themes.childElementCount) {
    const opened=new MutationObserver(()=>{
      track(themes);
      opened.disconnect();
    });
    opened.observe(themes,{childList:true});
  }
})();
