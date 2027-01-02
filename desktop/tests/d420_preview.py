"""Profile viewport regression. Real renderer in Chromium with local synthetic IPC.
Set BH_UI_DIR to switch between source and packed UI. --baseline records the
older controls fill. No user skins, game assets or network calls are needed.
"""
import hashlib
import json
import os
import sys
from pathlib import Path
from ui import expect, setup, sync_playwright

base = "--baseline" in sys.argv
folder = Path(os.environ["SCREENSHOTS"]) if os.getenv("SCREENSHOTS") else None
if folder:
    folder.mkdir(exist_ok=True, parents=True)

fixture = """async () => {
    mock.state.nickname = "HarborFox";
    function texture(cape,alt=false) {
        const c = document.createElement('canvas'), g = c.getContext("2d");
        c.width=64; c.height=cape ? 32 : 64;
        function rect(x,y,w,h,color) {g.fillStyle=color;g.fillRect(x,y,w,h)}
        if (cape) {
            rect(0,0,64,32,alt?'#107f76':'#b61761');
            rect(3,3,6,2,'#ffd688');rect(3,5,2,7,'#ffd688');
        } else {
            rect(0,0,32,16,'#4e3651');rect(8,9,8,7,'#ecad84');
            rect(8,8,2,3,'#4e3651');rect(14,8,2,3,'#4e3651');
            rect(10,11,1,2,'#243253');rect(13,11,1,2,'#243253');
            rect(11,14,2,1,'#a95156');rect(40,8,8,2,'#26c8dc');
            rect(16,16,40,16,'#1c5497');rect(32,48,16,16,'#1c5497');
            rect(0,16,16,16,'#324463');rect(16,48,16,16,'#324463');
            rect(20,22,8,2,alt?'#ffa127':'#75cee1');rect(22,22,4,8,'#75cee1');
            rect(44,29,4,3,'#ecad84');rect(36,61,4,3,'#ecad84');
            rect(4,30,4,2,'#178595');rect(20,62,4,2,'#178595');
        }
        return c.toDataURL().split(",")[1];
    }
    const png=texture(false), cape=texture(true), altCape=texture(true,true);
    window.testOutfit={name:'HarborFox',account:'demo',active:'a0',wearModel:true,cape,renderAvailable:true,
        items:Array.from({length:14},(_,i)=>({id:'a'+i,name:'Образ '+(i+1),model:'classic',png:i===1?texture(false,true):png}))};
    mock.skins=async op=>{
        if (op.action==='wearModel') testOutfit.items[0].model=op.model;
        if (op.action==='select') testOutfit.active=op.id;
        if (op.action==='pickCape') testOutfit.cape=testOutfit.cape===cape?altCape:cape;
        return structuredClone(testOutfit);
    };
    window.writes=0;
    const api=CanvasRenderingContext2D.prototype, draw=api.putImageData;
    api.putImageData=function(...args){
        if(this.canvas.matches('.skin-model'))++writes;
        return draw.apply(this,args);
    };
    await update(); show('skins');
}"""

