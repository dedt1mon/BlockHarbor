// Injected only by the standalone WebView2 test. All mutations use a disposable profile.
(() => {
  if (window.top !== window || location.origin !== "http://tauri.localhost") return;
  let failed = false;
  window.addEventListener("error", e => { if (e.error) failed = true; });
  window.addEventListener("unhandledrejection", () => { failed = true; });
  const q = s => document.querySelector(s);
  const visible = s => !!q(s)?.getClientRects().length;
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const wait = async condition => {
    const start = performance.now();
    while (!condition()) {
      if (performance.now() - start > 8000) throw Error("timeout");
      await frame();
    }
  };
  const click = async s => {
    await wait(() => visible(s) && !q(s).disabled);
    q(s).click();
    await frame();
  };
  const nav = key => click('aside [data-view="'+key+'"]');
  const invoke = (cmd,args={}) => window.__TAURI_INTERNALS__.invoke(cmd,args);
  // The diagnostic backend repeats the same embedded PNG-bearing records as
  // the offline paging benchmark. Compare names and artwork to the real shelf.
  // Never send image URLs, names or profile IDs to the test report.
  async function measureMaps(id) {
    const shelf = await invoke("worlds", {id, op:{action:"mapCatalog"}, reference:true});
    const art = shelf.catalog.filter(item => item.icon?.startsWith("data:image/png;base64,"));
    if (!art.length) throw Error("offline covers");
    await click("#library .build-row .settings");
    await click("#addonTabs [data-open-page=maps]");
    await click("#mapBrowse");
    const count = 512, size = 20, last = Math.ceil(count/size)-1;
    await wait(() => visible("#cfNext") && !q("#cfNext").disabled);
    const pageRows = () => [...document.querySelectorAll("#mapRows .map-entry")];
    const verify = async page => {
      const start = page*size;
      const rows = pageRows();
      if (q("#cfPage").textContent !== (page+1)+" / "+(last+1) ||
          q("#cfBack").disabled !== (page===0) || q("#cfNext").disabled !== (page===last) ||
          rows.length !== Math.min(size,count-start)) throw Error("map page");
      const images = rows.map(row=>row.querySelector(".map-symbol img"));
      await Promise.all(images.map(img=>img.decode()));
      await frame();
      const bounds = rows[0].getBoundingClientRect();
      if (!bounds.height || bounds.bottom<=0 || bounds.top>=innerHeight) throw Error("hidden page");
      for (let i=0; i<rows.length; i++) {
        const pos=start+i, original=art[pos%art.length];
        const image=images[i];
        if (!image.isConnected || !image.complete || !image.naturalWidth ||
            image.currentSrc!==original.icon ||
            rows[i].querySelector("strong").textContent!=="Map "+pos+" "+original.project ||
            !rows[i].querySelector(".btn.main:not(:disabled)")) throw Error("wrong card");
      }
    };
    await verify(0);
    const samples=[];
    let page=0;
    for (const step of [1,-1]) {
      const button=q(step>0?"#cfNext":"#cfBack");
      for (let n=0; n<last; n++) {
        button.scrollIntoView({block:"nearest",behavior:"instant"});
        await frame();
        if (document.hidden || button.disabled) throw Error("window");
        const start=performance.now();
        button.click();
        page+=step;
        if (!q("#mapRows").offsetHeight) throw Error("empty page");
        await verify(page);
        samples.push(+(performance.now()-start).toFixed(3));
      }
    }
    await click("#mapManage");
    await click("#backFromView");
    await wait(()=>visible("#newBuild"));
    const sorted=samples.slice().sort((a,b)=>a-b);
    const n=sorted.length;
    return {turns_ms:samples, median_ms:(sorted[n/2-1]+sorted[n/2])/2,
      p95_ms:sorted[Math.ceil(n*0.95)-1], max_ms:sorted[n-1],
      ge100:samples.filter(t=>t>=100).length};
  }
  async function test() {
    const completed = [];
    let step = "boot", navigation_to_scene_ms = null, map_pages = null;
    const next = name => { completed.push(step); step = name; };
    try {
      await wait(() => visible("#play") && visible("#home") && visible("#alerts span"));
      const state = await invoke("state");
      if (state.profiles.length !== 1) throw Error("profile");
      next("visible");
      const start = performance.now();
      while (!await invoke("desk", {op:{kind:"qaReady"}})) {
        if (performance.now() - start > 13000) throw Error("ack");
        await frame();
      }
      next("panorama");
      await wait(() => visible("#harborScene") && q("#harborScene").dataset.panorama);
      const scene = q("#harborScene");
      const context = scene.getContext("2d");
      const samples = new Set();
      for (let i = 1; i <= 7; i++) {
        for (let j = 1; j <= 4; j++) {
          const rgba = context.getImageData(scene.width*i/8, scene.height*j/5, 1, 1).data;
          if (rgba[3]) samples.add(rgba.slice(0,3).join(","));
        }
      }
      if (samples.size < 3) throw Error("blank");
      navigation_to_scene_ms = Math.round(performance.now());
      next("map-pages");
      await nav("builds");
      await wait(() => visible("#library .build-row"));
      map_pages = await measureMaps(state.active);
      next("library");
      await click("#newBuild");
      await wait(() => visible("#editor") && visible("#name"));
      next("create");
      const input = q("#name");
      input.value = "4.0.1 WebView2";
      input.dispatchEvent(new Event("input", {bubbles:true}));
      await click("#save");
      await wait(() => !visible("#editor") && q("#library").querySelectorAll(".build-row").length===2);
      next("trash-single");
      const archive = q("#deletedBuilds");
      const countIs = n => q("#deletedCount").textContent === String(n);
      await click("#library .build-row .trash");
      await wait(() => countIs(1) && visible("#deletedBuilds summary"));
      if (archive.open) throw Error("unexpected expansion");
      await click("#deletedBuilds summary");
      await nav("home");
      await nav("builds");
      if (!archive.open || !visible("#deleted .archive-actions")) throw Error("choice lost");
      next("trash-last");
      await click("#buildAll");
      await click("#buildDelete");
      await wait(() => countIs(2) && visible("#emptyLibrary"));
      if (archive.open || document.activeElement === q("#deletedBuilds summary")) throw Error("archive");
      next("trash-restore");
      await click("#deletedBuilds summary");
      for (const remaining of [1, 0]) {
        await click("#deleted .archive-actions button:not(.media-purge)");
        await wait(() => countIs(remaining));
      }
      if (archive.open || visible("#deletedBuilds") || q("#library").children.length !== 2)
        throw Error("restore");
      next("profile");
      await nav("skins");
      await wait(() => visible("#skinClassic") && visible("#skinSlim") && visible("#pickSkin"));
      // The window and the PNGs are disposable. All file pickers, network
      // operations and the real user profile remain outside this harness.
      const sheet = async (target, cape) => {
        const c = document.createElement('canvas');
        c.width = 2048;
        c.height = cape ? 1024 : 2048;
        const ctx = c.getContext("2d");
        ctx.fillStyle = "#0000ff";
        ctx.fillRect(0,0,c.width,c.height);
        ctx.fillStyle = cape ? "#00ff00" : "#ff0000";
        for (let x=0;x<c.width;x+=32) ctx.fillRect(x,0,15,c.height);
        const blob = await new Promise(resolve => c.toBlob(resolve,"image/png"));
        c.width = c.height = 1;
        if (!blob) throw Error("png");
        const dt = new DataTransfer();
        dt.items.add(new File([blob],"Harbor.png",{type:"image/png"}));
        q(target).dispatchEvent(new DragEvent("drop",{dataTransfer:dt,bubbles:true,cancelable:true}));
      };
      const painted = channel => {
        const canvas = q("#characterPreview canvas");
        if (!canvas) return false;
        const pixels = canvas.getContext("2d").getImageData(0,0,canvas.width,canvas.height).data;
        let found = 0;
        for (let i=0;i<pixels.length;i+=4)
          if (pixels[i+channel]>115 && pixels[i+(channel+1)%3]<80 && pixels[i+(channel+2)%3]<80 &&
              pixels[i+3]>175 && ++found>50) return true;
        return false;
      };
      next("hd-skin");
      await wait(()=>!q("#pickSkin").disabled && q("#skinSave"));
      await sheet("#characterCard",false);
      await wait(()=>!q("#skinSave").disabled && painted(0));
      await click("#skinSave");
      await click("#skinConfirm");
      await wait(()=>visible(".wardrobe-card canvas") && !q("#pickCape").disabled);
      next("hd-cape");
      await sheet("#pickCape",true);
      const startCape = performance.now();
      let savedArt;
      for (;;) {
        savedArt=await invoke("skins",{op:{action:"status"}});
        if (savedArt.hasCapeDetail) break;
        if (performance.now()-startCape>8000) throw Error("cape");
        await new Promise(resolve=>setTimeout(resolve,80));
      }
      if (savedArt.send !== true || savedArt.receive !== true ||
          q(".skin-sharing,#skinSend,#skinReceive")) throw Error("room appearance");
      const active=savedArt.items.find(row=>row.id===savedArt.active);
      if (!active?.hasDetail || active.currentOnly || !savedArt.cape || !active.png)
        throw Error("wardrobe");
      await wait(()=>q("#characterPreview canvas") && !q("#pickCape").disabled);
      q("#characterPreview canvas").dispatchEvent(new KeyboardEvent("keydown",{key:"End",bubbles:true}));
      await wait(()=>painted(1));
      next("multiplayer-ui");
      await nav("coop");
      await wait(() => visible("#coop") && visible("#coopPort"));
      next("appearance");
      await nav("settings");
      await click("#settingsGeneralTab");
      if (document.querySelectorAll(".appearance-colors [data-color-picker]").length !== 48 ||
          q("#topBarTextPicker,#topDividerPicker,#sceneActivePicker,#sceneActiveInkPicker") ||
          getComputedStyle(q("#windowBar")).borderBottomWidth !== "0px")
        throw Error("palette");
      const edit = async (key, hex) => {
        await click("#"+key+"Picker");
        const field=q("#"+key+"Hex");
        field.value=hex;
        field.dispatchEvent(new Event("input",{bubbles:true}));
        await click("#"+key+"Picker");
      };
      await edit("mainText","#FCAABB");
      await edit("topBarIcons","#92EE77");
      await edit("divider","#D758AF");
      await wait(() => {
        const bar = q("#windowBar");
        const line = getComputedStyle(bar,"::after");
        return bar.offsetHeight === 36 && line.height === "1px" && line.pointerEvents === "none" &&
          line.backgroundColor === "rgb(215, 88, 175)" &&
          line.backgroundColor === getComputedStyle(q("aside")).borderInlineEndColor;
      });
      await edit("choice","#352471");
      await edit("choiceText","#FCE197");
      await wait(() => getComputedStyle(q("#windowBar .window-name")).color === "rgb(252, 170, 187)" &&
          getComputedStyle(q("#alerts svg")).color === "rgb(146, 238, 119)");
      await nav("skins");
      const selectedArm="#characterModel [aria-pressed=true]";
      await wait(() => visible(selectedArm) && getComputedStyle(q(selectedArm)).backgroundColor === "rgb(53, 36, 113)" &&
          getComputedStyle(q(selectedArm)).color === "rgb(252, 225, 151)");
      await nav("settings");
      await click("#settingsGeneralTab");
      await click("#iconsTitle");
      await wait(() => visible("#iconNotificationsPicker"));
      if (q("#dashboardIcons").querySelectorAll("fieldset").length !== 7) throw Error("icons");
      const bell = q("#alerts svg");
      const ink = getComputedStyle(bell).color;
      await click("#iconNotificationsPicker");
      const hex = q("#iconNotificationsHex");
      hex.value = "#10CABC";
      hex.dispatchEvent(new Event("input", {bubbles:true}));
      await wait(() => getComputedStyle(q("#alerts span")).backgroundColor === "rgb(16, 202, 188)");
      if (getComputedStyle(bell).color !== ink) throw Error("bell");
      await click("#iconNotificationsPicker");
      next("notifications");
      await click("#alerts");
      await wait(() => visible("#inbox") && !visible("#alerts span"));
      if (!q("#notices").textContent.includes("4.0.1")) throw Error("release");
      q("#inbox").close();
      next("updates");
      await click("#settingsDownloadsTab");
      await wait(() => visible("#maintEmbedded") && visible("#starterPanel"));
      next("ranks");
      await click("#settingsSupportTab");
      await wait(() => visible("#communityRanks") && q("#communityRanks").querySelectorAll("li").length===50);
      next("storage");
      await click("#settingsStorageTab");
      await wait(() => visible("#storageCount") && q("#storageCount").textContent.includes("2"));
      next("return");
      await nav("home");
      await wait(() => visible("#play") && q("#homeBuild")?.options.length===2);
      await Classic.flushAppearance();
      const saved = await invoke("hub", {op:{kind:"preferences"}});
      const colors = saved.detailColors;
      if (colors?.iconNotifications !== "#10cabc" || colors.topBarIcons !== "#92ee77" ||
          colors.divider !== "#d758af" ||
          colors.mainText !== "#fcaabb" || colors.choice !== "#352471" || colors.choiceText !== "#fce197")
        throw Error("persist");
      next("script-errors");
      if (failed) throw Error("script");
      completed.push(step);
      step = "";
    } catch (_) { /* Report only the failing step, never page data. */ }
    await invoke("desk",{op:{kind:"qaFinish",completed,failed:step,
      engine:(navigator.userAgent.match(/(?:Edg|Chrome)\/([0-9.]+)/)?.[1] || ""),
      width:innerWidth,height:innerHeight,scale:devicePixelRatio,navigation_to_scene_ms,map_pages}});
  }
  window.addEventListener("load",test,{once:true});
})();
