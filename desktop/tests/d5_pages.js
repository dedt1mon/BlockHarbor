// Only injected by d5_pages.py into the local Chromium harness. No external URLs.
(kind => {
  const prefix = {modpack:"pack",mod:"mod",shader:"visual",resourcepack:"visual",datapack:"data"}[kind];
  const by = suffix => document.getElementById(prefix + suffix);
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const totals = 3007;
  const calls = [], done = new Set(), covers = new Map(), rows = new Map();
  let coversActive=0, maxCovers=0, modelActive=0, maxModel=0, network=0, maxNetwork=0;
  const report = () => ({calls,maxCovers,maxModel,maxNetwork,labelReads});
  const ids = new Map(), textAt=new Map(), artAt=new Map(), versionAt=new Map(), labelReads=[];
  const sourceId = (type,query,sort,category,who) => [type,query,sort,category,who].join("|");
  const group = (type=kind, op={},who=mock.state.active) => {
    const key=sourceId(type,op.query||"",op.sort||"relevance",op.category||"",who);
    if(!ids.has(key)) ids.set(key,ids.size+1);
    return ids.get(key);
  };
  const id = (set,n) => "B"+String(set).padStart(2,"0")+String(n).padStart(5,"0");
  const title = key => "Project "+key;
  const raw = key => "Adds "+key+" houses to the village.";
  const translated = (key,lang="ru") => (lang==="ru"?"Дома ":"Häuser ")+key+".";
  const art = key => {
    if (!covers.has(key)) {
      const c=document.createElement("canvas"),g=c.getContext("2d");
      c.width=c.height=72;
      const shade=(parseInt(key.slice(1))*29173)%0xFFFFFF;
      g.fillStyle="#"+shade.toString(16).padStart(6,"0");g.fillRect(0,0,72,72);
      g.fillStyle="white";g.fillRect(9,9,54,54);g.clearRect(20,20,32,32);
      covers.set(key,c.toDataURL());
    }
    return covers.get(key);
  };
  Object.defineProperty(window,"LanguageDetector",{value:undefined,configurable:true});
  Object.defineProperty(window,"Translator",{configurable:true,value:{
    availability:async()=>"available",
    create:async({targetLanguage})=>({destroy(){},translate:async source=>{
      maxModel=Math.max(maxModel,++modelActive);
      try{
        await sleep(18);
        const key=source.split(" ")[1];
        textAt.set(key+"/"+targetLanguage,performance.now());
        return translated(key,targetLanguage);
      }
      finally{modelActive--;}
    }})
  }});
  const loader={mod:"fabric",modpack:"fabric",datapack:"datapack",shader:"iris",resourcepack:"minecraft"};
  function versions(type,key) {
    return [{id:key,name:"Release 5.0",number:"5."+key.slice(-4),kind:"release",games:["1.21.1"],
      loaders:[loader[type]],date:"2026-01-01T00:00:00Z",size:12345}];
  }
  function make(type,set,offset,n) {
    const key=id(set,offset+n);
    if(!rows.has(key)) rows.set(key,{id:key,title:title(key),description:raw(key),
        author:"Workshop",downloads:100+n,iconAsset:"icon.png",projectType:type});
    return {...rows.get(key)};
  }
  let fail=true;
  async function supply(type,op,other,who=mock.state.active) {
    const action=op.action;
    if(action==="versions") {
      const preview=!!op.preview;
      await sleep(preview?7:36);
      if(type==="modpack") {
        if(!versionAt.has(op.project))versionAt.set(op.project,performance.now());
        labelReads.push([op.project,preview,performance.now()]);
      }
      return {versions:versions(type,op.project),offline:preview,preview};
    }
    if(action==="cover"||action==="coverDetail") {
      maxCovers=Math.max(maxCovers,++coversActive);
      try{
        await sleep(14);
        const png=art(op.project);
        artAt.set(op.project,performance.now());
        return png;
      }
      finally{coversActive--;}
    }
    if(!["warm","shelf","search","featured"].includes(action)) return other();
    const fields=op.page||op, set=group(type,fields,who);
    const offset=fields.offset||0, key=set+"/"+offset;
    const event={action,type,set,offset,at:performance.now(),query:fields.query||""};
    calls.push(event);
    let preview=false;
    if(action==="shelf") {
      await sleep(4);
      if(!done.has(key)) {
        if(!offset || fields.query) {event.miss=true;return null;}
        // Built-in snapshot after exact release filtering. This is *not*
        // the publisher-only partial flag which applies at offset zero.
        preview=true;
      }
    } else {
      maxNetwork=Math.max(maxNetwork,++network);
      try{
        await sleep(fields.query==="late"?600:fields.query==="wrong"?470:offset===20?1300:90);
        if(fields.query==="error" && fail) {event.error=true;throw Error("Network offline");}
        done.add(key);
      }finally{network--;}
    }
    const size=Math.min(totals-offset,preview?3:20);
    const hits=Array.from({length:size},(_,i)=>make(type,set,offset,i));
    event.returned=performance.now();event.count=hits.length;
    return {hits,total:totals,offline:preview,partial:false,preview,
      more:offset+20<totals,remoteTotal:totals,remoteCount:hits.length};
  }
  const {mods,visual,worlds}=mock;
  mock.packs=async op=>supply(op.kind||"modpack",op,()=>null);
  mock.mods=async(who,op)=>supply("mod",op,()=>mods(who,op),who);
  mock.worlds=async(who,op)=>supply("datapack",op,()=>worlds(who,op),who);
  mock.visual=async(who,op)=>supply(op.kind==="resource"?"resourcepack":"shader",op,()=>visual(who,op),who);

  function onscreen(r,bounds) {
    return r.width>0 && r.height>0 && r.bottom>Math.max(0,bounds.top)
      && r.top<Math.min(innerHeight,bounds.bottom)
      && r.left<Math.min(innerWidth,bounds.right) && r.right>Math.max(0,bounds.left);
  }
  function live(node) {
    if(!node || node.disabled || node.closest("[hidden],[inert]"))return false;
    const r=node.getBoundingClientRect();
    return r.width>0 && node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
  }
  function read(set,offset) {
    const root=by("Hits"),out={};
    const contents=[...root.children], first=contents[0]?.dataset.project;
    out.first=first;out.n=contents.length;
    if (first!==id(set,offset) || root.inert || root.getAttribute("aria-busy")==="true" ||
      contents.length!==Math.min(totals-offset,20)) return out;
    const bounds=root.getBoundingClientRect();
    let artEnd=0, textEnd=0, versionEnd=0, labelsReady=true, labelled=0;
    let shown=0, artReady=true, captionReady=true, translatedCount=0, imageCount=0;
    if(!bounds.width || !bounds.height ||
        !new RegExp("(^|\\D)"+(offset/20+1)+"$").test(by("Page").textContent))return out;
    for (const [i,row] of contents.entries()) {
      const key=id(set,offset+i);
      const desc=row.querySelector("[data-catalog-description]");
      const go=row.querySelector(".btn.main"), picker=row.querySelector("[data-versions],.pack-version");
      if(row.dataset.project!==key || row.querySelector("h3")?.textContent!==title(key)
        || !go || !picker || go.disabled || picker.disabled || !desc)return out;
      const caption=desc.textContent.split("\n")[0], localized=caption===translated(key,document.documentElement.lang);
      if (!localized && caption!==raw(key)) return out;
      const img=row.querySelector(".catalog-cover img");
      const complete=img?.complete && img.naturalWidth>0 && img.src===art(key);
      if(complete)imageCount++;
      if(localized)translatedCount++;
      const r=row.getBoundingClientRect();
      if(!r.height || !r.width)return out;
      if(!onscreen(r,bounds))continue;
      if(!i && (!live(go)||!live(picker)))return out;
      ++shown;
      if(kind==="modpack") {
        if(picker.textContent.includes("5."+key.slice(-4)) && picker.textContent.includes("★")) labelled++;
        else labelsReady=false;
        versionEnd=Math.max(versionEnd,versionAt.get(key)??Infinity);
      }
      artEnd=Math.max(artEnd,artAt.get(key)??Infinity);
      if(!complete || !img.getBoundingClientRect().width)artReady=false;
      if(onscreen(desc.getBoundingClientRect(),bounds)) {
        if (!localized)captionReady=false;
        textEnd=Math.max(textEnd,textAt.get(key+"/"+document.documentElement.lang)??Infinity);
      }
    }
    return {...out,shown,imageCount,translatedCount,cards:shown>0,artReady,captionReady,artEnd,textEnd,versionEnd,labelsReady,labelled};
  }
  async function click(dest,button,query="",sort="relevance",category="") {
    const set=group(kind,{query,sort,category});
    const root=by("Hits"), old=root?.firstElementChild?.dataset.project;
    const tap=by(button);
    if(!live(tap)) throw Error("Inactive "+button+" "+JSON.stringify([old,by("Page").textContent,root.inert]));
    const marks={}, flicker=[], beforeNetwork=calls.length;
    const prepared=done.has(set+"/"+dest);
    const t=performance.now();
    tap.click();
    return new Promise((resolve,reject)=>{
      function frame() {
        const now=performance.now();
        const state=read(set,dest);
        if (old && (state.first!==old || !state.n) && (state.first!==id(set,dest)||state.n!==Math.min(20,totals-dest))) {
          const info=[state.first||"-",state.n].join("/");
          if(flicker.at(-1)?.state!==info)flicker.push({state:info,at:now-t});
        }
        if(now-t>6500) {
          reject(Error(JSON.stringify({kind,button,old,set,dest,state,marks,flicker,
            page:by("Page").textContent,first:root.firstElementChild?.outerHTML.slice(0,1900),calls:calls.slice(-6)})));
          return;
        }
        if (!state.cards) return requestAnimationFrame(frame);
        // The first task following the render opportunity includes the frame.
        // Verify a complete row set again if anything changed while painting.
        setTimeout(()=>{
          const elapsed=performance.now()-t;
          const current=read(set,dest);
          if(!current.cards)return requestAnimationFrame(frame);
          marks.cards??=elapsed;
          if (state.artReady && current.artReady)marks.covers??=elapsed;
          if (state.captionReady && current.captionReady)marks.translations??=elapsed;
          if (state.labelsReady && current.labelsReady)marks.labels??=elapsed;
          if (!state.labelsReady || !current.labelsReady || !state.artReady || !current.artReady || !state.captionReady || !current.captionReady)
            return requestAnimationFrame(frame);
          const reads=calls.slice(beforeNetwork).filter(e=>e.set===set && e.offset===dest);
          // An API response alone does not qualify a page as prepared.
          // The preceding request must have finished before the click, no IPC
          // reread may start, and every necessary visible image and text must
          // be available already. Decoding/layout are still timed in complete.
          const assetsBefore=current.artEnd<t && current.textEnd<t && current.textEnd>0 && current.versionEnd<t;
          resolve({...marks,complete:elapsed,prepared,assetsBefore,
            readyBefore:prepared&&!reads.length&&assetsBefore,dest,flicker,shown:current.shown,
            imageCount:current.imageCount,translatedCount:current.translatedCount,labelled:current.labelled,
            requested:reads.map(v=>v.action)});
        },0);
      }
      requestAnimationFrame(frame);
    });
  }
  async function run(repetitions) {
    const cold=await click(0,"Browse");
    await sleep(205);
    const slow=await click(20,"Next");
    const traverse=[],forward=[],warm=[];
    for(let i=2;i<=5;i++)traverse.push(await click(i*20,"Next"));
    // Same fixed user dwell on fresh pages in D4 and D5. No polling
    // completion before a click and no revisits included in this series.
    let position=5;
    for(let i=0;i<5;i++) {
      await sleep(550);
      position++;
      forward.push(await click(position*20,"Next"));
    }
    for(let i=0;i<repetitions;i++) {
      const back=i%10<5;
      position+=back?-1:1;
      warm.push(await click(position*20,back?"Prev":"Next"));
    }
    return {cold,slow,traverse,forward,warm,...report()};
  }
  function change(q) {
    by("Query").value=q;
    by("Query").dispatchEvent(new Event("input",{bubbles:true}));
  }
  async function settle(expected) {
    for(let i=0;i<200;i++) {
      const state=read(expected,0);
      if(state.cards && state.labelsReady && state.artReady && state.captionReady)return;
      await sleep(18);
    }
    throw Error("Cannot settle "+JSON.stringify([expected,read(expected,0),calls.slice(-5)]));
  }
  async function races() {
    change("late");
    await sleep(55);
    change("winner");
    const expected=group(kind,{query:"winner"});
    await settle(expected);
    await sleep(650);
    if(!read(expected,0).cards)throw Error("Late query won");
    by("Order").selectedIndex=1;
    by("Order").dispatchEvent(new Event("change",{bubbles:true}));
    const sort=by("Order").value;
    await settle(group(kind,{query:"winner",sort}));
    if(by("Category") && by("Category").options.length>1) {
      by("Category").selectedIndex=1;
      by("Category").dispatchEvent(new Event("change",{bubbles:true}));
      await settle(group(kind,{query:"winner",sort,category:by("Category").value}));
      by("Category").selectedIndex=0;
    }
    by("Order").selectedIndex=0;
    change("error");
    const retry=by(prefix==="pack"?"Retry":"TryAgain");
    for(let i=0;i<140&&!live(retry);i++)await sleep(20);
    if(!live(retry))throw Error("No usable retry after network failure");
    fail=false;
    retry.click();
    await settle(group(kind,{query:"error"}));
    if (!BlockHarborLanguage.set("de",false))throw Error("Language switch failed");
    await settle(group(kind,{query:"error"}));
    BlockHarborLanguage.set("ru",false);
    await settle(group(kind,{query:"error"}));
    return report();
  }
  async function profileRace() {
    change("wrong");
    await sleep(60);
    mock.state.active="2"; // Same game and loader, a different build.
    await update();
    for(let i=0;i<100&&!live(by("Browse"));i++)await sleep(20);
    if(!live(by("Browse")))throw Error("Could not switch profiles");
    by("Browse").click();
    await sleep(790);
    const expected=group(kind);
    return {expected,active:mock.state.active,actual:read(expected,0)};
  }
  window.pageBench={run,report,click,races,profileRace,change,settle,group,read,kind};
})
