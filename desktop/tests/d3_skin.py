"""D3. Real profile controls/preview + IPC mock. Three solid test PNGs, no game assets."""
import os
from ui import setup, sync_playwright, snapshot, expect


def fixture(page):
    page.wait_for_function("()=>!!model")
    page.evaluate("""async()=>{
      mock.state.nickname="HarborFox";
      const png=(color,h=64)=>{
        const c=document.createElement("canvas");
        c.width=64; c.height=h;
        const g=c.getContext("2d"); g.fillStyle=color;g.fillRect(0,0,c.width,h);
        return c.toDataURL().split(",")[1];
      };
      window.presets={classic:png("#fa4444"),slim:png("#44fa44")};
      window.custom={name:"Custom",id:"saved",model:"classic",png:png("#4444fa")};
      window.libraryMock={defaultModel:"classic",account:"fox",name:"HarborFox",active:null,
        wearModel:true,items:[custom],renderAvailable:true, cape:png("#666666",32)};
      window.calls=[];
      mock.skins=async op=>{
        calls.push(op);
        if(op.action==="standardSkins") return new Promise(r=>window.releasePresets=r);
        if(op.action==="defaultModel"){
          await new Promise(r=>setTimeout(r,60));
          if(op.account!=="fox" || libraryMock.active) throw Error("invalid account or active");
          libraryMock.defaultModel=op.model;
        }else if(op.action==="wearModel" && op.id===custom.id) custom.model=op.model;
        else if(op.action==="select") libraryMock.active=op.id;
        else if(op.action!=="status")throw Error("unexpected operation "+op.action);
        return structuredClone(libraryMock);
      };
      const old=ProfileClassic.present;
      ProfileClassic.present=props=>{window.seen=props.item;return old(props)};
      window.dominant=channel=>{
        const c=document.querySelector("#characterPreview canvas");
        if(!c)return false;
        const d=c.getContext("2d").getImageData(0,0,c.width,c.height).data;
        let n=0;
        for(let i=0;i<d.length;i+=4)
          if(d[i+3] && d[i+channel]>2*Math.max(d[i+(channel+1)%3],d[i+(channel+2)%3]))n++;
        return n>100;
      };
      await update(); show("skins");
    }""")
    page.wait_for_function("()=>!!window.releasePresets")


with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
    p, errors = setup(browser, classic=True)
    fixture(p)
    wait, ev, q = p.wait_for_function, p.evaluate, p.locator
    expect(q("#characterEmpty")).to_have_text("Steve")
    ev("releasePresets(presets)")
    wait('()=>seen.name==="Steve" && seen.model==="classic" && dominant(0)')
    expect(q("#skinSave")).to_be_disabled()
    expect(q("#skinClassic")).to_have_attribute("aria-pressed", "true")
    snapshot(p, "d3-mock-classic")
    q("#skinSlim").click()
    wait('()=>seen.name==="Alex" && libraryMock.defaultModel==="slim" && dominant(1)')
    expect(q("#skinSlim")).to_have_attribute("aria-pressed", "true")
    snapshot(p, "d3-mock-slim")
    ev('show("home");show("skins")')
    wait('()=>seen.name==="Alex" && dominant(1)')
    q("#skinClassic").click()
    wait('()=>seen.name==="Steve" && libraryMock.defaultModel==="classic" && dominant(0)')
    assert ev('calls.filter(c=>c.action==="standardSkins").length===1 && !libraryMock.active')
    ev('document.getElementById("skinSlim").click();document.getElementById("skinClassic").click()')
    wait('()=>calls.filter(c=>c.action==="defaultModel").length===4 && libraryMock.defaultModel==="classic" && dominant(0)')
    print("classic → slim → re-entry → classic, rapid toggle and one preset fetch OK")
    ev('show("home"); libraryMock.active=custom.id; show("skins")')
    wait('()=>seen.id==="saved" && dominant(2)')
    ev('window.original=seen.png;window.cape=libraryMock.cape')
    q("#skinSlim").click()
    wait('()=>custom.model==="slim" && seen.model==="slim" && dominant(2)')
    assert ev('seen.png===original && libraryMock.cape===cape && libraryMock.defaultModel==="classic"')
    assert ev("calls.every(o=>['standardSkins','defaultModel','wearModel','status'].includes(o.action))")
    print("custom skin identity, model only, cape preserved OK")
    assert not errors, errors
    p.close()

    p, errors = setup(browser, classic=True)
    fixture(p)
    p.evaluate('show("home"); libraryMock.active=custom.id; show("skins")')
    p.wait_for_function('()=>seen?.id==="saved" && dominant(2)')
    p.evaluate("releasePresets(presets)")
    p.wait_for_timeout(120)
    assert p.evaluate('seen.id==="saved" && dominant(2)')
    print("late standard PNG cannot replace current skin OK")
    assert not errors, errors
    p.close()

    p, errors = setup(browser, classic=True)
    fixture(p)
    p.evaluate('releasePresets({classic:null,slim:null})')
    p.locator("#skinSlim").click()
    p.wait_for_function('()=>libraryMock.defaultModel==="slim"')
    expect(p.locator("#characterEmpty")).to_have_text("Alex")
    expect(p.locator("#characterPreview")).to_be_hidden()
    assert p.evaluate('calls.filter(c=>c.action==="standardSkins").length===1')
    p.evaluate('releasePresets=null;show("home");show("skins")')
    p.wait_for_function('()=>!!window.releasePresets')
    p.evaluate('releasePresets(presets)')
    p.wait_for_function('()=>seen?.name==="Alex" && dominant(1)')
    assert not errors, errors
    print("no assets/network → model persists, retry on next profile view OK")
    p.close()
