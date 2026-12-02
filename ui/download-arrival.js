/* A local save receipt: decorative movement to Downloads, never a notification. */
(() => {
  "use strict";
  const flights = new Set(), receipts = new Map();
  const DURATION = 760, MAX_FLIGHTS = 6;
  const envelope = '<svg viewBox="0 0 28 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="2" width="24" height="16" rx="3"/><path d="m3 4 11 8L25 4M3 16l7-6m15 6-7-6"/></svg>';

  function reducedMotion() {
    return document.body.classList.contains("reduced-motion") ||
      Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  }
  function center(element) {
    if (!element?.isConnected) return null;
    const rect = element.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) return null;
    const point = {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
    return Number.isFinite(point.x) && Number.isFinite(point.y) ? point : null;
  }
  function inViewport(point) {
    return {x: Math.max(18, Math.min(window.innerWidth - 18, point.x)),
            y: Math.max(18, Math.min(window.innerHeight - 18, point.y))};
  }
  function capture(button) {
    // Keep a point in case a refresh replaces the initiating button while the
    // native writer is preparing its file. Prefer its live bounds on success.
    return {button, point: center(button)};
  }
  function receive(folder) {
    clearTimeout(receipts.get(folder));
    folder.classList.add("download-arrival-received");
    receipts.set(folder, setTimeout(() => {
      folder.classList.remove("download-arrival-received");
      receipts.delete(folder);
    }, 600));
  }
  function stop(flight, received = false) {
    cancelAnimationFrame(flight.frame);
    flight.node.remove();
    flights.delete(flight);
    if (received && flight.folder.isConnected) receive(flight.folder);
  }
  function cancelAll() {
    for (const flight of [...flights]) stop(flight);
    for (const [folder, timer] of receipts) {
      clearTimeout(timer);
      folder.classList.remove("download-arrival-received");
    }
    receipts.clear();
  }
  function complete(origin) {
    const folder = [document.querySelector(".header-downloads"),
      document.querySelector('[data-native-window="downloads"]')].find(button => center(button));
    if (document.hidden || !folder) return false;
    let start = center(origin?.button) || origin?.point;
    if (!start || reducedMotion() || typeof requestAnimationFrame !== "function") {
      receive(folder);
      return false;
    }
    // A long export can finish after scrolling or navigation. Start inside the
    // current viewport instead of sending a file across an obsolete page.
    start = inViewport(start);
    while (flights.size >= MAX_FLIGHTS) stop(flights.values().next().value);
    const node = document.createElement("span");
    node.className = "download-arrival";
    node.setAttribute("aria-hidden", "true");
    node.innerHTML = envelope;
    node.style.transform = `translate3d(${start.x}px, ${start.y}px, 0) translate(-50%, -50%)`;
    document.body.append(node);
    const flight = {node, folder, frame: 0, started: null};
    flights.add(flight);
    function frame(now) {
      if (document.hidden) return stop(flight);
      const currentTarget = center(folder);
      if (!currentTarget) return stop(flight);
      // The classic header scrolls with main. A folder beyond the viewport
      // receives the flight at that edge without moving the user's page.
      const target = inViewport(currentTarget);
      if (reducedMotion()) return stop(flight, true);
      if (flight.started === null) flight.started = now;
      const progress = Math.min(1, (now - flight.started) / DURATION);
      const t = 1 - (1 - progress) ** 2;
      const control = {x: (start.x + target.x) / 2,
        y: Math.max(14, Math.min(start.y, target.y) - Math.min(100, Math.hypot(target.x - start.x, target.y - start.y) * 0.18))};
      const x = (1-t) ** 2 * start.x + 2 * (1-t) * t * control.x + t ** 2 * target.x;
      const y = (1-t) ** 2 * start.y + 2 * (1-t) * t * control.y + t ** 2 * target.y;
      node.style.transform = `translate3d(${x}px, ${y}px, 0) translate(-50%, -50%) rotate(${-12 * Math.sin(t * Math.PI)}deg) scale(${1 - t * 0.82})`;
      node.style.opacity = String(Math.min(1, (1 - progress) * 4));
      if (progress >= 1) return stop(flight, true);
      flight.frame = requestAnimationFrame(frame);
    }
    flight.frame = requestAnimationFrame(frame);
    return true;
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) cancelAll(); });
  window.addEventListener("pagehide", cancelAll);
  window.DownloadArrivalUI = Object.freeze({capture, complete});
})();
