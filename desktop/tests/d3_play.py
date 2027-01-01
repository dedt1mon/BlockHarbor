"""Chromium with disposable profiles and injected Rust progress events."""
from ui import setup, expect, sync_playwright, snapshot
from r402_bulk import SETTLE
import os

PREPARE="""async () => {
    mock.state.profiles=Array.from({length:4},(_,i)=>({id:String(i+1),
        name:i?'Example '+i:'KingdomWars',version:'26.1.2',loader:'neoforge',
        installed:true, favorite:false}));
    Object.assign(mock.state,{active:'1',home:'1',nickname:'Harbor_Fox'});
    await update();
    window.stageGame=(changes={})=>{
        job ??= {id:"1",kind:"launch"};
        renderProgress({id:"1",kind:"launch",playing:true,running:false,pid:111,success:true,...changes});
    };
    show("builds");
}"""
METRICS="""()=>{
    const box=e=>e.getBoundingClientRect(), rows=[...document.querySelectorAll("#library .build-row")];
    return rows.map(row=>{
        const controls=[...row.querySelectorAll(".settings,.share,.play")];
        const button=controls.at(-1);
        const range=new Range();range.selectNodeContents(button.querySelector(".play-label") || button.querySelector("span:last-child"));
        return {widths:controls.map(n=>box(n).width), heights:controls.map(n=>box(n).height),
            top:controls.map(n=>box(n).top-box(row).top),label:button.textContent,
            overflow:[row,...controls].some(n=>n.scrollWidth>n.clientWidth+1),
            rowHeight:box(row).height,lines:new Set([...range.getClientRects()].filter(x=>x.width && x.height).map(x=>Math.round(x.top+x.height/2))).size};
    });
}"""
def exercise(browser):
    p,errors=setup(browser,classic=True)
    q,ev=p.locator,p.evaluate
    p.set_viewport_size(dict(width=1362,height=842))
    expect(q("#classicWelcome")).to_be_visible()
    ev(PREPARE)
    ev('()=>stageGame()')
    ev(SETTLE)
    dock=q('#task')
    print('Game',ev(METRICS)[0], 'collapsed',dock.get_attribute('data-collapsed'),flush=True)
    if os.getenv("BASELINE"):
        snapshot(p,"before-play")
        return
    expect(dock).to_have_attribute("data-collapsed","true")
    snapshot(p,'d3-playing')
    q('#downloadToggle').click()
    expect(q('#sessionTask')).to_be_visible()
    for _ in range(4):
        ev("()=>stageGame()")
    expect(dock).to_have_attribute("data-collapsed","false")
    ev("()=>stageGame({running:true})")
    expect(dock).to_have_attribute("data-collapsed","false")
    ev("()=>stageGame()")
    expect(dock).to_have_attribute("data-collapsed","false")
    q('#downloadToggle').click()
    ev("()=>stageGame({success:false,stage:'Critical'})")
    expect(dock).to_have_attribute("data-collapsed","false")
    ev("()=>stageGame()")
    expect(dock).to_have_attribute("data-collapsed","true")
    ev("()=>releaseTask()")
    expect(dock).to_be_hidden()
    for lang in ('ru','en','de','pl','fr','pt-BR','es','ar','ja','zh-Hans'):
        ev('lang=>BlockHarborLanguage.set(lang)',lang)
        for width in [1362,980,840,690]:
            p.set_viewport_size(dict(width=width,height=780))
            ev("()=>show('home')")
            ev(SETTLE)
            home=q("#play").bounding_box()
            ev("()=>show('builds')")
            ev(SETTLE)
            base=ev(METRICS)
            ev("()=>stageGame()")
            ev(SETTLE)
            current=ev(METRICS)
            assert len(current)==4
            for before,after in zip(base,current):
                for x in [before,after]:
                    assert x['lines']==1 and x['heights']==[36,36,36] and not x['overflow'],(lang,width,x)
                assert before["widths"]==after["widths"] and before["top"]==after["top"],(lang,width,before,after)
                assert before['rowHeight']==after['rowHeight'] and after['widths']==current[0]['widths'],(lang,width,before,after)
            ev("()=>show('home')")
            ev(SETTLE)
            now=q('#play').bounding_box()
            assert now['height']==home['height'] and abs(now['width']-home['width'])<=1,(lang,width,now,home)
            assert q('#play').evaluate('b=>b.scrollWidth<=b.clientWidth+1')
            ev("()=>{releaseTask();show('builds')}")
            expect(dock).to_be_hidden()
        print("PASS",lang,flush=True)
    assert not errors,errors
    p.close()

if __name__=='__main__':
    with sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        exercise(browser)
