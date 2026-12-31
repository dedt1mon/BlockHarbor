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
  const viewport=new IntersectionObserver(entries=>{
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
  },{threshold:[0,0.001]});
  function watch(node,callback) {
    const record={callback,size:0};
    watches.get(node)?.stop();
    record.stop=()=>{
      if (watches.get(node)!==record) return;
      watches.delete(node);
      visible.delete(node);
      viewport.unobserve(node);
      resize.unobserve(node);
      pending.delete(node);
    };
    watches.set(node,record);
    viewport.observe(node);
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
  window.addEventListener('resize',monitor);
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
  return Object.freeze({watch,swap,tier,isVisible:node=>visible.has(node) && node.isConnected && !document.hidden});
})();