def exercise(browser, ratio):
    os.environ["SCALE_FACTOR"]=str(ratio)
    page, errors=setup(browser,classic=True)
    page.set_default_timeout(30000)
    ev, wait, q=page.evaluate, page.wait_for_function, page.locator
    page.emulate_media(reduced_motion="no-preference")
    page.set_viewport_size(dict(width=1362,height=842))
    wait("()=>!!model")
    ev(fixture)
    wait("()=>writes>0")
    canvas=q("#characterPreview canvas.skin-model")
    expect(canvas).to_be_visible()
    walk, layer=q("#skinWalk"), q("#skinLayer")
    def digest():
        return hashlib.sha256(canvas.evaluate("c=>c.toDataURL()").encode()).hexdigest()
    def settle():
        page.wait_for_timeout(240)
    settle()
    result={"dpr":ratio,"layouts":[]}
    def inspect(w,h,season):
        page.set_viewport_size(dict(width=w,height=h))
        ev("""key=>AppearanceColors.apply(key==='custom'
          ?{...harborPresets.winter.input,detailColors:{sceneBackground:'#2e2634',sceneButton:'#384060'}}
          :harborPresets[key].input)""",season)
        settle()
        info=ev("""()=>{
          const get=s=>document.querySelector(s), box=s=>get(s).getBoundingClientRect();
          const c=box('#characterPreview canvas'), ctr=box('.skin-controls');
          const stage=box('#skinStage'), a=box('#skinWalk'), b=box('#skinLayer');
          const hit=r=>document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
          const skin=get('#characterPreview canvas'), styles=getComputedStyle(get('.skin-controls'));
          const gallery=get('.wardrobe-scroll');
          const y=box('.wardrobe-heading').y;
          gallery.scrollTop=gallery.scrollHeight;
          const scroll=gallery.scrollTop, sticky=y===box('.wardrobe-heading').y;
          gallery.scrollTop=0;
          return {fill:styles.backgroundColor, image:styles.backgroundImage,
            scene:getComputedStyle(get('#skinStage')).backgroundColor,
            flush:Math.abs(c.bottom-ctr.top)<.05 && Math.abs(ctr.bottom-stage.bottom+1)<.05,
            hit:hit(c)===skin && hit(a)?.closest('button')===get('#skinWalk') &&
              hit(b)?.closest('button')===get('#skinLayer') && a.right<=b.left && a.top>=c.bottom,
            count:document.querySelectorAll('#skinStage canvas').length,scroll,sticky,
            buttons:[a.x,a.y,a.width,a.height,b.x,b.y,b.width,b.height],raster:[skin.width,skin.height]};
        }""")
        assert info["hit"] and info["flush"] and info["count"]==1,info
        assert info["scroll"]>0 and info["sticky"],info
        assert info["image"]=="none"
        if not base:
            assert info["fill"]=="rgba(0, 0, 0, 0)",info
        result["layouts"].append(dict(w=w,h=h,season=season,**info))
        if folder and (ratio==1 or w==680):
            page.screenshot(path=folder/f"profile-{season}-{ratio}.png")
    inspect(1362,842,"winter")
    expect(walk).to_have_attribute("aria-pressed","false")
    expect(layer).to_have_attribute("aria-pressed","true")
    initial=digest()
    session=page.context.new_cdp_session(page)
    session.send("Performance.enable")
    def metrics():
        return {m['name']:m['value'] for m in session.send('Performance.getMetrics')['metrics']}
    def period():
        start=ev("writes")
        m=metrics()
        page.wait_for_timeout(1400)
        n=metrics()
        return dict(writes=ev("writes")-start,wall_ms=round(1000*(n["Timestamp"]-m["Timestamp"])),
                    script_ms=round(1000*(n["ScriptDuration"]-m["ScriptDuration"]),2))
    result["idle"]=period()
    assert result["idle"]["writes"]==0 and digest()==initial,result
    original=canvas.get_attribute("aria-valuenow")
    layer.click()
    expect(layer).to_have_attribute("aria-pressed","false")
    settle()
    assert initial!=digest()
    layer.click()
    settle()
    assert digest()==initial
    walk.hover()
    walk.click()
    expect(walk).to_have_attribute("aria-pressed","true")
    result["walking"]=period()
    assert result["walking"]["writes"]>0
    walk.click()
    settle()
    assert digest()==initial and canvas.get_attribute("aria-valuenow")==original
    bounds=canvas.bounding_box()
    x,y=bounds["x"]+bounds["width"]*.28, bounds["y"]+bounds["height"]*.45
    page.mouse.move(x,y)
    page.mouse.down()
    page.mouse.move(x+116,y,steps=6)
    page.mouse.up()
    settle()
    angle=canvas.get_attribute("aria-valuenow")
    assert angle not in (original,None)
    back=digest()
    assert back!=initial
    if folder:
        page.screenshot(path=folder/f"profile-cape-{ratio}.png")
    writes=ev("writes")
    page.mouse.move(70,50)
    page.wait_for_timeout(450)
    assert ev("writes")==writes and digest()==back
    for changed in (True,False):
        q('#pickCape').click()
        settle()
        assert (digest()!=back)==changed and canvas.get_attribute("aria-valuenow")==angle
    canvas.press("Home")
    settle()
    assert digest()==initial
    canvas.hover()
    page.mouse.wheel(0,-95)
    settle()
    assert digest()!=initial
    canvas.press("Home")
    settle()
    assert digest()==initial
    for item in ("a1","a0"):
        q(f'button[data-skin="{item}"]').click()
        settle()
        assert (digest()!=initial)==(item=="a1")
    result["controls"]="walk/layer, drag/release, cape, Home, zoom, skin"
    q("#skinSlim").click()
    wait("()=>testOutfit.items[0].model==='slim'")
    settle()
    assert digest()!=initial
    q("#skinClassic").click()
    wait("()=>testOutfit.items[0].model==='classic'")
    settle()
    assert digest()==initial
    for w,h,season in [(1024,680,"spring"),(854,480,"autumn"),(680,440,"summer"),(1362,842,"custom")]:
        inspect(w,h,season)
        yaw=canvas.get_attribute("aria-valuenow")
        for button in (walk,layer):
            button.click()
            button.click()
        settle()
        assert canvas.get_attribute("aria-valuenow")==yaw
        expect(walk).to_have_attribute("aria-pressed","false")
        expect(layer).to_have_attribute("aria-pressed","true")
    for _ in range(3):
        ev("show('home');show('skins')")
        expect(canvas).to_be_visible()
        settle()
        expect(canvas).to_have_count(1)
    result["returned"]=period()
    assert result["returned"]["writes"]==0
    assert not errors,errors
    print(json.dumps(result,ensure_ascii=False),flush=True)
    page.close()

if __name__=="__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as b:
        print(json.dumps({"browser":b.version,"baseline":base}),flush=True)
        for scale in [1,1.25,1.5]:
            exercise(b,scale)

