"""Temporary Development + real bh_core ui_test for every skin IPC except
the optional network lookup of Steve/Alex. Other launcher IPC is mocked.
Python, Pillow, Playwright. Pass a Linux ui_test binary as argv[1].
"""
import base64
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw
from ui import expect, setup, snapshot, sync_playwright


def image(w, h, kind, cape=False):
    im = Image.new("RGBA", (w, h), "#166ebb" if not cape else "#e24523")
    paint = ImageDraw.Draw(im)
    if cape:
        paint.rectangle((w//8, h//5, w//4, h//2), "#ffba1f")
    else:
        paint.rectangle((w//8, h//8, w//4-1, h//4-1), "#86d9ff")
        paint.rectangle((w//2, 0, w-1, h//4-1), (0,0,0,0))
        for x in [9, 13]:
            paint.rectangle((w*x//64, h*11//64, w*(x+1)//64, h*12//64), "#12182a")
    out = io.BytesIO()
    im.save(out, format=kind)
    return out.getvalue()


def main(process):
    root = Path(json.loads(process.stdout.readline()))
    assert root.name == "BlockHarbor-4"
    def call(command, **args):
        process.stdin.write(json.dumps(dict(command=command, args=args))+"\n")
        process.stdin.flush()
        answer = json.loads(process.stdout.readline())
        assert "Ok" in answer, answer.get("Err")
        return answer["Ok"]
    call("preferences", nickname="TextureFox", memoryMb=2048)
    def status():
        return call("skins", op={"action":"status"})
    state=status()
    profile=root/"skins"/state["account"]
    assert not {"send", "receive", "consent"}.intersection(state) and not state["items"]
    skin_calls=[]
    def real_skin(op):
        if op["action"]=="standardSkins":
            return {"classic":None,"slim":None}
        skin_calls.append(op["action"])
        return call("skins", op=op)
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        print("Chromium",browser.version,flush=True)
        page, errors = setup(browser, classic=True)
        page.set_default_timeout(30000)
        q, ev, wait = page.locator, page.evaluate, page.wait_for_function
        wait("()=>!!model")
        page.expose_function("realSkin", real_skin)
        ev("""async()=>{
          mock.state.nickname="TextureFox";
          mock.skins=async op=>{
            const value=await realSkin(op);
            if(value?.items)window.outfit=value;
            return value;
          };
          window.colour=(red)=>{
            const c=document.querySelector("#characterPreview canvas");
            if(!c) return 0;
            const d=c.getContext("2d").getImageData(0,0,c.width,c.height).data;
            let n=0;
            for(let i=0;i<d.length;i+=4)
              if(d[i+3] && (red ? d[i] > 2*d[i+2] : d[i+2]>2*d[i])) n++;
            return n;
          };
          await update();show("skins");
        }""")
        expect(q("#pickCape")).to_be_enabled()
        expect(q("#skinShare, .outfit-share, #characterCard input[type=checkbox]")).to_have_count(0)
        def drop(selector, data, ext):
            q(selector).evaluate("""(el,[name,s])=>{
              const dt=new DataTransfer();
              dt.items.add(new File([Uint8Array.from(atob(s),x=>x.charCodeAt(0))],name));
              el.dispatchEvent(new DragEvent("drop",{dataTransfer:dt,bubbles:true,cancelable:true}));
            }""",["texture."+ext,base64.b64encode(data).decode()])
        skin=image(97,97,"PNG")
        cloak=image(66,51,"TGA",True)
        drop("#characterCard",skin,"png")
        wait("()=>outfit.active && colour(false)>150")
        expect(q("#skinClassic")).to_have_attribute("aria-pressed","true")
        snapshot(page,"d3-real-core-classic")
        q("#skinSlim").click()
        wait("()=>outfit.items?.[0]?.model==='slim' && colour(false)>150")
        expect(q("#skinSlim")).to_have_attribute("aria-pressed","true")
        drop("#pickCape",cloak,"TGA")
        wait("()=>outfit.cape && outfit.capeDetail")
        for _ in range(12):
            q("#characterPreview canvas").press("ArrowRight")
        wait("()=>colour(true)>300")
        print("classic/slim 97×97 PNG, 66×51 TGA, back pixels",ev("colour(true)"), flush=True)
        snapshot(page,"d3-real-core-cape")
        for _ in range(2):
            q("#skinSave").click()
            q("#skinName").fill("Blue")
            q("#skinConfirm").click()
            expect(q("#skinDialog")).not_to_be_visible()
        expect(q(".wardrobe-card")).to_have_count(2)
        ids=[record["id"] for record in status()["items"]]
        assert len(set(ids))==2
        for key in ids:
            assert (profile/(key+".bhsource")).read_bytes().endswith(skin)
            assert (profile/(key+".bhcoat-source")).read_bytes().endswith(cloak)
        ev("show('home')")
        call("restart")
        assert not {"send","receive","consent"}.intersection(status())
        ev("show('skins')")
        expect(q("#skinShare, .outfit-share")).to_have_count(0)
        expect(q(".wardrobe-card")).to_have_count(2)
        assert status()["cape"] and status()["active"] in ids
        wait("()=>outfit.cape && colour(false)>150")
        snapshot(page,"d3-real-core-reopened")
        assert not (profile/"room-outfit-v2").exists()
        snap=status()
        drop("#characterCard",image(92,47,"PNG"),"png")
        page.wait_for_timeout(350)
        assert status()==snap
        bmp=image(48,24,"BMP")
        drop("#characterCard",bmp,"bmp")
        wait("()=>outfit.items?.[0]?.legacy && colour(false)>150")
        expect(q("#skinSlim")).to_be_disabled()
        expect(q("#skinClassic")).to_have_attribute("aria-pressed","true")
        assert len(status()["items"])==3
        assert skin_calls.count("dropWear")==2 and skin_calls.count("setCape")==1 and "roomShare" not in skin_calls
        assert not errors,errors
        print("legacy BMP, rejected bad UV, two independent saved outfits, originals, no sharing switch, restart OK",flush=True)
        print("Skin calls",skin_calls,flush=True)
        page.close()

if __name__=="__main__":
    with subprocess.Popen([sys.argv[1]],stdin=subprocess.PIPE,stdout=subprocess.PIPE,encoding="utf-8") as process:
        try:
            main(process)
        finally:
            process.stdin.close()
