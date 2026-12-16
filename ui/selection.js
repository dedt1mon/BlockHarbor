// Paint rounded highlights without touching the actual selection or its text.
(() => {
  "use strict";
  if (!document.createRange || !window.getSelection || !window.matchMedia ||
      !window.ResizeObserver || !window.MutationObserver) return;

  const forced = matchMedia("(forced-colors: active)");
  const layer = document.createElement("div");
  layer.className = "bh-highlight";
  layer.setAttribute("aria-hidden", "true");
  let frame = 0, watched = null;
  const size = new ResizeObserver(() => { if (watched) paint(); });
  // A foldout opening or a row changing height can move selected text
  // without a scroll event or a change to the selection itself.
  const layout = new MutationObserver(changes => {
    if (changes.some(change => !layer.contains(change.target))) schedule();
  });

  function watch(host) {
    if (watched === host) return;
    size.disconnect();
    layout.disconnect();
    watched = host;
    if (!host) return;
    size.observe(host);
    const area = host.closest("dialog[open], main, aside") || host;
    if (area !== host) size.observe(area);
    layout.observe(area, {childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ["open", "hidden", "style", "class"]});
  }

  // A fixed highlight and DOM ranges do not necessarily use the same units.
  // Blink returns viewport pixels for ranges, but client sizes and scrolling
  // are in the element's local CSS pixels.
  const zoom = node => node.currentCSSZoom || 1;

  function clear() {
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    watch(null);
    if (layer.parentNode) layer.remove();
    document.documentElement.classList.remove("bh-selecting");
  }

  // Account for scrolled lists, dialogs and overflow-clipped titles.
  function bounds(element) {
    const box = {left: 0, top: 0, right: innerWidth, bottom: innerHeight};
    for (let node = element; node; node = node.parentElement) {
      const css = getComputedStyle(node);
      if (css.display === "inline" || css.display === "contents") continue;
      if (css.overflowX === "visible" && css.overflowY === "visible") continue;
      const rect = node.getBoundingClientRect(), scale = zoom(node);
      if (css.overflowX !== "visible") {
        box.left = Math.max(box.left, rect.left + node.clientLeft * scale);
        box.right = Math.min(box.right, rect.left + (node.clientLeft + node.clientWidth) * scale);
      }
      if (css.overflowY !== "visible") {
        box.top = Math.max(box.top, rect.top + node.clientTop * scale);
        box.bottom = Math.min(box.bottom, rect.top + (node.clientTop + node.clientHeight) * scale);
      }
    }
    return box;
  }

  // Input offsets are logical indices, while the actual caret is rendered by
  // Blink's internal text editor. Use the measured positions to hit-test the
  // editor. Accept only matching indices from this control, so horizontal
  // scrolling, bidirectional runs and older WebViews can fall back safely.
  function alignToCarets(field, line, start, end) {
    if (!document.caretPositionFromPoint) return;
    const middle = (line.top + line.bottom) / 2;
    function caretAt(x, offset) {
      if (x < line.box.left || x > line.box.right) return null;
      const caret = document.caretPositionFromPoint(x, middle);
      if (caret?.offsetNode !== field || caret.offset !== offset) return null;
      const rect = caret.getClientRect?.();
      return rect?.height > 0 ? rect : null;
    }
    const from = caretAt(line.left, start), to = caretAt(line.right, end);
    const caret = from || to;
    if (!caret) return;
    if (from) line.left = from.left;
    if (to) line.right = to.right;
    line.top = caret.top;
    line.bottom = caret.bottom;
  }

  // Text controls expose offsets rather than a DOM range. Measure the text
  // with the same wrapping and typography. Never mirror a password field.
  function fieldRects(field) {
    const start = field.selectionStart, end = field.selectionEnd;
    if (start == null || start === end || field.type === "password" || field.value.length > 16384) return [];
    const css = getComputedStyle(field);
    if (css.webkitTextSecurity && css.webkitTextSecurity !== "none") return [];
    const multiline = field.tagName === "TEXTAREA";
    const rect = field.getBoundingClientRect();
    const mirror = document.createElement("div");
    mirror.className = "bh-text-mirror";
    mirror.setAttribute("aria-hidden", "true");
    // The font shorthand can be empty, e.g. with tabular figures. Copy
    // longhands individually to preserve the actual advances and wrapping.
    for (const key of ["fontFamily", "fontSize", "fontStyle", "fontWeight", "fontStretch",
                       "fontVariant", "fontKerning", "fontFeatureSettings", "fontVariationSettings",
                       "textRendering", "letterSpacing", "wordSpacing", "lineHeight", "textAlign",
                       "textIndent", "textTransform", "direction", "tabSize", "wordBreak"]) {
      mirror.style[key] = css[key];
    }
    if (multiline) {
      mirror.style.whiteSpace = css.whiteSpace;
      mirror.style.overflowWrap = css.overflowWrap;
    }
    const scale = zoom(field);
    mirror.style.zoom = scale / zoom(document.body);
    const width = field.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
    // clientLeft/Top round to CSS pixels even with fractional display zoom.
    const border = multiline ? field.clientLeft : parseFloat(css.borderLeftWidth);
    const left = rect.left + (border + parseFloat(css.paddingLeft)) * scale;
    const top = rect.top + (parseFloat(css.borderTopWidth) + parseFloat(css.paddingTop)) * scale;
    const box = bounds(field);
    box.left = Math.max(box.left, left);
    box.right = Math.min(box.right, left + width * scale);
    box.top = Math.max(box.top, top);
    box.bottom = Math.min(box.bottom, rect.bottom - (parseFloat(css.borderBottomWidth) + parseFloat(css.paddingBottom)) * scale);
    mirror.style.width = width + "px";
    mirror.textContent = field.value;
    document.body.append(mirror);
    try {
      const range = document.createRange();
      range.setStart(mirror.firstChild, start);
      range.setEnd(mirror.firstChild, end);
      const origin = mirror.getBoundingClientRect();
      const dx = left - origin.left - field.scrollLeft * scale;
      const dy = (multiline ? top - field.scrollTop * scale : rect.top + (rect.height - origin.height) / 2) - origin.top;
      const lines = Array.from(range.getClientRects(), line => ({
        left: line.left + dx, right: line.right + dx, top: line.top + dy, bottom: line.bottom + dy,
        box,
      }));
      if (!multiline && lines.length === 1) alignToCarets(field, lines[0], start, end);
      return lines;
    } finally {
      mirror.remove();
    }
  }

  function textRects(range, host) {
    // A cross-paragraph range also returns the boxes of entire containers.
    // Highlight individual text runs instead of covering icons or empty space.
    const fragments = [];
    function collect(part, element) {
      const box = bounds(element);
      for (const rect of part.getClientRects()) {
        if (fragments.length >= 256) return false;
        fragments.push({left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, box});
      }
      return true;
    }
    if (range.startContainer === range.endContainer && range.startContainer.nodeType === Node.TEXT_NODE) {
      return collect(range, host) ? fragments : [];
    }
    const walker = document.createTreeWalker(host, NodeFilter.SHOW_TEXT, {
      acceptNode: node => range.intersectsNode(node) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT,
    });
    let count = 0;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (++count > 256) return [];
      if (getComputedStyle(node.parentElement).userSelect === "none") continue;
      const part = document.createRange();
      part.selectNodeContents(node);
      if (node === range.startContainer) part.setStart(node, range.startOffset);
      if (node === range.endContainer) part.setEnd(node, range.endOffset);
      if (!part.collapsed && !collect(part, node.parentElement)) return [];
    }
    return fragments;
  }

  function paint() {
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    if (forced.matches || !document.hasFocus()) return clear();
    const active = document.activeElement;
    let host, lines;
    if (active?.matches("textarea, input") && active.selectionStart !== active.selectionEnd) {
      host = active;
      lines = fieldRects(active);
    } else {
      const selection = getSelection();
      if (!selection || selection.isCollapsed || !selection.rangeCount) return clear();
      const range = selection.getRangeAt(0);
      const node = range.commonAncestorContainer;
      host = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
      if (!host) return clear();
      if (host === document.body || host === document.documentElement) return clear();
      lines = textRects(range, host);
    }
    if (!lines.length) return clear();
    const parent = host.closest("dialog[open]") || document.body;
    if (layer.parentNode !== parent) parent.append(layer);
    const origin = layer.getBoundingClientRect(), scale = zoom(layer);
    // Keep the same nodes while dragging. Replacing a selection must not
    // invalidate the entire layer or delay its paint by a frame.
    let count = 0;
    for (const line of lines) {
      const left = Math.max(line.left, line.box.left), right = Math.min(line.right, line.box.right);
      const top = Math.max(line.top, line.box.top), bottom = Math.min(line.bottom, line.box.bottom);
      if (right <= left || bottom <= top) continue;
      const mark = layer.children[count++] || layer.appendChild(document.createElement("span"));
      mark.style.left = (left - origin.left) / scale + "px";
      mark.style.top = (top - origin.top) / scale + "px";
      mark.style.width = (right - left) / scale + "px";
      mark.style.height = (bottom - top) / scale + "px";
    }
    if (!count) return clear();
    while (layer.childElementCount > count) layer.lastElementChild.remove();
    watch(host);
    document.documentElement.classList.add("bh-selecting");
  }

  function schedule() {
    if (!frame) frame = requestAnimationFrame(paint);
  }
  // Blink may dispatch selectionchange only after a drag frame has painted.
  // Sample the new selection in that pointer event's own rendering frame.
  document.addEventListener("pointermove", event => {
    if (event.buttons & 1) schedule();
  }, {capture: true, passive: true});
  document.addEventListener("pointerup", schedule, true);
  document.addEventListener("selectionchange", schedule);
  document.addEventListener("select", schedule, true);
  document.addEventListener("focusin", schedule);
  document.addEventListener("focusout", clear);
  document.addEventListener("close", clear, true);
  document.addEventListener("scroll", paint, true);
  document.addEventListener("animationend", () => { if (layer.isConnected) schedule(); }, true);
  window.addEventListener("resize", schedule);
  window.addEventListener("blur", clear);
  window.addEventListener("focus", schedule);
  forced.addEventListener?.("change", schedule);
})();
