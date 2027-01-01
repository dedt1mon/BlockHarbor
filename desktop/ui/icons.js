"use strict";
const paths = {
  storage: "M2.5 13 5 5.5Q5.3 4 7 4h10q1.7 0 2 1.5l2.5 7.5M5 12h14q2.5 0 2.5 2.5v3Q21.5 20 19 20H5q-2.5 0-2.5-2.5v-3Q2.5 12 5 12ZM6 16h1m3 0h1",
  enableAddon: "M12 3a9 9 0 1 1 0 18 9 9 0 1 1 0-18Zm-4 9 3 3 5-6",
  disableAddon: "M12 3a9 9 0 1 1 0 18 9 9 0 1 1 0-18Zm-4 9h8",
  shirt: "M8 3c0 5 8 5 8 0l6 3.5-2 5-3-1.5v11H7V10l-3 1.5-2-5Z",
  rotate: "M8 5 4 9l4 4M4 9h11a5 5 0 0 1 0 10h-4",
  eye: "M1.5 12q10.5-16 21 0-10.5 16-21 0ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  pulse: "M2 12h5l3-9 4 18 3-9h5",
  world: "M3 5.5 9 3l6 2.5L21 3v15.5L15 21l-6-2.5L3 21z M9 3v15.5M15 5.5V21",
  backup: "M4 3h12l5 5v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1 M7 3v6h9V3 M7 21v-8h10v8 M13 5v2",
  archive: "M3 3h18v5H3z M5 8v12h14V8 M10 12h4",
  history: "M3 4v6h6 M4 10a9 9 0 1 1 1 7 M12 7v5l3 2",
  puzzle: "M5 4h4a3 3 0 1 1 6 0h4v5a3 3 0 1 1 0 6v5h-5a3 3 0 1 0-5 0H4v-5a3 3 0 1 0 0-6V5q0-1 1-1z",
  restore: "M3 4v6h6 M4 10a9 9 0 1 1 1 7",
  coffee: "M3 10h14v6a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5z M17 11h2a3 3 0 0 1 0 6h-2 M6 3v3 M10 3v3 M14 3v3",
  home: "M3 10 12 3l9 7v10H15v-6H9v6H3z",
  pencil: "M4 16 16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1z M14.5 5.5l4 4",
  layers: "m3 8 9-5 9 5-9 5z M3 12l9 5 9-5 M3 16l9 5 9-5",
  users:
    "M16 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2 M14 4a4 4 0 0 1 0 8 M19 15a4 4 0 0 1 3 4v2 M13 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  user: "M20 21v-2a5 5 0 0 0-5-5H9a5 5 0 0 0-5 5v2 M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0",
  settings:
    "M4 7h8m4 0h4M4 17h3m4 0h9 M16 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0 M11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
  cube: "m3 7 9-5 9 5v10l-9 5-9-5z M3 7l9 5 9-5 M12 12v10",
  pause: "M8 5v14M16 5v14",
  play: "m7 3 14 9-14 9z",
  plus: "M12 4v16M4 12h16",
  arrow: "M4 12h15m-6-6 6 6-6 6",
  gear: "m9.5 3-.6 2.2-1.4.8-2.2-.6-2.4 4.2 1.6 1.6v1.6l-1.6 1.6 2.4 4.2 2.2-.6 1.4.8.6 2.2h5l.6-2.2 1.4-.8 2.2.6 2.4-4.2-1.6-1.6v-1.6l1.6-1.6-2.4-4.2-2.2.6-1.4-.8-.6-2.2z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  star: "M12 3 14.8 8.7 21.1 9.6 16.5 14.1 17.6 20.4 12 17.4 6.4 20.4 7.5 14.1 2.9 9.6 9.2 8.7Z",
  download: "M12 3v12m-5-5 5 5 5-5 M4 16v4h16v-4",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6",
  upload: "M12 15V3m-5 5 5-5 5 5 M4 15v5h16v-5",
  trash: "M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7",
  close: "m5 5 14 14M19 5 5 19",
  folder: "M3 6h7l2 3h9v11H3z",
  bell: "M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9 M10 21h4 M12 2V1",
  external: "M14 3h7v7M21 3 10 14M10 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5",
  link: "M8 12l7-7m-5-2h8v8 M9 5H4v15h15v-5",
  plug: "M8 3v5m8-5v5 M5 8h14v2a7 7 0 0 1-14 0z M12 17v5",
  sun: "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M12 1v3m0 16v3M1 12h3m16 0h3 M4 4l2 2m12 12 2 2M20 4l-2 2M6 18l-2 2",
  texture: "M3 3h18v18H3z M3 9h18M3 15h18M9 3v6m6 0v6m-6 0v6",
  share: "M8 11l8-5M8 13l8 5 M8 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  copy: "M8 8h12v13H8z M16 8V3H3v13h5",
  down: "m6 9 6 6 6-6",
  check: "m3 12 6 6L21 6",
  refresh: "M20 8a8 8 0 1 0 1 7 M20 3v5h-5",
  back: "M20 12H4m6-6-6 6 6 6",
  image: "M3 4h18v16H3z M3 17l6-6 4 4 3-4 5 5",
  monitor: "M3 3h18v13H3z M12 16v4m-5 1h10",
  game: "M6 7h12l3 10q0 4-4 2l-3-3h-4l-3 3q-4 2-4-2z M7 10v4m-2-2h4m7 1h.1m2-3h.1",
};
const ic = (n) =>
  '<i aria-hidden="true"' + (n === "close" ? ' class="close-icon"' : ["back", "arrow"].includes(n) ? ' class="directional-icon"' : '') + '><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" shape-rendering="geometricPrecision"><path d="' +
  (paths[n] || paths.cube) +
  '"' + (n === "check" ? ' stroke-width="2.5"' : "") + '/></svg></i>';
// Preserve each placeholder and fill newly mounted panels synchronously,
// before any of their handlers run.
function ensurePanel(id) {
  const panel=document.getElementById(id);
  if (panel.childElementCount || typeof mountSecondary!=="function") return;
  panel.innerHTML=mountSecondary(id);
  mountStaticIcons(panel);
}
function mountStaticIcons(root=document) {
  const items=root.querySelectorAll("i[data-icon]");
  if (!items.length) return;
  // Parse each trusted, static SVG once, all in one fragment. Keep
  // placeholders in place so existing names, classes and listeners survive.
  const keys=Array.from(new Set(Array.from(items,item=>item.dataset.icon)));
  const template=document.createElement("template");
  template.innerHTML=keys.map(ic).join("");
  const shapes=new Map(keys.map((key,i)=>[key,template.content.children[i]]));
  for (const item of items) {
    const icon=shapes.get(item.dataset.icon);
    item.removeAttribute("data-icon");
    item.setAttribute("aria-hidden","true");
    if(icon.className) item.className=icon.className;
    item.append(icon.firstElementChild.cloneNode(true));
  }
}
mountStaticIcons();
