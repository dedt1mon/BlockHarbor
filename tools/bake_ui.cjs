// Compile the static layers and the t=0 projection of the same animation.
// Run after changing harbor-art.js. The PNG encoder is a build-only dependency.
// npm install --no-save playwright sharp && node tools/bake_ui.cjs
// CHROMIUM may point to a local Chromium executable.
const sharp = require("sharp");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = path.join(__dirname, "..", "desktop", "ui");
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM,headless:true});
  try {
    const page = await browser.newPage();
    const source = fs.readFileSync(path.join(root,"harbor-art.js"),"utf8");
    await page.addScriptTag({content:source.replace("window.HarborArt =", "window.bake = render; window.compose = compose; window.cropWidth = openingWidth; window.cropX = openingX; window.HarborArt =")});
    for (const season of ["winter","spring","summer","autumn"]) {
      const {layers,opening} = await page.evaluate(async key => {
        const {sky,lake,coast} = window.bake(key);
        const side = window.bake(key,true);
        const sheet = document.createElement("canvas");
        sheet.width = sky.width;
        sheet.height = 3*sky.height + side.height;
        const g = sheet.getContext("2d");
        [sky,lake,coast,side].forEach((layer,i)=>g.drawImage(layer,0,i*sky.height));
        // Composite from the PNG that will actually ship so partial alpha and
        // colour rounding follow exactly the same path as the animated scene.
        const picture=new Image();
        picture.src=sheet.toDataURL("image/png");
        await picture.decode();
        const frame=document.createElement("canvas");
        const phases=key==="winter" ? 2 : 1;
        frame.width=window.cropWidth*phases;
        frame.height=sky.height+side.height;
        const out=frame.getContext("2d");
        out.drawImage(picture,0,3*sky.height,side.width,side.height,0,sky.height,side.width,side.height);
        for(let i=0;i<phases;i++) {
          // Aurora stripes are drawn in steps of two from the crop's left edge.
          const source=window.compose(key,-900+i,sky.width,0,{sheet:picture});
          out.drawImage(source,window.cropX,0,window.cropWidth,sky.height,
            i*window.cropWidth,0,window.cropWidth,sky.height);
        }
        return {layers:picture.src.split(",")[1],opening:frame.toDataURL("image/png").split(",")[1]};
      },season);
      fs.writeFileSync(path.join(root,"harbor-"+season+".png"), Buffer.from(layers,"base64"));
      await sharp(Buffer.from(opening,"base64")).png({compressionLevel:9,adaptiveFiltering:true})
        .toFile(path.join(root,"opening-harbor-"+season+".png"));
    }
  } finally { await browser.close(); }
})().catch(err=>{ console.error(err); process.exitCode = 1; });
