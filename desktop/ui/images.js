"use strict";

// Keep layout in CSS pixels. Only request larger sources for actual screen
// pixels, including when a window is moved to another monitor.
window.HarborImages = (() => {
  const sizes = [64,96,128,160,192,256,384,512,768,1024,1536,2048];
  function tier(css, ratio=window.devicePixelRatio || 1) {
    const px = Math.ceil(css * ratio);
    return sizes.find(edge=>edge>=px) || sizes[sizes.length-1];
  }
  const watches=new WeakMap(), visible=new Set(), pending=new WeakMap();
  function measure(node, box) {
    const record=watches.get(node);
    if (!record || !visible.has(node) || !node.isConnected || document.hidden) return;
    const edge=Math.max(box.width,box.height);
    if (edge<=0) return;
    const size=tier(edge);
    if (record.size===size) return;
    record.size=size;
    record.callback(size);
  }
  const resize=new ResizeObserver(entries=>{
    for (const entry of entries) {
      const rect=entry.borderBoxSize?.[0];
      measure(entry.target,rect ? {width:rect.inlineSize,height:rect.blockSize} : entry.contentRect);
    }
  });
  function intersections(entries) {
    for (const entry of entries) {
      const node=entry.target, record=watches.get(node);
      if (!record) continue;
      if (entry.isIntersecting && entry.intersectionRect.width>0 && entry.intersectionRect.height>0 && node.isConnected) {
        if (!visible.has(node)) resize.observe(node);
        visible.add(node);
        measure(node,entry.boundingClientRect);
      } else {
        visible.delete(node);
        resize.unobserve(node);
        record.size=0;
      }
    }
  }
  const viewport=new IntersectionObserver(intersections,{threshold:[0,0.001]});
  // rootMargin alone does not reach inside an overflow:auto pane. New
  // WebViews also support scrollMargin on each nested scrollport.
  const ahead=new IntersectionObserver(intersections,{threshold:[0,0.001],
    rootMargin:"180px 0px",scrollMargin:"180px 0px"});
  function watch(node,callback,preload=false) {
    const observer=preload ? ahead : viewport;
    const record={callback,size:0};
    watches.get(node)?.stop();
    record.stop=()=>{
      if (watches.get(node)!==record) return;
      watches.delete(node);
      visible.delete(node);
      observer.unobserve(node);
      resize.unobserve(node);
      pending.delete(node);
    };
    watches.set(node,record);
    observer.observe(node);
    return record.stop;
  }
  function remeasure() {
    if (!visible.size || document.hidden) return;
    const boxes=Array.from(visible,node=>[node,node.getBoundingClientRect()]);
    for (const [node,box] of boxes) measure(node,box);
  }
  let ratio=window.devicePixelRatio || 1;
  function monitor() {
    const next=window.devicePixelRatio || 1;
    if (next===ratio) return;
    ratio=next;
    listen();
    window.dispatchEvent(new Event("harbor-pixel-ratio"));
    remeasure();
  }
  let media;
  function listen(){
    media?.removeEventListener('change',monitor);
    media=matchMedia('(resolution: '+ratio+'dppx)');
    media.addEventListener('change',monitor);
  }
  listen();
  let frame=0;
  function layoutChanged() {
    monitor();
    if (!frame && !document.hidden) frame=requestAnimationFrame(()=>{
      frame=0;
      remeasure();
    });
  }
  window.addEventListener('resize',layoutChanged);
  // The split handle, sidebar and a wrapping toolbar can resize an inner
  // list without the OS resizing the window. Coalesce across all containers.
  const containers=new ResizeObserver(layoutChanged);
  function observePane(node) { containers.observe(node); }
  window.addEventListener('focus',monitor);
  document.addEventListener("visibilitychange",()=>{
    if (document.hidden) {
      for (const node of visible) watches.get(node).size=0;
    } else {monitor();remeasure();}
  });
  window.addEventListener('bh-activity',({detail:hidden})=>{
    if (!hidden) {
      for (const node of visible) watches.get(node).size=0;
      remeasure();
    }
  });
  async function swap(node,src,previous=null,prepare=null) {
    if (!src || !node.isConnected) return null;
    const img=new Image();
    pending.set(node,img);
    img.decoding='async';
    img.alt='';
    img.src=src;
    try {
      await img.decode();
      if (pending.get(node)!==img || !node.isConnected || !img.naturalWidth ||
          (previous && previous.parentNode!==node)) return null;
      if (prepare) prepare(img);
      if (previous) previous.replaceWith(img);
      else node.replaceChildren(img);
      return img;
    } catch { return null; }
    finally { if (pending.get(node)===img) pending.delete(node); }
  }
  return Object.freeze({watch,swap,tier,observePane,isVisible:node=>visible.has(node) && node.isConnected && !document.hidden});
})();
