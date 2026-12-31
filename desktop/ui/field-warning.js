"use strict";

// A field can be rebuilt while the timer is running (e.g. Steam status).
// Keep the clock and the live region independent of the current input.
function createFieldWarning(id, message) {
  const status = document.getElementById(id + "Warning");
  let timer, invalid = false;
  function paint(input = document.getElementById(id), baseInvalid = invalid) {
    invalid = baseInvalid;
    if (!input) return;
    const active = timer !== undefined;
    input.toggleAttribute("data-field-warning", active);
    input.setAttribute("aria-invalid", String(active || invalid));
  }
  function clear() {
    if (timer === undefined) return;
    clearTimeout(timer);
    timer = undefined;
    status.textContent = "";
    paint();
  }
  function show() {
    clearTimeout(timer);
    timer = setTimeout(clear, 3000);
    status.textContent = window.BlockHarborLanguage?.text(message) || message;
    paint();
  }
  return {show, clear, paint};
}
