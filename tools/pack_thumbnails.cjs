// Optional packaging of Modrinth's raster thumbnails for the offline UI.
// No renderer or codec needs to be installed on the player's PC.
// Pass the same local build cache directory as build_addon_preview.py.
const fs = require("node:fs");
const path = require("node:path");
const { execFile } = require("node:child_process");
const run = require("node:util").promisify(execFile);
const cache = path.resolve(process.argv[2]);
const input = path.join(cache,"images");
const output = path.join(cache,"small");
fs.mkdirSync(output,{recursive:true});
const entries = fs.readdirSync(input).filter(id=>/^[a-f0-9]{64}$/.test(id));
let compiled=0, failed=0;
async function worker() {
  while (entries.length) {
    const id = entries.pop();
    const src = path.join(input,id), out = path.join(output,id);
    if (fs.existsSync(out) && fs.statSync(out).mtimeMs >= fs.statSync(src).mtimeMs) continue;
    const size = fs.statSync(src).size;
    if (size>2097152 || size<24) continue;
    const data = fs.readFileSync(src);
    const type = data.subarray(0,4).toString("hex");
    const codec = type === "89504e47" ? "png" :
       type === "52494646" && data.subarray(8,12).toString() === "WEBP" ? "webp" :
       type === "47494638" ? "gif" : type.startsWith("ffd8ff") ? "jpeg" : null;
    if (!codec) continue;
    try {
      const {stdout: bytes} = await run("magick",[
        "-limit","thread","1","-limit","memory","128MiB","-limit","map","0",
        "-limit","disk","0","-limit","width","3072","-limit","height","3072",
        codec+":"+src+"[0]","-thumbnail","64x64>","-strip","-quality","82","webp:-"
      ],{encoding:"buffer",timeout:5000,maxBuffer:24576});
      if (bytes.length<24 || bytes.subarray(8,12).toString()!=="WEBP") throw Error("not WebP");
      fs.writeFileSync(out,bytes);
      compiled++;
    } catch { failed++; }
  }
}
Promise.all(Array.from({length:4},worker)).then(()=>console.log({compiled,failed}));

