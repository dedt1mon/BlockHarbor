"use strict";

// Older WebView2 displays a native Windows popup whose dimensions CSS cannot
// constrain. Keep the select itself as the focus, form and event owner.
(() => {
  if (CSS.supports("appearance","base-select") && CSS.supports("selector(::picker(select))")) return;

  document.documentElement.classList.add("legacy-pickers");
  const menu=document.createElement("div");
  menu.id="legacyPicker";
  menu.setAttribute("role","listbox");
  menu.setAttribute("data-user-text","");
  if (menu.showPopover) menu.popover="manual";
  let field, entries, active, height, index, query="", lastKey=0;
  let stopLayout;
  const changes=new MutationObserver(render);

  function close() {
    if (!field) return;
    stopLayout();
    changes.disconnect();
    for (const key of ["aria-controls","aria-expanded","aria-activedescendant"])
      field.removeAttribute(key);
    field=null;
    menu.remove();
    menu.replaceChildren();
    entries=active=null;
    query="";
  }

  function position() {
    if (!field) return;
    const box=field.getBoundingClientRect();
    if (!box.width || field.matches(":disabled") || box.bottom<=0 || box.top>=innerHeight)
      return close();
    const direction=getComputedStyle(field).direction;
    if (menu.dir!==direction) menu.dir=direction;
    height=Math.max(36,Math.ceil(parseFloat(getComputedStyle(document.documentElement).fontSize)*2.25));
    const below=innerHeight-box.bottom, count=Math.min(5,entries.length);
    const up=below<count*height+12 && box.top>below;
    const space=(up ? box.top : below)-12;
    const rows=Math.min(count,Math.max(1,Math.floor(space/height)));
    menu.style.setProperty("--legacy-row",height+"px");
    Object.assign(menu.style,{
      width:box.width+"px",left:box.left+"px",height:(rows*height+2)+"px",
      top:up ? "auto" : box.bottom+5+"px",bottom:up ? innerHeight-box.top+5+"px" : "auto"
    });
  }

  function highlight(next) {
    if (!field || !entries[next]) return;
    active?.removeAttribute("data-active");
    index=next;
    active=menu.children[index];
    active.dataset.active="";
    field.setAttribute("aria-activedescendant",active.id);
    if (index*height<menu.scrollTop) menu.scrollTop=index*height;
    else if ((index+1)*height>menu.scrollTop+menu.clientHeight)
      menu.scrollTop=(index+1)*height-menu.clientHeight;
  }

  function render() {
    if (!field) return;
    entries=Array.from(field.options).filter(o=>!o.closest("[hidden]"));
    if (!entries.length || field.matches(":disabled")) return close();
    const items=entries.map((option,i)=>{
      const row=document.createElement("div");
      row.id="legacyChoice"+i;
      row.setAttribute("role","option");
      row.setAttribute("aria-selected",String(option.selected));
      if (option.matches(":disabled")) row.setAttribute("aria-disabled","true");
      const label=document.createElement("span");
      label.textContent=option.label;
      row.append(label);
      return row;
    });
    menu.replaceChildren(...items);
    position();
    if (!field) return;
    if (menu.showPopover && !menu.matches(":popover-open")) menu.showPopover();
    const current=entries.findIndex(o=>o.selected && !o.matches(":disabled"));
    highlight(current<0 ? Math.max(0,entries.findIndex(o=>!o.matches(":disabled"))) : current);
  }

  function open(select) {
    close();
    select.focus({preventScroll:true}); // also completes deferred option lists
    if (!select.isConnected || select.matches(":disabled")) return;
    field=select;
    field.setAttribute("aria-expanded","true");
    field.setAttribute("aria-controls",menu.id);
    menu.setAttribute("aria-label",field.getAttribute("aria-label") || field.labels[0]?.firstChild?.textContent || field.id);
    (field.closest("dialog[open]") || document.body).append(menu);
    stopLayout=observePickerLayout(field,position);
    changes.observe(field,{childList:true,subtree:true,attributes:true,characterData:true,
      attributeFilter:["disabled","selected","hidden","label"]});
    render();
  }

  function commit(i) {
    const select=field, option=entries[i];
    if (!option || option.matches(":disabled") || select.options[option.index]!==option) return;
    close();
    if (select.selectedIndex===option.index) return;
    select.selectedIndex=option.index;
    for (const type of ["input","change"]) select.dispatchEvent(new Event(type,{bubbles:true}));
  }

  const control=event=>event.target.closest("select:not([multiple]):not(#editor.classic-create select)");
  document.addEventListener("pointerdown",event=>{
    if (menu.contains(event.target)) {
      if (event.target!==menu) event.preventDefault();
      return;
    }
    const select=control(event);
    if (!select || select.size>1 || event.button!==0) return close();
    event.preventDefault();
    if (select===field) close();
    else open(select);
  });
  // Cancel the compatibility mouse event as well as pointer activation.
  document.addEventListener("mousedown",event=>{
    const select=control(event);
    if (select && select.size<=1 && event.button===0) event.preventDefault();
  },true);
  document.addEventListener("click",event=>{
    const select=control(event);
    if (select && select.size<=1 && !event.detail && event.isTrusted)
      select===field ? close() : open(select);
  });
  menu.addEventListener("click",event=>{
    const row=event.target.closest("[role=option]");
    if (row && field) commit(Array.prototype.indexOf.call(menu.children,row));
  });
  document.addEventListener("focusin",event=>{
    if (field && event.target!==field && !menu.contains(event.target)) close();
  });
  document.addEventListener("scroll",event=>{
    if (field && !menu.contains(event.target)) position();
  },true);
  window.addEventListener("blur",close);
  document.addEventListener("close",event=>{
    if (field && event.target.contains(field)) close();
  },true);

  document.addEventListener("keydown",event=>{
    const select=control(event), key=event.key;
    if (!select || select.size>1 || event.isComposing || event.ctrlKey || event.metaKey) return;
    if (field!==select) {
      if (["Enter"," ","ArrowUp","ArrowDown","F4"].includes(key)) {
        event.preventDefault();
        open(select);
      }
      return;
    }
    if (key==="Tab") return close();
    const typing=key.length===1 && key!==" " && !event.altKey;
    if (!typing && !["Escape","Enter"," ","F4","ArrowUp","ArrowDown","Home","End","PageDown","PageUp"].includes(key)) return;
    event.preventDefault();
    if (key==="Escape" || key==="F4" || (event.altKey && key==="ArrowUp")) return close();
    if (key==="Enter" || key===" ") return commit(index);
    if (typing) {
      query=(event.timeStamp-lastKey>750 ? "" : query)+key.toLocaleLowerCase();
      lastKey=event.timeStamp;
      const match=entries.findIndex(o=>!o.matches(":disabled") && o.label.toLocaleLowerCase().startsWith(query));
      if (match>=0) highlight(match);
      return;
    }
    const step=["Home","ArrowDown","PageDown"].includes(key) ? 1 : -1;
    const jump=key.startsWith("Page") ? Math.round(menu.clientHeight/height) : 1;
    const last=entries.length-1;
    let next=key==="Home" ? 0 : key==="End" ? last : Math.max(0,Math.min(last,index+step*jump));
    while (entries[next]?.matches(":disabled")) next+=step;
    highlight(next);
  });
})();
