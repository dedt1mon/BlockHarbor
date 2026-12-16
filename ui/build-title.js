"use strict";
(() => {
  const titleSelector = "[data-rename-title], .build-row[data-profile] .build-pick .build-name strong";
  let editing = null, single = null;
  function target(node) {
    return node?.closest?.(titleSelector);
  }
  function owner(el) {
    return el.dataset.renameTitle || el.closest("[data-profile]")?.dataset.profile;
  }
  function begin(node, resume = null) {
    if (!node?.isConnected || node.closest("button:disabled") || editing?.node === node) return;
    const id = owner(node);
    const profile = state.profiles.find(row => row.id === id);
    if (!profile || resume && resume.id !== id) return;
    const expected = resume?.expected ?? profile.name;
    const input = document.createElement("input");
    input.className = "build-title-input";
    input.maxLength = 48;
    input.autocomplete = "off";
    input.spellcheck = false;
    input.value = resume?.value ?? expected;
    input.setAttribute("aria-label", bhAppText("Название сборки"));
    const session = {node, id, expected, input};
    editing = session;
    // Keep an input outside the pick button. An edited title should never
    // cause a library selection, including when Enter submits the change.
    const host = node.closest("button[data-pick]") || node;
    const row = host !== node;
    if (row) {
      host.hidden = true;
      host.after(input);
    } else {
      node.replaceChildren(input);
      node.tabIndex = -1;
    }
    const finish = async save => {
      if (editing !== session) return;
      editing = null;
      const name = input.value.trim();
      const restore = () => {
        if (row) {input.remove(); host.hidden = false;}
        else {node.textContent = profile.name; node.tabIndex = 0;}
      };
      if (!save || !name || name === expected) return restore();
      input.readOnly = true;
      try {
        const updated = await act("renameBuild", {id, name, expected});
        profile.name = updated.name;
        const latest = state.profiles.find(p => p.id === id);
        if (latest) latest.name = updated.name;
        restore();
        if (node.isConnected) node.textContent = updated.name;
        if (view === "builds" || view === "addons") await refresh();
      } catch (e) {
        restore();
        notice(e.message, true);
        if (node.isConnected && !editing) await refresh().catch(() => {});
      }
    };
    input.addEventListener("keydown", event => {
      event.stopPropagation();
      if (event.isComposing || !["Enter", "Escape"].includes(event.key)) return;
      event.preventDefault();
      finish(event.key === "Enter");
    });
    input.addEventListener("blur", () => finish(true), {once:true});
    input.focus({preventScroll:true});
    if (resume) input.setSelectionRange(resume.start, resume.end);
    else input.select();
  }
  // Defer only clicks directly on a row's text. The rest of the pick
  // button still selects immediately and retains normal keyboard behavior.
  document.addEventListener("click", event => {
    const title = target(event.target), pick = title?.closest("[data-pick]");
    if (single) { clearTimeout(single); single = null; }
    if (!pick || !event.detail || event.target.matches("input")) return;
    event.stopPropagation();
    if (event.detail > 1) return begin(title);
    single = setTimeout(() => {
      single = null;
      if (pick.isConnected && !editing) pick.click();
    }, 420);
  }, true);
  document.addEventListener("dblclick", event => {
    const title = target(event.target);
    if (!title || event.target.matches("input")) return;
    clearTimeout(single);
    event.preventDefault();
    begin(title);
  });
  document.addEventListener("keydown", event => {
    // Window shortcuts can be dispatched to document, which has no element selectors.
    if (event.isComposing || !event.target?.matches || event.target.matches("input,textarea")) return;
    const title = target(event.target) || event.target.closest("[data-pick]")?.querySelector(".build-name strong");
    if (title && (event.key === "F2" || event.key === "Enter" && title.dataset.renameTitle)) {
      event.preventDefault();
      begin(title);
    }
  });
  window.BuildTitle = {
    capture() {
      if (!editing) return null;
      const {id, expected, input} = editing;
      editing = null;
      return {id, expected, value:input.value, start:input.selectionStart, end:input.selectionEnd, view};
    },
    restore(draft) {
      if (!draft || draft.view !== view) return;
      const node = Array.from(document.querySelectorAll(titleSelector)).find(x => owner(x) === draft.id);
      if (node) begin(node, draft);
    },
  };
})();
