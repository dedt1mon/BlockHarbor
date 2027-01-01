"""Full window controls, rendering and mock IPC. This cannot simulate the Windows compositor."""
import io
import os
from pathlib import Path
from PIL import Image
from ui import setup,sync_playwright

BASELINE=os.getenv("D3_CAPTION_BASELINE")=="1"
CONTROLS=[('minimize','minimize'),('maximize','toggle_maximize'),('close','close')]
SCREENSHOTS=os.getenv('SCREENSHOTS')

def test(browser,scale,window_width):
    os.environ["SCALE_FACTOR"]=str(scale)
    page,errors=setup(browser,classic=True)
    page.set_viewport_size(dict(width=window_width,height=680))
    page.wait_for_function("()=>typeof model!=='undefined' && !!model")
    page.evaluate("""() => {
        window.hitCommands=[];
        const ipc=window.__TAURI_INTERNALS__,old=ipc.invoke;
        ipc.invoke=async (cmd,args)=>{
            if(cmd==='plugin:window|is_maximized')return !!window.full;
            if(cmd.startsWith('plugin:window|')){hitCommands.push(cmd);return;}
            return old(cmd,args);
        };
    }""")
    try:
        for full in [False,True]:
            page.evaluate("full=>{window.full=full;return windowMode()}",full)
            expected_width=44 if window_width>648 else 36
            inset=(2 if full else 4) if BASELINE else 0
            commands=[]
            page.evaluate("()=>hitCommands.length=0")
            assert page.evaluate("""()=>{
                const bar=document.getElementById("windowBar");
                return document.elementFromPoint(26,8)===bar && bar.hasAttribute("data-tauri-drag-region")
                    && !bar.querySelector('.window-controls [data-tauri-drag-region]')
                    && bar.querySelectorAll('button[data-native-window]').length===3;
            }""")
            for i,(name,event) in enumerate(CONTROLS):
                btn=page.locator('[data-native-window="'+name+'"]')
                assert btn.count()==1
                r=btn.bounding_box()
                assert r==dict(x=window_width-(3-i)*expected_width,y=inset,width=expected_width,height=36-2*inset),r
                x=r["x"]+expected_width/2
                # Every row, including the very first and last. No drag target or
                # other command may capture an in-bounds CSS pixel of this button.
                assert btn.evaluate("""(b,inset)=>{
                  const rect=b.getBoundingClientRect();
                  for (let y=0;y<36;y++) {
                    const target=y>=inset && y<36-inset;
                    for (const x of [rect.x,rect.x+rect.width/2,rect.right-1]) {
                        if ((document.elementFromPoint(x,y)===b)!==target) return false;
                    }
                  }
                  return document.elementFromPoint(rect.x+4,36)!==b;
                }""",inset),(name,scale,full)
                # Only one action per click, never one extra above/below it.
                for dx,y in [(0,0),(-expected_width/2,0),(expected_width/2-1,35),(0,18),(0,35),(0,36)]:
                    await_click=inset<=y<36-inset
                    page.mouse.click(x+dx,y)
                    if await_click:commands.append('plugin:window|'+event)
                    assert page.evaluate("()=>hitCommands")==commands,(name,scale,full,dx,y)
                page.mouse.move(x,18)
                if BASELINE:page.wait_for_timeout(190)
                assert btn.evaluate("b=>b.matches(':hover')")
                assert page.locator("[data-native-window]:hover").count()==1
                if name=='close':
                    assert btn.evaluate('b=>getComputedStyle(b).backgroundColor')=='rgb(196, 43, 50)'
                # Inspect the actual rendered pixels, including the bottom divider.
                # Screenshots are emitted directly by Chromium without editing.
                png=page.screenshot(clip=dict(x=0,y=0,width=window_width,height=52))
                im=Image.open(io.BytesIO(png)).convert("RGB")
                column=[im.getpixel((round((r["x"]+6)*scale),y)) for y in range(round(36*scale))]
                if not BASELINE:
                    assert len(set(column))==1,(name,scale,full,set(column))
                    if name=="close":assert column[0]==(196,43,50)
                    else:assert column[0]!=im.getpixel((round(window_width*scale/2),3))
                else:
                    assert column[0]!=column[len(column)//2]
                if SCREENSHOTS and window_width>648:
                    path=Path(SCREENSHOTS)
                    path.mkdir(parents=True,exist_ok=True)
                    label="d3" if BASELINE else "d4"
                    mode="max" if full else "normal"
                    (path/f"{label}-caption-{name}-{mode}-{int(scale*100)}.png").write_bytes(png)
                for key in ["Enter","Space"]:
                    btn.press(key)
                    commands.append("plugin:window|"+event)
                    assert page.evaluate("()=>hitCommands")==commands
            print("PASS", "D3" if BASELINE else "D4",window_width,scale,"max" if full else "normal",36-2*inset,"px,",len(commands),"IPC")
        assert not errors,errors
    finally:
        page.close()

with sync_playwright() as pw,pw.chromium.launch(executable_path=os.environ.get("CHROMIUM")) as browser:
    for scale in [1,1.25,1.5]:
        test(browser,scale,1362)
    test(browser,1,620)
