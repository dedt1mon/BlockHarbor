"""Refresh the wizard strips directly from the launcher's own canvas.
Only needed when changing the art. The normal Windows build uses committed BMPs.
Install Playwright + Chromium or provide CHROMIUM to regenerate the four strips.
"""
from pathlib import Path
import base64
import os
from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent.resolve()
SCENE = HERE.parents[1] / "desktop/ui/harbor-art.js"
SCENES = ("winter", "spring", "summer", "autumn")
RENDER = """
(season) => {
  const c=document.createElement("canvas");
  c.width=1080; c.height=184;
  HarborArt.draw(c,season);
  const g=c.getContext("2d");
  // Standard uncompressed 24-bit BGR. Width is a multiple of four.
  const pixels=g.getImageData(0,0,c.width,c.height).data;
  const raw=new Uint8Array(54+c.width*c.height*3), view=new DataView(raw.buffer);
  raw[0]=66;raw[1]=77;
  for(const [key,val] of [[2,raw.length],[10,54],[14,40],[18,c.width],[22,c.height],[34,raw.length-54]])
    view.setUint32(key,val,true);
  view.setUint16(26,1,true);view.setUint16(28,24,true);
  let at=54;
  for(let y=c.height-1;y>=0;y--)for(let x=0;x<c.width;x++){
    const i=4*(x+y*c.width);
    raw[at++]=pixels[i+2];raw[at++]=pixels[i+1];raw[at++]=pixels[i];
  }
  let bytes="";
  for(let j=0;j<raw.length;j+=8192)bytes+=String.fromCharCode(...raw.subarray(j,j+8192));
  return btoa(bytes);
}
"""


def main():
    directory = HERE / "panoramas"
    directory.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), headless=True)
        for season in SCENES:
            page = browser.new_page(reduced_motion="reduce")
            page.add_script_tag(path=str(SCENE))
            data = page.evaluate(RENDER, season)
            (directory / f"{season}.bmp").write_bytes(base64.b64decode(data))
            page.close()
        browser.close()


if __name__ == "__main__":
    main()
