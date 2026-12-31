/* Original pixel panorama. A single, reproducible island across four seasons.
   Its beacon is the origin, so the crop stays anchored on very wide displays. */
(() => {
  "use strict";
  const schemes = {
    winter: {
      sky: ["#132047", "#37558a", "#b393ca", "#ffd2be"], sun: "#fffdeb",
      mountain: ["#737baf", "#515f93", "#334a79", "#1e365a"], snow: "#c6d7ef",
      lake: ["#657fa8", "#183959", "#0c243c"], glint: "#afd9ff",
      rock: ["#1b3048", "#314b6a", "#58769a"], ground: ["#839fbf", "#cadef1", "#f4faff"],
      spruce: ["#102944", "#235070", "#4b88a0"], roof: ["#642e37", "#b75143", "#ec8a64"],
    },
    spring: {
      sky: ["#7b90cd", "#f2aec3", "#ffdcbd", "#ffedd2"], sun: "#fff9d6",
      mountain: ["#c691b3", "#9a78a4", "#715f8a", "#424a70"], snow: "#ffe0de",
      lake: ["#eda9bb", "#807cb2", "#454974"], glint: "#ffdeca",
      rock: ["#3b3558", "#624861", "#977078"], ground: ["#436a5c", "#87ae6c", "#c3d87a"],
      spruce: ["#214451", "#377067", "#6a9b79"], roof: ["#493451", "#804362", "#cd7183"],
      leaves: [["#853e6b", "#d4658a", "#ff96b4", "#ffd4d9"], ["#904478", "#c15e94", "#ed82ac", "#ffbace"]],
    },
    summer: {
      sky: ["#388ab9", "#64c5dc", "#aae6dc", "#ffe9a8"], sun: "#fffcd6",
      mountain: ["#83b9bb", "#619c9c", "#387c80", "#1b575f"], snow: "#d3f3e4",
      lake: ["#75cfbf", "#288f9d", "#0e515f"], glint: "#ccfae6",
      rock: ["#253e40", "#485c51", "#8d8c67"], ground: ["#468148", "#8dbc4a", "#cbe567"],
      spruce: ["#103e38", "#23634a", "#569850"], roof: ["#63403a", "#ba5536", "#ef9650"],
      leaves: [["#20573d", "#408043", "#74b643", "#bedf5d"], ["#185242", "#25734a", "#459c53", "#95cb48"]],
    },
    autumn: {
      sky: ["#80445f", "#e77957", "#ffaf53", "#ffdd8a"], sun: "#fff2b2",
      mountain: ["#d37354", "#a5534e", "#854345", "#522f3f"], snow: "#ffb968",
      lake: ["#fd9650", "#ab5345", "#512c3d"], glint: "#ffc76e",
      rock: ["#342539", "#62363c", "#a45f41"], ground: ["#98503b", "#d87a31", "#ffbb40"],
      spruce: ["#322333", "#573735", "#914336"], roof: ["#392d3a", "#694046", "#a5563d"],
      leaves: [["#702a31", "#c74225", "#f97825", "#ffbb46"], ["#a44126", "#df7922", "#ffaf28", "#ffdd59"],
        ["#551e30", "#952435", "#de3d27", "#f76530"]],
    },
  };
  const W = 1200, H = 184, origin = 900, horizon = 110;
  const cache = new Map(), pendingSheets = new Map();
  // The first frame is baked by tools/bake_ui.cjs using compose() at t=0.
  // Only the 1080 pixels reachable at the widest supported crop are needed.
  // The winter sheet includes both phases of the two-pixel aurora stripes.
  const openingWidth=1080, openingX=origin-Math.round(openingWidth*.73);
  let first, requested;
  function readOpening(season) {
    if (!Object.hasOwn(schemes,season)) return;
    if (requested?.name===season) return requested.ready;
    const preload=window.__BH_SHEET?.name===season ? window.__BH_SHEET : null;
    delete window.__BH_SHEET;
    const image=preload?.image || new Image();
    if (!preload) {
      image.decoding="async";
      image.fetchPriority="high";
      image.src="opening-harbor-"+season+".png";
    }
    const next=requested={name:season};
    // An outstanding decode callback can trail a completed local image
    // when the renderer is saturated. Use the same validated bitmap in
    // that case, rather than rebuilding the island on the UI thread.
    next.accept=()=>{
      if (requested!==next || !image.complete ||
          image.naturalWidth!==openingWidth*(season==="winter"?2:1) ||
          image.naturalHeight!==H+92) return false;
      first={season,image};
      return true;
    };
    // WebView2 may deliver the decode promise long after its local image is
    // drawable. Prefer the completed preload, then whichever signal arrives
    // first. Corrupted images leave the normal renderer available.
    next.ready=new Promise(done=>{
      function finish() {
        image.removeEventListener("load",finish);
        image.removeEventListener("error",finish);
        next.accept();
        done();
      }
      if (image.complete) return finish();
      image.addEventListener("load",finish);
      image.addEventListener("error",finish);
      (preload?.ready || image.decode()).then(finish,finish);
    });
    return next.ready;
  }
  const startup = readOpening(["winter","spring","summer","autumn"][window.__BH_ART] || window.HarborSeasons?.current("auto"));

  // Load the animated layers only for a running animation or a settings preview.
  function prime(season, urgent=false) {
    if (!Object.hasOwn(schemes,season) || cache.has(season)) return;
    if (pendingSheets.has(season)) return pendingSheets.get(season).ready;
    const image=new Image();
    image.decoding="async";
    if (urgent) image.fetchPriority="high";
    image.src="harbor-"+season+".png";
    const accept=()=>{
      if (!cache.has(season) && image.complete && image.naturalWidth===W && image.naturalHeight===3*H+92)
        cache.set(season,{sheet:image});
      return cache.has(season);
    };
    // A valid local atlas can already be drawable while a decode callback
    // is queued behind the renderer. Accept either signal, once.
    const ready=new Promise(done=>{
      let settled=false;
      function finish(){
        if (settled) return;
        settled=true;
        image.removeEventListener("load",finish);
        image.removeEventListener("error",finish);
        accept();
        done();
      }
      if (image.complete) return finish();
      image.addEventListener("load",finish);
      image.addEventListener("error",finish);
      image.decode().then(finish,()=>{if (image.complete) finish();});
    }).finally(()=>pendingSheets.delete(season));
    pendingSheets.set(season,{ready,accept});
    return ready;
  }

  // A late response is not a corrupt PNG. When the opening sheet is still
  // in flight, allow the matching animation atlas to supply the same t=0
  // composition. The common case does not fetch any extra image. A broken
  // or stalled pair still falls back to the original on-device renderer.
  function awaitPanorama(season, sheet) {
    if (first?.season===season || requested.accept() || cache.has(season))
      return Promise.resolve();
    return new Promise(done=>{
      let ended=false, mainDone=false, layersStarted=false, layersDone=false;
      const tryLayers=setTimeout(startLayers,4);
      // At most one extra frame of slack for a busy decoder. A genuine
      // failure of both assets falls through immediately, without waiting.
      const fallback=setTimeout(()=>{ if (!available()) finish(); },48);
      function finish() {
        ended=true;
        clearTimeout(tryLayers);
        clearTimeout(fallback);
        done();
      }
      function available() {
        if (ended) return true;
        if (requested?.name!==season || requested.accept() || cache.has(season) ||
            pendingSheets.get(season)?.accept() || (mainDone && layersDone)) {
          finish();
          return true;
        }
        return false;
      }
      function startLayers() {
        if (available() || layersStarted) return;
        layersStarted=true;
        const other=prime(season,true);
        if (!available()) other.then(()=>{layersDone=true; available();});
      }
      function opened() {
        mainDone=true;
        if (!available()) startLayers();
      }
      sheet.then(opened,opened);
    });
  }

  // Defer only the two dependent canvases, never the rest of the UI. A
  // fast manual season change or resize supersedes a pending first paint.
  let openingSeason, pendingShore, pendingScene;
  function opening(season) {
    const sheet=readOpening(season);
    if (!sheet) return;
    openingSeason=season;
    return awaitPanorama(season,sheet).then(()=>{
      if (openingSeason!==season) return;
      if (requested?.name===season && first?.season!==season) requested.accept();
      openingSeason=undefined;
      const bank=pendingShore, main=pendingScene;
      pendingShore=pendingScene=null;
      if (bank?.isConnected && bank.dataset.drawn===season) shore(bank,season,true);
      if (main?.isConnected && main.dataset.pendingScene===season &&
          document.documentElement.dataset.season===season) {
        draw(main,season);
        main.dataset.panorama=season;
        delete main.dataset.pendingScene;
      }
    });
  }

  function render(season, shore = false) {
    const p = schemes[season], winter = season === "winter", summer = season === "summer";
    const image = document.createElement("canvas");
    image.width = shore ? 192 : W;
    image.height = shore ? 92 : H;
    const g = image.getContext("2d");
    g.imageSmoothingEnabled = false;
    if (!shore) g.translate(origin, 0);
    let seed = 47653;
    const random = () => (seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 4294967296;
    const n = range => Math.floor(random() * range);
    const pick = a => a[n(a.length)];
    let lastFill;
    function box(x, y, w, h, color) {
      if (color !== lastFill) g.fillStyle = lastFill = color;
      g.fillRect(Math.round(x), Math.round(y), Math.round(w), Math.round(h));
    }
    function gradient(y, bottom, colors) {
      const fill = g.createLinearGradient(0,y,0,bottom);
      colors.forEach((color,i) => fill.addColorStop(i / (colors.length - 1), color));
      box(-origin,y,W,bottom-y,fill);
    }
    function light(x, y, r, color) {
      const fill = g.createRadialGradient(x,y,0,x,y,r);
      fill.addColorStop(0,color);
      fill.addColorStop(1,color.slice(0,7) + "00");
      box(x-r,y-r,2*r,2*r,fill);
    }
    function oval(x,y,rx,ry,color) {
      for (let i=-ry;i<=ry;i++) {
        const dx = Math.round(rx*Math.sqrt(1-i*i/(ry*ry)));
        box(x-dx,y+i,2*dx+1,1,color);
      }
    }
    function sparkle(x,y,c) {
      box(x-1,y,3,1,c); box(x,y-1,1,3,c);
    }
    // Tapered, tiered branches, with snow collecting on top of each bough.
    function fir(x,y,h,c=p.spruce,snow=winter) {
      const w = Math.max(1, Math.floor(h*.21));
      box(x-1,y-h,2,h,c[0]);
      for (let k=5;k>=0;k--) {
        const top = y-h+Math.floor(h*k*.125), height = Math.ceil(h*.27);
        const r = Math.ceil(w*(.31+.14*k));
        for (let i=0;i<height;i+=2) {
          const dx=Math.ceil((i+1)/height*r);
          const edge=top+i;
          box(x-dx,edge,2*dx+1,3,c[0]);
          box(x-dx,edge,dx+n(2),2,c[1]);
          if (i+3<height) box(x-dx,edge,Math.ceil(dx*.5),2,c[2]);
          if (snow && i+4<height && k<5) {
            box(x-dx,edge,Math.max(1,dx-n(3)),2,p.ground[1]);
            box(x-dx,edge,Math.max(1,dx*.45),1,p.ground[2]);
            if (n(3)) box(x+dx-2,edge,2,1,p.ground[0]);
          }
          if (dx>2) box(x-dx+n(dx),edge+2,2,2,c[n(2)]);
        }
        for (let i=0;i<r;i++) box(x+n(2*r)-r,top+height-1,1+n(2),1+n(3),c[0]);
      }
    }
    function tree(x,y,h,kind) {
      if (!p.leaves) return fir(x,y,h);
      const c = p.leaves[kind % p.leaves.length], w=h*.35, trunk=p.rock[0];
      box(x-2,y-h*.8,4,h*.8,trunk); box(x-2,y-h*.6,1,h*.6,p.rock[2]);
      for (const side of [-1,1]) for (let i=0;i<w*.7;i+=2)
        box(x+side*i-1,y-h*.25-i,3,4,trunk);
      // Offset cuboid sprays keep the crown legible even in the small previews.
      for (const [a,b,r] of [[.38,.6,.75],[-.47,.57,.8],[0,.72,.96],[.52,.75,.54],[-.17,.93,.61]]) {
        const x0=x+a*w,y0=y-b*h,dx=w*r,dy=dx*.74;
        for(let i=0;i<dx*2;i+=3) {
          const edge=Math.abs(i-dx)/dx;
          const y1=y0-dy+Math.floor(edge*edge*5)+n(4);
          box(x0-dx+i,y1,4,dy*1.7+n(4),c[0]);
          box(x0-dx+i,y1,4,dy*1.36+n(3),c[1]);
          box(x0-dx+i,y1,4,Math.max(2,dy*(1.3-.42*i/dx))+n(3),c[2]);
          box(x0-dx+i,y1,4,i<dx ? 3+n(4):n(4),c[3]);
        }
        for(let i=0;i<dx*1.6;i++)
          box(x0-dx+n(dx*2),y0-dy*.6+n(dy*1.42),1+n(3),1+n(3),pick(c));
      }
    }
    if (shore) {
      for(let layer=0;layer<3;layer++){
        g.globalAlpha=[.17,.33,.64][layer];
        for(let x=0;x<192;x++){
          const y= Math.floor(52 + Math.sin(x*.038+layer*2)*9 + layer*12 + Math.sin(x*.12)*3+n(3));
          box(x,y,1,92-y,p.mountain[1]);
          if(x%6===0)fir(x,y+3,7+n(19),[p.mountain[1],p.mountain[1],p.mountain[1]],false);
        }
      }
      g.globalAlpha=.88;
      fir(16,90,49); fir(35,91,32); fir(135,92,41);
      for(let x=0;x<192;x+=4){
        const y=84+Math.round(2*Math.sin(x/12)+Math.sin(x/7));
        box(x,y,4,92-y,p.rock[0]);box(x,y,4,2,p.ground[0]);
      }
      tree(166,87,season==="winter"?66:41,0);
      fir(189,90,50);
      for (let i=0;i<14;i++) box(n(192),n(60)+16,1,1,p.glint+"aa");
      sparkle(65,31,p.glint); sparkle(122,45,p.glint);
      return image;
    }
    const orbX=-99, orbY=winter?36:season==="autumn"?55:41;
    gradient(0,horizon,p.sky);
    if (winter) {
      // Stars stay fixed while two independent veils drift above the mountain ridge.
      for(let i=0;i<390;i++){
        const x=n(W)-origin, y=n(84);
        if((x-orbX)**2+(y-orbY)**2<18**2)continue;
        if(i%24===0) sparkle(x,y,"#efffff");
        else box(x,y,1,1,pick(["#b7f2ff","#c4dcff87","#d2f2ff90"]));
      }
    }
    light(orbX,orbY,64,p.sun+(winter?"52":"88"));
    const radius = winter ? 13 : summer ? 15 : 19;
    if(winter) {
      // A single, hand-stepped contour. The hollow stays clear of stars.
      const crescent=[
        [-4,0],[-6,-2],[-8,-4],[-9,-5],[-10,-6],[-11,-6],[-11,-7],
        [-12,-7],[-12,-7],[-13,-7],[-13,-7],[-13,-7],[-13,-6],[-13,-6],
        [-13,-5],[-12,-4],[-12,-3],[-11,-2],[-11,0],[-10,2],[-9,5],
        [-8,10],[-7,9],[-5,7],[-3,5],[-1,3]
      ];
      crescent.forEach(([a,b],i)=>{
        box(orbX+a,orbY+i-12,b-a+1,1,p.sun);
        if (b-a>5) box(orbX+a,orbY+i-12,1,1,"#dae3fb");
      });
    } else {
      oval(orbX,orbY,radius,radius,p.sun);
    }
    function takeLayer() {
      const layer=document.createElement("canvas");
      layer.width=W;layer.height=H;
      layer.getContext("2d").drawImage(image,0,0);
      g.clearRect(-origin,0,W,H);
      return layer;
    }
    const sky=takeLayer();
    seed=83945;
    // Stepped summits, snowfields and a pine-lined far bank.
    for(let layer=0;layer<4;layer++){
      for(let x=-origin;x<W-origin;x+=2) {
        const period=layer?64:49;
        const edge=Math.abs(((x+1200+layer*47)%(2*period))-period);
        let y= Math.round([50,70,87,103][layer] + edge*[.81,.42,.21,.08][layer]
          + Math.sin(x/21+layer*3)*5 + Math.sin(x/6)*2 + n(3));
        if (layer===3) y=Math.min(109,y);
        const col=p.mountain[layer];
        box(x,y,2,horizon-y,col);
        if(layer===0 && y<71) {
          const side=(x+1200)%(2*period)<period;
          box(x,y,2,Math.max(1,Math.floor((71-y)*(side ? .82 : .39)+n(5))),p.snow+(side?"c9":"7b"));
        }
        if(layer>=2 && n(2)) {
          const height=n(layer===2?6:11)+2;
          box(x,y-height,1,height,col);box(x-1,y-Math.floor(height*.55),3,Math.ceil(height*.55),col);
        }
      }
    }
    for(let i=0;i<100;i++)box(n(W)-origin,107-n(4),1+n(2),1,"#ffcc70");
    gradient(horizon,H,p.lake);
    // Sample the actual skyline for irregular reflected bands.
    // Compose only the source strip for lake reflections. No sky is baked
    // into the gaps above the peaks, so clouds can pass behind the ridges.
    const skyline=document.createElement("canvas");
    skyline.width=W; skyline.height=horizon;
    const context=skyline.getContext("2d");
    context.drawImage(sky,0,0);context.drawImage(image,0,0);
    g.globalAlpha=.34;
    for(let y=horizon;y<H;y++)
      g.drawImage(skyline,0,2*horizon-y-1,W,1,-origin+n(7)-3,y,W,1);
    g.globalAlpha=1;
    for(let i=0;i<1300;i++) {
      const x=n(W)-origin, y=horizon+n(H-horizon);
      box(x,y,2+n(15),1,pick([p.glint+"4d",p.glint+"33",p.lake[2]+"70"]));
    }
    function reflection(x,y,w,len,color) {
      for (let i=0;i<len;i++) {
        const dx=n(w)+1;
        g.globalAlpha=(1-i/len)*.66;
        box(x-dx/2+n(9)-4,y+i,dx,1,color);
      }
      g.globalAlpha=1;
    }
    reflection(orbX,horizon,29,65,p.sun);
    const lake=takeLayer();
    // Main rocky headland. The stepped coast is unchanged across seasons.
    seed=9931;
    function bank(left,right,y,rise) {
      // Continuous turf over broad, staggered layers of rock. Each tree
      // uses the same elevation function as the ground below its trunk.
      const height=x=>Math.round(y-rise*Math.min(1,(x-left)/61)+Math.cos(x/22)*2);
      for(let x=left;x<right;x+=2) {
        const top=height(x), foot=Math.round(y+8+Math.sin(x/31)*4);
        box(x,foot,2,2+n(2),p.lake[2]);
        box(x,foot+3,2,n(6),p.lake[2]+"78");
        box(x,top,2,foot-top,p.rock[0]);
        if(n(7)===0)box(x,foot+3,4+n(8),1,p.glint+"82");
      }
      for(let level=0;level<4;level++){
        for(let x=left+5+n(9);x<right;x+=8+n(12)){
          const top=height(x)+1+level*5+n(3), w=7+n(12);
          if(top+5>=y+8+Math.sin(x/31)*4)continue;
          box(x,top,w,4+n(3),p.rock[level===3?0:1]);
          box(x,top,w-3,1+Number(!level),p.rock[level<2?2:1]);
          box(x,top+1,2,2+n(2),p.rock[2]);
        }
      }
      for(let x=left;x<right;x+=3) {
        const top=height(x);
        box(x,top-2,3,7+n(3),p.ground[0]);
        box(x,top-2,3,4+n(3),p.ground[1]);
        box(x,top-2,3,1,p.ground[2]);
        if(n(4)===0)box(x,top+1,4,1,p.ground[2]);
      }
      return height;
    }
    const hill=bank(-94,300,130,19);
    // Down the waterline the dark base breaks into short shale shelves.
    for(let x=-78;x<202;x+=6+n(8)){
      const y=131+Math.round(3*Math.sin(x/31)), w=5+n(9);
      box(x,y,w,4+n(2),p.rock[1]); box(x,y,w-3,1,p.rock[2]);
      box(x+3,y+4,3+n(6),2,p.rock[0]);
      if(n(2))box(x-2,y+7,4+n(7),1,p.glint+"7a");
    }
    for(let i=0;i<28;i++) {
      const x=12+n(223);
      fir(x,hill(x)+1,23+n(41));
    }
    for(const [x,h] of [[-40,47],[-54,31],[-25,33]])fir(x,hill(x)+2,h);
    tree(94,hill(94)+2,62,1);tree(135,hill(135)+3,53,0);
    // Flat terrace under the keeper's house and the foot of the lighthouse.
    for(let x=-66;x<165;x+=3) {
      const bottom=125+Math.round(Math.sin(x/11)*1.5);
      box(x,hill(x)+2,3,bottom-hill(x),p.ground[0]);
      box(x,bottom-5,3,6+n(2),p.ground[1]);
      if(n(2))box(x,bottom-3,3,1,p.ground[2]);
    }
    function windowLight(x,y,w,h) {
      box(x-1,y-1,w+2,h+2,"#392537");
      box(x,y,w,h,summer?"#7cbabc":"#ffab43");
      box(x,y,w-1,h-2,summer?"#bce1d7":"#ffdb76");
      if(!summer) light(x+w/2,y+h/2,w+5,"#ff9e3c96");
      box(x+Math.floor(w/2),y,1,h,"#693632"); box(x,y+Math.floor(h/2),w,1,"#753930");
      box(x-1,y+h,w+2,1,winter?p.ground[1]:"#ae6c44");
    }
    // Banded harbor light, iron gallery and weather vane.
    function beacon() {
      const trim="#253044", shade=winter?"#7891af":"#aa7965", wall=winter?"#dce6f3":"#ffe0ab";
      for(let y=48;y<=112;y++){
        const half=8+Math.floor((y-48)/12);
        const band=(y>=60&&y<72)||(y>=86&&y<98);
        box(-half,y,half*2+1,1,band?"#862d39":shade);
        box(-half,y,half+3,1,band?"#d64437":wall);
        box(-half,y,3,1,band?"#ff7751":"#fff4d5");
        if(n(5)===0)box(-half+n(half*2-3),y,3,1,"#19253524");
      }
      for(const y of [52,76,101]) {
        box(-4,y,4,7,trim); box(-3,y+1,2,5,summer?"#8cbfcb":"#ffbf5e");
      }
      box(-15,109,31,5,trim); box(-14,109,24,2,shade);
      box(-11,47,23,3,trim); box(-15,44,31,3,trim);
      box(-15,39,31,1,trim);
      for(let i=-15;i<=15;i+=5) box(i,39,1,6,trim);
      box(-9,26,19,18,trim); box(-7,28,15,13,summer?"#578599":"#ff9940");
      box(-6,28,10,12,summer?"#8bc3cd":"#ffe479");
      for(const i of [-4,4]) box(i,27,1,15,"#904533");
      box(-2,28,5,11,summer?"#c1e3da":"#fffed4");box(-11,40,23,3,trim);
      box(-12,24,25,3,trim);
      for(let i=0;i<6;i++){
        box(-11+2*i,23-i*2,23-4*i,2,"#9d3540");
        box(-11+2*i,23-i*2,13-2*i,2,winter?"#dfecff":"#ff7442");
      }
      box(0,7,1,8,trim);
      if(!summer){light(0,34,21,"#ffbb3dbd"); light(-1,34,9,"#fff6b6e6");}
    }
    beacon();
    function cottage(x,y) {
      const c=p.roof, edge="#302337", sun=winter?p.ground[2]:c[2];
      const plank=winter?"#af6542":"#bc693a", shade=winter?"#743f3c":"#84412f";
      const teal=winter?"#377088":"#226367";
      const sill=winter?"#fff8ee":"#d88a4b";
      const block=(u,v,w,h,col)=>box(x+u,y+v,w,h,col);
      // Stone footings, overlapping clapboards, corner posts and braces.
      block(-28,-25,57,28,edge);
      for(let i=0;i<7;i++){
        block(-26,-6-3*i,26,2,i%2?"#9e4e31":plank);
        block(2,-6-3*i,25,2,i%2?"#743934":shade);
        block(-26,-6-3*i,12,1,plank);
      }
      for(const u of [-27,0,26]) {
        block(u,-22,2,21,edge);
        block(u,-22,1,20,shade);
      }
      for(let i=0;i<8;i++){
        block(-27+7*i,-1,6,3,p.rock[1]);
        block(-27+7*i,-1,5,1,p.rock[2]);
      }
      // Staggered tile seams on the sunward pitch. A continuous snow cap
      // replaces the tile texture in winter, down to the individual eaves.
      for(let i=0;i<=20;i++){
        const d=Math.round(i*.75), v=-23-i, l=-30+d;
        block(l-1,v,63-2*d,1,edge);
        block(l,v,29,1,winter?p.ground[1]:c[1]);
        if(winter) {
          block(l,v,20+Math.floor(4*sin(i*.4)),1,p.ground[2]);
          if(i%6<2)block(l+24,v,4,1,p.ground[2]);
        } else {
          if(i%4===0)block(l,v,29,1,c[2]);
          for(let j=Math.floor(i/4)%2?5:2;j<29;j+=8) {
            block(l+j,v,1,1,c[0]);
            if(i%4===3)block(l+j-3,v,3,1,c[2]);
          }
        }
        block(l,v,2,1,sun);
        const half=15-d;
        if(half>2) {
          block(15-half+2,v,2*half-3,1,i%3===0?"#5e3235":shade);
          block(14,v,2,1,edge);
        }
        block(-2+d,v,3,1,sun);block(29-d,v,2,1,winter?p.snow:c[2]);
      }
      block(-16,-44,33,1,edge);block(-15,-43,31,1,sun);
      block(-31,-23,33,3,edge);block(-30,-23,32,1,sun);
      for(const k of [-26,-14,-2])block(k,-20,2,2,shade);
      // Staggered bricks and flared chimney cap. Its centre stays aligned
      // with the smoke plume as the amount of roof snow changes.
      block(-15,-47,8,10,edge);
      for(let i=0;i<3;i++){
        block(-14,-45+i*3,6,3,"#905043");
        block(-14,-45+i*3,5,2,"#cc6940");
        block(i%2?-11:-13,-45+i*3,1,2,shade);
      }
      block(-16,-48,10,3,edge);block(-15,-47,8,1,shade);
      block(-16,-48,10,1,winter?p.snow:"#eda06a");
      block(-16,-37,10,1,edge);block(-16,-38,10,1,winter?p.snow:c[0]);
      // A small dormer with its own recessed casement and pitched cap.
      block(-14,-34,14,9,c[0]);block(-13,-34,12,8,edge);
      for(let i=0;i<7;i++){
        const r=7-i;
        block(-7-r,-34-i,2*r+1,2,edge);
        block(-7-r,-34-i,2,1,sun);block(-8+r,-34-i,2,1,sun);
        if(r>2)block(-5-r,-33-i,2*r-3,1,shade);
      }
      windowLight(x-10,y-33,5,5);
      block(-12,-27,9,1,sill);
      // The keeper's loft and the projecting porch roof over the front door.
      windowLight(x+12,y-30,5,7);
      block(10,-23,9,1,sill); block(4,-20,21,1,edge);
      for(const u of [6,22]) {
        block(u,-17,2,16,edge);block(u,-16,1,14,"#a56141");
      }
      block(9,-17,12,16,edge);block(10,-16,10,14,teal);
      block(11,-15,1,12,"#699089");block(13,-6,5,3,"#204755");
      block(14,-6,4,2,"#407878");block(18,-7,2,1,"#ffcc5a");
      windowLight(x+12,y-14,5,6);
      block(4,-19,21,3,edge);block(5,-19,19,1,sun);
      block(4,-18,20,1,winter?p.snow:c[1]);
      block(5,-2,19,3,p.rock[1]);block(5,-2,19,1,sill);
      block(3,1,23,2,p.rock[0]);block(3,1,23,1,p.rock[2]);
      // Painted shutters and window boxes, filled with seasonal flowers.
      for(const u of [-22,-10]){
        for(const a of [u-2,u+8]){
          block(a,-16,2,10,edge);block(a,-15,1,8,teal);
          block(a,-14,1,1,"#76ada0");block(a,-9,1,1,"#76ada0");
        }
        windowLight(x+u,y-16,7,9);
        block(u-1,-6,9,3,shade);block(u,-6,7,2,"#b36439");
        if(winter)block(u-1,-7,9,2,p.ground[2]);
        else {
          block(u-1,-7,9,2,p.spruce[1]);
          for(let i=0;i<3;i++)block(u+3*i,-8+i%2,2,2,i===1?"#fff5aa":
            summer?"#f55344":season==="spring"?"#ffa4bd":"#fa7b2d");
        }
      }
      // Short icicles, stacked firewood and a hooded porch lamp.
      if(winter)for(const [u,h] of [[-29,3],[-27,2],[-16,2],[-3,3],[0,2],[5,2],[23,3]])
        block(u,u>1?-17:-22,1,h,p.snow);
      block(29,-6,11,8,edge);
      for(let i=0;i<2;i++)for(let j=0;j<3;j++) {
        block(30+3*j,-5+3*i,2,2,"#e59a52");
        block(30+3*j,-4+3*i,1,1,"#95523c");
      }
      block(28,-7,12,2,winter?p.snow:c[1]);block(28,-7,12,1,sun);
      block(21,-14,4,6,edge);block(22,-13,2,3,summer?"#92b8b2":"#fff1a4");
      if(!summer)light(x+23,y-12,6,"#ff971eb0");
    }
    cottage(41,124);
    tree(-52,125,winter?51:36,0);
    tree(94,126,winter?74:51,0);
    tree(119,126,41,1);
    for (let x=-65;x<165;x+=2+n(4)) {
      const y=126+Math.sin(x/9)*1.5+n(3);
      if(x>15 && x<69)continue;
      box(x,y,5+n(4),3,p.ground[0]);box(x,y-1,4+n(4),2,p.ground[1]);
      if (!winter && n(3)===0) {
        box(x+1,y-4,1,4,p.spruce[1]);box(x,y-5,3,2,pick(["#fff8cd","#ff8798","#ffc534"]));
      }
    }
    // A narrow stone walk connects the front steps to the head of the pier.
    for(let j=0;j<7;j++) {
      const x=49-j*6, y=127+Math.floor(.62*j);
      box(x,y,7,2,p.rock[1]);box(x,y,6,1,winter?p.ground[1]:p.rock[2]);
    }
    for(const x of [-107,-68,-33,27,53]) reflection(x,142,8,36,summer?p.glint:"#ffb053");
    // Timber jetty with lanterns and pilings.
    for(let x=-110;x<18;x+=5){
      box(x,135,5,5,"#59363a");box(x,134,4,4,"#aa6242");
      box(x,134,5,2,winter?p.ground[1]:"#e6a86b");
    }
    for(let x=-107;x<11;x+=19){
      box(x-2,130,4,18+n(4),"#432c33");box(x-2,130,2,14,"#976346");
      box(x-2,130,4,2,p.ground[2]);
      if((x+107)%38===0) {
        box(x-1,121,2,11,"#543133");box(x-3,117,6,7,"#442333");
        box(x-2,118,4,5,summer?"#6a8790":"#ffbd3b");box(x-1,118,2,4,summer?"#bdd9d0":"#fff5be");
        box(x-4,116,8,2,winter?p.snow:"#962f2a");if(!summer)light(x,121,11,"#ffb438b2");
      }
    }
    // A close wooded bank frames the picture at the edge of the crop.
    const near=bank(73,300,178,26);
    for(let x=132;x<280;x+=27) fir(x,near(x)+2,73+n(60));
    tree(155,near(155)+4,79,1);tree(119,near(119)+4,49,2);
    fir(105,near(105)+3,39);fir(190,near(190)+5,91);
    return {sky,lake,coast:image};
  }
  // Composite animated pixel layers at the original 184-pixel resolution.
  // Time drives positions, so slower frames do not change wind or wave speed.
  let scene,ctx,seeds,veils;
  function initMotion() {
    scene=document.createElement("canvas");
    scene.width=W; scene.height=H;
    scene.addEventListener("contextrestored",restored);
    ctx=scene.getContext("2d",{alpha:false});
    ctx.imageSmoothingEnabled=false;
    let state=763;
    const rand=()=>((state=(Math.imul(state,1664525)+1013904223)>>>0)/4294967296);
    seeds=Array.from({length:400},()=>[rand(),rand(),rand(),rand()]);
    veils=["#67ffca","#96a2ff"].map(color=>{
      const f=ctx.createLinearGradient(0,-49,0,6);
      f.addColorStop(0,color+"00");f.addColorStop(.52,color+"52");
      f.addColorStop(.89,color);f.addColorStop(1,color+"00");return f;
    });
  }
  const wrap=(v,m)=>v-Math.floor(v/m)*m;
  const {sin,cos,round}=Math;
  function rect(x,y,w,h,c) {
    ctx.fillStyle=c;
    ctx.fillRect(round(x),round(y),round(w),round(h));
  }
  function line(x1,y1,x2,y2,c) {
    const n=Math.max(Math.abs(x2-x1),Math.abs(y2-y1),1);
    for(let i=0;i<=n;i++) rect(x1+i*(x2-x1)/n,y1+i*(y2-y1)/n,1,1,c);
  }
  function glow(x,y,r,color) {
    const g=ctx.createRadialGradient(x,y,0,x,y,r);
    g.addColorStop(0,color);g.addColorStop(1,color.slice(0,7)+"00");
    rect(x-r,y-r,2*r,2*r,g);
  }
  // Stripes never overlap. Composite the transparent layer with the sky
  // once per veil, instead of asking the renderer to blend every two-pixel stripe
  // separately against the full destination.
  let lights;
  function northernLights(t,left,right){
    if (!lights) {
      const layer=document.createElement("canvas");
      layer.width=W; layer.height=H;
      lights=layer.getContext("2d");
    }
    const pen=lights;
    ctx.globalCompositeOperation="screen";
    for(let k=1;k>=0;k--){
      pen.resetTransform();
      pen.clearRect(0,0,W,H);
      pen.fillStyle=veils[k];
      for(let x=left;x<right;x+=2){
        const y=round(33+k*10+12*sin(x/51+t*.33+k)+7*sin(x/24-t*.43+k*3)+2*sin(x/9+t*.35));
        pen.globalAlpha=(k ? .22 : .47)*(.76+.23*sin(x/49+t*.59)+.12*sin(x*6.28/7+t*.18));
        pen.setTransform(1,0,0,1,origin,y);
        pen.fillRect(x,-49,2,55);
      }
      ctx.drawImage(pen.canvas,-origin,0);
    }
    ctx.globalCompositeOperation="source-over";
  }
  function clouds(t,autumn) {
    for(let i=0;i<20;i++){
      const [x0,y0,z,j]=seeds[i];
      const x=wrap(x0*(W+180)+t*(1.9+z*2.7),W+180)-origin-90;
      const y=round(8+y0*46),w=round(25+j*51);
      ctx.globalAlpha=.44+z*.28;
      const bright=autumn?"#ffe09b":"#fff7dd",shade=autumn?"#df947e":"#efbacc";
      rect(x-w*.75,y+2,1.52*w,1,bright+"90");
      for(let a=0;a<6;a++){
        const dx=(a-2.5)*w/6,h=round((.5+.5*seeds[i+a][1])*(14-Math.abs(a-2.5)*4));
        rect(x+dx-w/7,y-h,w/3,h,shade);
        rect(x+dx-w/7,y-h,w/3,Math.max(1,h*.5),bright);
      }
      rect(x-w*.52,y,w,1,bright);
      rect(x+w*.6,y-2,9,1,bright);
    }
    ctx.globalAlpha=1;
  }
  function birds(t){
    // Stagger the flocks and their wing phases, with a slower glide at the crest.
    for(let i=0;i<4;i++){
      const x=wrap(190+i*214+t*(8+i*.8),856)-360;
      for(let j=0;j<3;j++){
        const a=x-j*12, b=24+i*7+5*sin(.42*t+i)+[0,-5,3][j];
        const dy=round(1.7*sin(6*t+i+j*.8)-.4);
        rect(a,b,3,1,"#243d57");line(a,b,a-3,b+dy,"#243d57");
        line(a+2,b,a+5,b+dy-1,"#243d57");rect(a-3,b+dy-1,2,1,"#fffde6");
      }
    }
  }
  function water(t,winter,p){
    for(let i=0;i<96;i++){
      const [a,b,z,q]=seeds[i];
      const x=a*W-origin+sin(t*.48+q*19)*4, y=111+b*72;
      ctx.globalAlpha=(.21+.14*sin(t*.9+a*133))*(.4+q*.6);
      rect(x,y,3+z*11,1,p.glint);
    }
    ctx.globalAlpha=1;
    // A few linked wavelets interrupt the distant reflected bands.
    for(let i=0;i<32;i++){
      const [a,b,z,q]=seeds[i+97], phase=t*.88+q*20;
      const x=-372+a*541+sin(phase)*5, y=113+b*68;
      ctx.globalAlpha=.13+.09*sin(phase);
      rect(x,y,5+z*13,1,p.glint);
      rect(x+4,y+1,7+z*16,1,p.lake[2]);
    }
    ctx.globalAlpha=1;
    if(!winter)return;
    for(let i=0;i<62;i++){
      const [a,b,z,q]=seeds[i];
      const x=wrap(a*(W+40)+t*(.9+q*.9+b),W+40)-origin-28;
      const y=round(113+b*68+.7*sin(t*1.3+q*10)), w=round(4+z*19*b);
      rect(x,y+2,w,1,"#172f4bc4");rect(x,y,w,2,"#739ccb");
      rect(x+1,y-1,w-2,2,"#bdddf1");rect(x+2,y-2,w*.46,1,"#f1ffff");
      rect(x-2,y+4,w*.7,1,"#bbecff4d");
    }
  }
  function beaconLight(t,winter){
    const sweep=t*.68+.2, axis=-cos(sweep), extent=axis*180;
    const endY=36+18*sin(sweep)+Math.abs(axis)*22;
    const f=ctx.createLinearGradient(0,35,extent,endY);
    f.addColorStop(0,winter?"#fff1c1c9":"#fff2bb72");f.addColorStop(1,"#fff1ba00");
    ctx.fillStyle=f;ctx.beginPath();
    ctx.moveTo(0,31);ctx.lineTo(extent,endY-16);ctx.lineTo(extent,endY+18);ctx.lineTo(0,38);ctx.fill();
    glow(0,34,21+9*Math.max(0,sin(sweep)),"#ffc46579");
  }
  function cottageLight(t,season){
    const winter=season==="winter";
    if(winter || season==="autumn") {
      // The base is exactly at the flue. Particles drift together as a
      // continuous plume, expanding and fading at both ends of their life.
      for(let j=0;j<14;j++){
        const u=wrap(t*.19+j/14,1), puff=1+u*5;
        const x=30-u*(17+3*sin(t*.78-5*u))+u*3*sin(t*.96+9*u);
        const y=76-u*32-1.6*u*sin(u*13+t);
        ctx.globalAlpha=Math.min(1,u*19)*(1-u)**1.35*(.52+.08*sin(4*t-12*u));
        rect(x-puff,y-2,2*puff+1,3+u,"#fff3dc");
        rect(x-puff*.62,y-3,1+puff,1,"#fff3dc");
      }
      ctx.globalAlpha=1;
    }
    if(winter)glow(0,34,8+7*(.5+.5*sin(.68*t+.2)),"#fff9bcee");
    for(let i=1;i<10;i++) rect(i,8+sin(t*3-i*.52),1,i>7?2:3,i>6?"#cf4443":"#ff6154");
  }
  function sailboat(t,p){
    // Sway is limited by the mooring line. Heave and roll follow the same
    // small swell, with a slower cross-wave to keep the motion irregular.
    const swell=1.24*t, cross=.73*t+.7;
    const x=-87+round(1.75*sin(.48*t)+.58*sin(cross));
    const wave=.83*sin(swell)+.25*sin(cross);
    const y=153+round(wave);
    const lean=round(1.02*cos(swell)+.39*sin(cross));
    const mast=x+1,tip=mast+lean,top=y-32;
    const plank=(l,r,h,color)=>rect(x+l,h,r-l,1,color);

    // Broken reflection and a contact shadow. A moored hull leaves no wake.
    for(let i=0;i<10;i++){
      const w=(12-i)*(1+.24*sin(i*3+swell));
      rect(x-w/2+sin(swell+i)*2,y+2+i*2,w,1,i<3?"#d2785177":"#fff4cb65");
    }
    plank(-15,16,y+1,p.lake[2]+"bd");
    // The line hangs from the outside piling to a cleat on the aft rail.
    const cleat=x-14, mid=round((-107+cleat)/2);
    line(-107,135,mid,y-9,"#6b4940");
    line(mid,y-9,cleat,y-6,"#6b4940");
    rect(-109,134,4,1,"#ecc387");
    rect(cleat-1,y-7,3,2,"#432b37");

    line(tip,top,mast,y-4,"#4c3235");
    rect(tip,top,7,2,p.roof[2]);
    rect(tip+5,top+1,2,2,"#db4e2c");
    for(let i=0;i<=21;i++){
      const ratio=i/21,h=top+3+i,a=mast+round(lean*(1-ratio));
      const main=round(13.5*ratio+1.5*sin(ratio*3.1)),stripe=ratio>.76;
      rect(a-1-main,h,main,1,stripe?"#ef7944":"#fff4d9");
      rect(a+2,h,round(10*ratio),1,stripe?"#b64f35":"#f6c88b");
    }
    for(let i=0;i<5;i++){
      const half=18-i;
      plank(-half,half,y-5+i,i===0?"#432b37":i<3?"#ffbd77":"#b35536");
    }
    plank(14,19,y-6,"#663237");
    plank(16,19,y-7,"#663237");
    plank(-10,-7,y-2,p.roof[0]);plank(8,11,y-2,p.roof[0]);
    plank(-12,12,y,"#5d3440");
    plank(-16,-10+wave*2,y,p.glint);plank(8,16-wave*2,y,p.glint);
    plank(-7+wave*2,5+wave*2,y+1,p.glint+"88");
  }
  function weather(t,season){
    const snow=season==="winter", pink=season==="spring";
    for(let i=0;i<(snow?355:58);i++){
      const [a,b,z,q]=seeds[i], speed=snow?9+z*13:8+z*6;
      const y=wrap(b*(H+10)+t*speed,H+10)-5;
      const x=wrap(a*W+t*(snow?-4:-9)+sin(q*22+t*.84)*(snow?4:9),W)-origin;
      if(!snow && y>143+18*z)continue;
      ctx.globalAlpha=.45+.5*z;
      if(snow) {
        const d=z>.86?2:1;
        rect(x,y,d,d,"#f7ffff");
      } else {
        const c=pink?"#ffb3cf":"#fd9b2f";
        rect(x,y,2,1,c);rect(x+sin(q*10+t*2.4)*1.5,y+1,2,1,pink?"#ffe4ec":"#e64a24");
      }
    }
    ctx.globalAlpha=1;
  }
  function compose(season,left,span,t,{sky,lake,coast,sheet}) {
    if (!scene) initMotion();
    const winter=season==="winter",summer=season==="summer",p=schemes[season];
    ctx.setTransform(1,0,0,1,origin,0);
    if(sheet) ctx.drawImage(sheet,0,0*H,W,H,-origin,0,W,H);
    else ctx.drawImage(sky,-origin,0);
    if(winter)northernLights(t,left,left+span);
    else if(summer)birds(t);
    else clouds(t,season==="autumn");
    if(sheet) ctx.drawImage(sheet,0,1*H,W,H,-origin,0,W,H);
    else ctx.drawImage(lake,-origin,0);
    water(t,winter,p);
    if(!summer)beaconLight(t,winter);
    if(sheet) ctx.drawImage(sheet,0,2*H,W,H,-origin,0,W,H);
    else ctx.drawImage(coast,-origin,0);
    cottageLight(t,season);
    if(!winter)sailboat(t,p);
    if(!summer)weather(t,season);
    return scene;
  }
  function drawFrame(canvas,season,thumbnail,t){
    const span=Math.min(openingWidth,Math.max(297,round(H*canvas.width/canvas.height)));
    const left=-round(span*(thumbnail ? .54 : .73)),start=origin+left;
    const g=canvas.getContext("2d",{alpha:false});
    if (!g) return;
    // Filter only when reducing the art. Enlarging nearest-neighbour keeps
    // the same hard pixel edges as the animated version on Home.
    g.imageSmoothingEnabled=thumbnail && canvas.height<H;
    if (g.imageSmoothingEnabled) g.imageSmoothingQuality="high";
    if (first?.season===season && t===0) {
      const phase=season==="winter" && (left&1) ? openingWidth : 0;
      g.drawImage(first.image,start-openingX+phase,0,span,H,0,0,canvas.width,canvas.height);
    } else {
      if (!cache.has(season)) cache.set(season,render(season));
      const layer=compose(season,left,span,t,cache.get(season));
      g.drawImage(layer,start,0,span,H,0,0,canvas.width,canvas.height);
    }
    if (!thumbnail && transition) {
      const f = Math.min(1, (t-transition.start)/.66);
      if(f>=1 || reduced.matches)transition=null;
      else {
        g.globalAlpha=1-f*f*(3-2*f);
        g.drawImage(transition.image,0,0,canvas.width,canvas.height);
        g.globalAlpha=1;
      }
    }
  }
  let activeCanvas,choice,transition,handle=0,last=0,visible=false,clock=0;
  const reduced=matchMedia("(prefers-reduced-motion: reduce)");
  // Windows can request reduced motion independently from the launcher.
  // Leave the rest of the interface static. An explicit play action is scoped
  // to the panorama, and survives WebView2 restarts on this machine.
  let optedIn=false;
  try { optedIn=localStorage.getItem("bh.harbor.motion")==="on"; } catch {}
  const paused=()=>reduced.matches && !optedIn;
  function setMotion(enabled) {
    if (typeof enabled!=="boolean" || optedIn===enabled) return;
    optedIn=enabled;
    // Keep the pre-WebView startup hint for older profiles. The committed
    // native setting takes precedence once the application has restored it.
    try { localStorage.setItem("bh.harbor.motion",optedIn?"on":"off"); } catch {}
    playback();
  }
  let replacement=null;
  // A custom background uses the browser image decoder. Stop the seasonal
  // drawing loop rather than running a hidden 60 Hz canvas behind the image.
  function replaceScene(background) {
    transition=null;
    replacement=background;
    resume();
  }
  function tick(now) {
    handle=0;
    if (replacement || !visible || (window.LauncherActivity?.hidden ?? document.hidden) || paused() || !activeCanvas?.isConnected) return;
    // The exact initial frame stays on screen while the animated layers decode.
    if (!cache.has(choice) && first?.season===choice) {
      const season=choice;
      prime(season).then(()=>{
        if (choice!==season || handle) return;
        if (!cache.has(season)) cache.set(season,render(season));
        playback();
      });
      return;
    }
    if (!last || now-last>=15) {
      if(last)clock+=Math.min(.1,(now-last)/1000);
      last=now;
      // The t=0 frame is already committed. Establish the clock without
      // painting the same bitmap again as the motion layers arrive.
      if (clock || transition || first?.season!==choice)
        drawFrame(activeCanvas,choice,false,clock);
    }
    handle=requestAnimationFrame(tick);
  }
  function playback() {
    cancelAnimationFrame(handle);
    handle=last=0;
    const play=document.getElementById("harborMotion");
    if (play) {
      play.hidden=!reduced.matches || !!replacement && !replacement.animated;
      play.setAttribute("aria-pressed", String(!paused()));
      play.onclick=()=>{
        setMotion(!optedIn);
        window.Classic?.customize({harborMotion:optedIn},true);
      };
    }
    if (replacement) return replacement.show(paused() || !!(window.LauncherActivity?.hidden ?? document.hidden));
    if (!activeCanvas?.isConnected) return;
    if(paused() && transition) {
      transition=null;
      drawFrame(activeCanvas,choice,false,clock);
    }
    if(visible && !(window.LauncherActivity?.hidden ?? document.hidden) && !paused())
      handle=requestAnimationFrame(tick);
  }
  const observation=typeof IntersectionObserver==="function" ? new IntersectionObserver(entries=>{
    for(const entry of entries) if(entry.target===activeCanvas)
      visible=entry.isIntersecting && entry.intersectionRect.width>0 && entry.intersectionRect.height>0;
    playback();
  }) : null;
  // A resumed WebView can retain the same element dimensions and send no
  // observer notification. Re-evaluate the viewport and renew the RAF then.
  function resume() {
    const rect=activeCanvas?.getBoundingClientRect();
    visible=!!rect && rect.width>0 && rect.height>0 && rect.bottom>0 && rect.top<innerHeight;
    playback();
  }
  if (window.LauncherActivity) window.addEventListener("bh-activity",resume);
  else document.addEventListener("visibilitychange",resume);
  document.addEventListener("resume",resume);
  window.addEventListener("pageshow",event=>{
    if (event.persisted || !observation) resume();
  });
  window.addEventListener("focus",resume);
  if (!observation) document.addEventListener("scroll",resume,true);
  reduced.addEventListener("change",resume);
  function restored() {
    if (activeCanvas?.isConnected) drawFrame(activeCanvas,choice,false,clock);
    resume();
  }
  function draw(canvas,season,thumbnail=false,resized=false){
    if (!Object.hasOwn(schemes,season))return;
    if (!thumbnail && openingSeason===season) { pendingScene=canvas; return false; }
    if(!thumbnail && resized)transition=null;
    if(!resized && !thumbnail && activeCanvas===canvas && choice!==season && !reduced.matches){
      const image=document.createElement("canvas");
      image.width=canvas.width; image.height=canvas.height;
      image.getContext("2d").drawImage(canvas,0,0);
      transition={image,start:clock};
    }
    drawFrame(canvas,season,thumbnail,thumbnail?0:clock);
    if(thumbnail)return;
    choice=season;
    if(activeCanvas!==canvas){
      activeCanvas?.removeEventListener("contextrestored",restored);
      observation?.disconnect();
      activeCanvas=canvas;
      activeCanvas.addEventListener("contextrestored",restored);
      if (observation) {
        // The first intersection reports visibility after layout. Avoid a
        // second forced layout in the same turn that resized the canvas.
        visible=false;
        observation.observe(canvas);
        playback();
      } else resume();
    }
  }

  function shore(canvas,season,initial=false) {
    if (openingSeason===season) { pendingShore=canvas; return; }
    const g=canvas.getContext("2d");
    if (!g) return;
    // The treetops are translucent and separated by clear pixels. Always
    // replace the previous shore, including its wider spring canopy.
    g.clearRect(0, 0, canvas.width, canvas.height);
    const sheet=cache.get(season)?.sheet;
    g.imageSmoothingEnabled=canvas.width<192 || canvas.height<92;
    if (g.imageSmoothingEnabled) g.imageSmoothingQuality="high";
    if (first?.season===season) g.drawImage(first.image,0,H,192,92,0,0,canvas.width,canvas.height);
    else if (sheet) g.drawImage(sheet,0,3*H,192,92,0,0,canvas.width,canvas.height);
    else g.drawImage(render(season,true),0,0,canvas.width,canvas.height);
    if(!initial && canvas.dataset.drawn && !reduced.matches)
      canvas.animate([{opacity:.3},{opacity:1}],{duration:420,easing:"ease-out"});
  }
  window.HarborArt = {draw, shore, prime, startup, opening, replaceScene, setMotion, get motion(){return optedIn;}};
})();
