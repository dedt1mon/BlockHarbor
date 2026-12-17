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
  const W = 1200, H = 184, origin = 900;
  const cache = new Map();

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
    function box(x, y, w, h, color) {
      g.fillStyle = color;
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
      tree(166,87,season==="winter"?66:41,0);
      fir(189,90,50);
      for (let i=0;i<14;i++) box(n(192),n(60)+16,1,1,p.glint+"aa");
      sparkle(65,31,p.glint); sparkle(122,45,p.glint);
      return image;
    }
    const horizon=110, orbX=-99, orbY=winter?36:season==="autumn"?55:41;
    gradient(0,horizon,p.sky);
    if (winter) {
      // A pair of auroral curtains behind a starry sky.
      for(let x=-origin;x<W-origin;x++) {
        const base=34+14*Math.sin(x/53)+8*Math.sin(x/29+.3);
        const fill=g.createLinearGradient(0,base-38,0,base+6);
        fill.addColorStop(0,"#68fad000"); fill.addColorStop(.85,"#62ffd9");
        fill.addColorStop(1,"#6afad400");
        g.globalAlpha=(.32+.17*Math.sin(x/68)+random()*.07);
        box(x,base-38,1,44,fill);
      }
      g.globalAlpha=1;
      for(let i=0;i<390;i++){
        const x=n(W)-origin, y=n(84);
        if(i%24===0) sparkle(x,y,"#efffff");
        else box(x,y,1,1,pick(["#b7f2ff","#c4dcff87","#d2f2ff90"]));
      }
    }
    light(orbX,orbY,64,p.sun+(winter?"52":"88"));
    const radius = winter ? 13 : summer ? 15 : 19;
    if(winter) {
      // Subtract the second disc before painting so the sky shows through.
      for(let dy=-radius;dy<=radius;dy++) for(let dx=-radius;dx<=radius;dx++) {
        if (dx*dx + dy*dy <= radius*radius && (dx-6)**2 + (dy+5)**2 > 12**2)
          box(orbX+dx,orbY+dy,1,1,p.sun);
      }
      sparkle(orbX+5,orbY-3,p.sun);
    } else {
      oval(orbX,orbY,radius,radius,p.sun);
      for(let k=0;k<30;k++) {
        const x=n(W)-origin, y=12+n(55), w=12+n(54);
        if (Math.abs(x-orbX)<38 && y<orbY+6) continue;
        const c=summer?"#fffde7":"#ffe5c9";
        box(x-w,y,w*2,2,c+"77");
        for(let i=0;i<6;i++){
          const dx=n(w)-w/2,h=Math.max(2,Math.round((1-Math.abs(dx)/w)*n(summer?17:8)));
          box(x+dx,y-h,w*.46,h,c+"99");
          box(x+dx-4,y-h*.52,w*.6,h*.52,c+"a6");
        }
      }
      for(const [x,y] of [[-155,40],[-144,36],[-138,45],[67,24],[77,28]]) {
        box(x,y,2,1,p.mountain[3]);box(x-2,y-1,2,1,p.mountain[3]);box(x+2,y-1,3,1,p.mountain[3]);
      }
    }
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
    g.globalAlpha=.34;
    for(let y=horizon;y<H;y++)
      g.drawImage(image,0,2*horizon-y-1,W,1,-origin+n(7)-3,y,W,1);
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
    if (winter) for(let i=0;i<80;i++) {
      const x=n(W)-origin, y=horizon+3+n(68), w=3+n(18);
      box(x,y,w,2,p.ground[0]);box(x+2,y-1,w-3,1,p.snow);
    }
    // Main rocky headland. The stepped coast is unchanged across seasons.
    seed=9931;
    function bank(left,right,y,rise) {
      for(let x=left;x<right;x+=5) {
        const slope=Math.min(1,(x-left)/61);
        const top=Math.floor(y-rise*slope+Math.cos(x/22)*3+n(3));
        const foot=Math.floor(y+7+Math.sin(x/34)*5+n(4));
        box(x,foot,6,2+n(3),p.lake[2]);
        box(x,foot+3,6,n(9),p.lake[2]+"78");
        box(x,top,5,foot-top,p.rock[0]);
        box(x,top,4,Math.max(2,foot-top-n(6)),p.rock[1]);
        box(x,top,2,Math.max(2,foot-top-n(9)),p.rock[2]);
        box(x,top-1,5,4+n(4),p.ground[0]);
        box(x,top-2,5,4,p.ground[1]);box(x,top-2,5,1,p.ground[2]);
        if(n(2)) box(x,foot+2,4+n(9),1,p.glint+"82");
      }
    }
    bank(-94,300,130,19);
    for (let i=0;i<28;i++) fir(10+n(230),116+n(5),23+n(41));
    fir(-40,115,47); fir(-54,120,31); fir(-25,115,33);
    tree(94,115,62,1); tree(135,121,53,0);
    function windowLight(x,y,w,h) {
      box(x-1,y-1,w+2,h+2,"#392537");
      box(x,y,w,h,summer?"#7cbabc":"#ffab43");
      box(x,y,w-1,h-2,summer?"#bce1d7":"#ffdb76");
      if(!summer) light(x+w/2,y+h/2,w+5,"#ff9e3c96");
      box(x+w/2,y,1,h,"#693632"); box(x,y+h*.45,w,1,"#753930");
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
        box(-4,y,4,7,trim); box(-3,y+1,2,5,"#ffbf5e");
      }
      box(-15,109,31,5,trim); box(-14,109,24,2,shade);
      box(-11,47,23,3,trim); box(-15,44,31,3,trim);
      box(-15,39,31,1,trim);
      for(let i=-15;i<=15;i+=5) box(i,39,1,6,trim);
      if(!summer) {
        const beam=g.createLinearGradient(-144,0,0,0);
        beam.addColorStop(0,"#ffeb9a00"); beam.addColorStop(1,winter?"#fff1b98a":"#fff1b951");
        g.fillStyle=beam;g.beginPath();g.moveTo(-144,59);g.lineTo(0,32);g.lineTo(0,37);g.lineTo(-144,94);g.fill();
      }
      box(-9,26,19,18,trim); box(-7,28,15,13,"#ff9940");
      box(-6,28,10,12,"#ffe479");
      for(const i of [-4,4]) box(i,27,1,15,"#904533");
      box(-2,28,5,11,"#fffed4");box(-11,40,23,3,trim);
      box(-12,24,25,3,trim);
      for(let i=0;i<6;i++){
        box(-11+2*i,23-i*2,23-4*i,2,"#9d3540");
        box(-11+2*i,23-i*2,13-2*i,2,winter?"#dfecff":"#ff7442");
      }
      box(0,7,1,8,trim); box(1,8,7,3,"#f35836");
      light(0,34,summer?9:21,"#ffbb3dbd"); light(-1,34,9,"#fff6b6e6");
    }
    beacon();
    function cottage(x,y) {
      const c=p.roof;
      box(x-24,y-24,50,24,"#542f2b");
      for(let i=0;i<7;i++)box(x-24,y-i*3-3,49,2,i%2?"#a75731":"#8d452a");
      box(x+3,y-25,23,25,"#57313a");
      box(x-14,y-44,6,18,p.rock[0]); box(x-15,y-45,8,3,p.rock[2]);
      for(let j=0;j<5;j++){
        const yy=y-48-j*5;
        box(x-14-j*2,yy,4+j*2,5,"#fff4ec5c");
      }
      for(let i=0;i<18;i++){
        box(x-28+i*.74,y-21-i,58-i*1.5,2,c[0]);
        box(x-28+i*.74,y-23-i,30,2,winter?p.ground[1]:c[1]);
        box(x-28+i*.74,y-23-i,2,1,winter?p.ground[2]:c[2]);
        if(i%3===0)box(x-26+i*.74,y-22-i,26,1,winter?p.ground[2]:c[2]);
        box(x+1+i*.74,y-23-i,3,3,winter?p.ground[2]:c[2]);
        box(x+27-i*.74,y-23-i,3,3,winter?p.ground[1]:c[1]);
      }
      box(x-29,y-22,33,2,"#392633");
      box(x-28,y-23,32,2,winter?"#f3f6ff":c[2]);
      windowLight(x-20,y-15,7,9); windowLight(x-8,y-15,7,9);
      windowLight(x+11,y-28,6,7);
      box(x+8,y-16,12,16,"#34222d");box(x+10,y-15,8,14,"#a4502c");
      windowLight(x+11,y-14,6,6);box(x+17,y-6,1,2,"#f9d073");
      box(x+6,y-2,16,3,p.rock[1]);box(x+6,y-2,16,1,p.ground[2]);
    }
    cottage(41,124);
    tree(-52,125,season==="winter"?51:36,0);
    tree(86,130,winter?74:51,0);
    tree(119,133,41,1);
    for (let x=-75;x<180;x+=2+n(4)) {
      const y=125+Math.sin(x/9)*2+n(6);
      box(x,y,5+n(4),3,p.ground[0]);box(x,y-1,4+n(4),2,p.ground[1]);
      if (!winter && n(3)===0) {
        box(x+1,y-4,1,4,p.spruce[1]);box(x,y-5,3,2,pick(["#fff8cd","#ff8798","#ffc534"]));
      }
    }
    for(const x of [-107,-68,-33,27,53]) reflection(x,142,8,36,summer?p.glint:"#ffb053");
    // Timber jetty with lanterns, pilings and a moored rowboat.
    for(let x=-110;x<18;x+=5){
      box(x,135,5,5,"#59363a");box(x,134,4,4,"#aa6242");
      box(x,134,5,2,winter?p.ground[1]:"#e6a86b");
    }
    for(let x=-107;x<11;x+=19){
      box(x-2,130,4,18+n(4),"#432c33");box(x-2,130,2,14,"#976346");
      box(x-2,130,4,2,p.ground[2]);
      if((x+107)%38===0) {
        box(x-1,121,2,11,"#543133");box(x-3,117,6,7,"#442333");
        box(x-2,118,4,5,"#ffbd3b");box(x-1,118,2,4,"#fff5be");
        box(x-4,116,8,2,winter?p.snow:"#962f2a");light(x,121,11,"#ffb438b2");
      }
    }
    box(-80,151,28,1,p.lake[2]);box(-78,150,24,4,"#392537");box(-80,148,28,3,"#ab4c2b");
    box(-83,146,33,2,"#5f3332");box(-76,146,23,1,"#edac78");
    if(!winter) {
      box(-68,122,1,25,p.rock[0]);
      for(let i=1;i<=19;i++){
        box(-67,123+i,Math.floor(i*.64),1,i>13?"#f58f52":"#fff2cb");
        box(-70-Math.floor(i*.36),123+i,Math.floor(i*.36),1,"#ffdd96");
      }
    } else box(-79,145,25,2,p.ground[1]);
    // A close wooded bank frames the picture at the edge of the crop.
    bank(73,300,178,26);
    for(let x=132;x<280;x+=27) fir(x,168,73+n(60));
    tree(155,167,79,1);tree(119,177,49,2);
    fir(105,182,39);fir(190,183,91);
    if(winter) for(let i=0;i<260;i++)box(n(W)-origin,n(H),1+n(2),1,pick(["#ffffffbf","#bebff799"]));
    return image;
  }
  function draw(canvas, season, thumbnail = false) {
    if (!Object.hasOwn(schemes, season)) return;
    // Reuse the flat panorama on resize and between views. Four seasons take < 4 MiB.
    if(!cache.has(season)) cache.set(season, render(season));
    const g=canvas.getContext("2d");
    if (!g) return;
    const span = thumbnail ? 315 : Math.min(1080, Math.max(297, Math.round(H * canvas.width / canvas.height)));
    const start=origin-Math.round(span*(thumbnail ? .54 : .73));
    g.imageSmoothingEnabled=thumbnail;
    g.drawImage(cache.get(season),start,0,span,H,0,0,canvas.width,canvas.height);
  }
  function shore(canvas,season) {
    const g=canvas.getContext("2d");
    if (!g) return;
    // The treetops are translucent and separated by clear pixels. Always
    // replace the previous shore, including its wider spring canopy.
    g.clearRect(0, 0, canvas.width, canvas.height);
    g.drawImage(render(season,true),0,0);
  }
  window.HarborArt = {draw, shore};
})();
