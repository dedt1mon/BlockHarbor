// A font or direction change can move a field without resizing it. Observe
// only the current anchor and its layout chain, never the list of options.
function observePickerLayout(field, align) {
  let frame=0;
  const schedule=()=>{
    if (!frame) frame=requestAnimationFrame(()=>{frame=0; align();});
  };
  const sizes=new ResizeObserver(align);
  const changes=new MutationObserver(schedule);
  for (let node=field;node;node=node.parentElement) {
    sizes.observe(node,{box:"border-box"});
    changes.observe(node,{attributeFilter:["dir","lang","class","style","hidden"]});
  }
  document.fonts.addEventListener("loadingdone",schedule);
  window.addEventListener("resize",align);
  return ()=>{
    sizes.disconnect();
    changes.disconnect();
    cancelAnimationFrame(frame);
    document.fonts.removeEventListener("loadingdone",schedule);
    window.removeEventListener("resize",align);
  };
}

(() => {
  "use strict";
  if (!CSS.supports("appearance","base-select") || !CSS.supports("selector(::picker(select))")) return;

  // The native ::picker lives in a shadow tree. Its scrollbar cannot use
  // the application's scrollbar parts. Scroll a light-DOM child instead,
  // keeping the real options, option groups and native selectedcontent.
  const probe=document.createElement("select"), group=document.createElement("div");
  group.append(new Option("test","test"));
  probe.append(group);
  const canGroup=probe.options.length===1 && probe.value==="test";
  function groupOptions(field) {
    if (!canGroup || field.size>1) return;
    const items=[...field.children].filter(item=>item.localName!=="button");
    const index=items.findIndex(item=>item.classList.contains("picker-list"));
    if (!items.length || (index===0 && items.length===1)) return;
    const selected=field.selectedIndex;
    if (index<0) {
      const list=document.createElement("div");
      list.className="picker-list";
      list.append(...items);
      field.append(list);
    } else {
      // Some providers append more choices after the field has been opened.
      items[index].prepend(...items.slice(0,index));
      items[index].append(...items.slice(index+1));
    }
    if (field.selectedIndex!==selected) field.selectedIndex=selected;
  }

  // Chromium can scroll an inner container on Home/End without moving
  // option focus. Enter must commit the row at the requested end.
  document.addEventListener("keydown",event=>{
    // Let the native picker close before a surrounding catalog sees Escape.
    if (event.key==="Escape" && event.target.closest?.("select:open")) {
      event.stopPropagation();
      return;
    }
    if (event.defaultPrevented || (event.key!=="Home" && event.key!=="End")) return;
    const list=event.target.closest?.("select:open > .picker-list");
    if (!list) return;
    const options=list.parentElement.options, start=event.key==="Home";
    for (let i=start?0:options.length-1;i>=0 && i<options.length;i+=start?1:-1) {
      const item=options[i];
      if (item.matches(":disabled") || item.closest("[hidden]")) continue;
      event.preventDefault();
      item.focus();
      return;
    }
  },true);

  function size(field) {
    const step = Math.max(36,parseFloat(getComputedStyle(document.documentElement).fontSize)*2.25);
    // In a full-size window at least one side always fits. Avoid a forced
    // layout and a style invalidation across the complete version list.
    if (innerHeight >= 2*(5*step+20)+96) {
      if (field.style.getPropertyValue("--picker-rows")) field.style.removeProperty("--picker-rows");
      return;
    }
    const {top,bottom} = field.getBoundingClientRect();
    const space = Math.max(top,innerHeight-bottom);
    const rows = Math.min(5,Math.max(1,Math.floor((space-20)/step)));
    if (field.style.getPropertyValue("--picker-rows") !== String(rows))
      field.style.setProperty("--picker-rows",rows);
  }
  function prepare(e) {
    const field = e.target.closest?.("select:not([multiple])");
    if (field && !field.closest("#editor.classic-create") && !field.disabled && !field.matches(":open")) {
      groupOptions(field);
      size(field);
    }
  }
  // Use the current viewport and text scale before the native popup is laid out.
  for (const event of ["pointerdown","keydown","focusin"]) document.addEventListener(event,prepare);
  let anchor, stop;
  const choices=new MutationObserver(()=>{
    if (anchor?.matches(":open")) groupOptions(anchor);
  });
  document.addEventListener("focusin",event=>{
    const field=event.target.closest?.("select:not([multiple])");
    if (!field || field===anchor || field.closest("#editor.classic-create")) return;
    stop?.();
    choices.disconnect();
    anchor=field;
    choices.observe(field,{childList:true});
    stop=observePickerLayout(field,()=>{
      if (field.matches(":open")) size(field);
    });
  });
  document.addEventListener("focusout",event=>{
    if (!anchor || anchor.contains(event.relatedTarget)) return;
    stop();
    choices.disconnect();
    stop=anchor=null;
  });

  // Do not eagerly decorate hundreds of items on first open. Keep the
  // original text and value intact for form submission and translation.
  function label(e) {
    const item = e.target.closest?.("option");
    if (!item || item.childElementCount || !item.firstChild || !item.closest("select:open")) return;
    const clip=document.createElement("span"), text=document.createElement("span");
    clip.className="picker-clip";
    text.className="picker-label";
    // Preserve the translator's original text nodes when a translated
    // option is first hovered. Later locale changes reuse those nodes.
    text.append(...item.childNodes);
    clip.append(text);
    item.append(clip);
  }
  document.addEventListener("pointerover",label,true);
  document.addEventListener("focusin",label,true);
})();
