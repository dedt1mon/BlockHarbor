"""Isolated WebView controls. No real game, Windows resizing, or restarts."""
from ui import setup, expect, sync_playwright, snapshot
import os

with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),ignore_default_args=["--hide-scrollbars"]) as b:
    p,errors=setup(b,classic=True)
    p.set_default_timeout(12000)
    ev,wait,q=p.evaluate,p.wait_for_function,p.locator
    wait("()=>!!model")
    ev("""async()=>{
      mock.state.nickname="HarborFox";
      const png=document.createElement("canvas");
      png.width=png.height=64;
      const ctx=png.getContext("2d");ctx.fillStyle="#3cade1";ctx.fillRect(0,0,64,64);
      const data=png.toDataURL().split(",")[1];
      window.saved={account:"viewer",name:"HarborFox",active:"i0",wearModel:true,renderAvailable:true,
         items:Array.from({length:16},(_,i)=>({id:"i"+i,name:"Образ "+i,model:"classic",png:data,currentOnly:false}))};
      mock.skins=async op=>{
        if(op.action==="keep")saved.items.unshift({...saved.items[0],id:"copy",name:op.name});
        return structuredClone(saved);
      };
      await update(); show("skins");
    }""")
    wait('()=>document.querySelectorAll(".wardrobe-card").length===16')
    for w,h in [(1362,842),(1152,768),(1024,680),(854,480),(680,440),(1440,900)]:
        p.set_viewport_size(dict(width=w,height=h))
        p.wait_for_timeout(145)
        values=ev("""()=>{
          const root=document.querySelector("main"), inner=document.querySelector(".wardrobe-scroll");
          const y=()=>["#skinSave",".wardrobe-heading","#characterCard"].map(s=>document.querySelector(s).getBoundingClientRect().y);
          const flow=root.hasAttribute("data-single-flow");
          const scroll=flow ? root : inner;
          scroll.scrollTop=0;
          const before=y(); scroll.scrollTop=scroll.scrollHeight;
          const bottom=inner.querySelector(".wardrobe-card:last-child").getBoundingClientRect().bottom;
          return {before,after:y(),flow,range:scroll.scrollTop,unused:scroll.getBoundingClientRect().bottom-bottom,
            inner:inner.clientHeight,diff:inner.offsetWidth-inner.clientWidth,
            outer:root.scrollHeight-root.clientHeight};
        }""")
        print(w,h,values,flush=True)
        assert not values["flow"] and values["range"]>0 and values["unused"]>=-2 and values["diff"]==0
        if not values["flow"]:
            assert values["before"]==values["after"] and values["outer"]<2 and values["inner"]>20
        if w==1362:snapshot(p,"420-outfits")
    q("#skinSave").click()
    q("#skinName").fill("Копия")
    q("#skinConfirm").click()
    wait('()=>saved.items.length===17 && !document.querySelector("#skinDialog").open')
    ev("show('settings')")
    ev("""()=>{
        window.sizes=[];window.beginCalls=mock.calls.length;
        const bridge=window.__TAURI_INTERNALS__, invoke=bridge.invoke;
        bridge.invoke=(cmd,args)=>{
          if(cmd==="desk" && args.op.kind==="launcherSize") {
             sizes.push({...args.op});return Promise.resolve(true);
          }
          return invoke(cmd,args);
        };
    }""")
    options=q("#windowResolution").evaluate("s=>[...s.options].map(o=>o.value)")
    for i,option in enumerate([v for v in options if v not in ("manual","auto")]):
        ev("key=>{const s=document.querySelector('#windowResolution');s.value=key;s.onchange()}",option)
        wait("i=>sizes.length===i+1",arg=i)
        assert ev("sizes.at(-1).width+'x'+sizes.at(-1).height")==option
        assert ev("JSON.parse(localStorage.getItem('bh.launcherSize.420')).width")==int(option.split("x")[0])
    ev("""()=>{const s=document.querySelector('#windowResolution');s.value='manual';s.onchange();
       windowWidth.value=1289;windowHeight.value=738;windowHeight.onchange()}""")
    wait("()=>sizes.at(-1).width===1289 && sizes.at(-1).height===738")
    ev("""()=>{const s=document.querySelector('#windowResolution');s.value='auto';s.onchange()}""")
    wait("()=>sizes.at(-1).width===0 && localStorage.getItem('bh.launcherSize.420')==null")
    assert ev("""!mock.calls.slice(beginCalls).some(([cmd,args])=>cmd==='hub' && JSON.stringify(args).includes('"windowSize"'))""")
    print("All presets, manual and automatic isolated from game OK",flush=True)
    ev("""()=>{
      show("home");
      window.progress420=(stage,done=0,total=0,text="")=>dispatchEvent(new CustomEvent("bh-update-progress",{detail:{stage,done,total,text}}));
      progress420("read",512,1024);
    }""")
    expect(q("#task")).to_be_visible()
    expect(q("#updateStart")).to_have_count(0)
    expect(q("#downloadPercent")).to_have_text("50%")
    expect(q("#cancel")).to_be_hidden()
    snapshot(p,"420-update")
    expect(q("#downloadToggle")).to_have_attribute("aria-expanded","false",timeout=5500)
    q("#downloadToggle").click()
    ev('progress420("verify")')
    expect(q("#downloadPercent")).to_be_hidden()
    ev('progress420("install",0,0,"4.2.1")')
    expect(q("#taskName")).to_contain_text("4.2.1")
    p.wait_for_timeout(3200)
    expect(q("#downloadToggle")).to_have_attribute("aria-expanded","true")
    ev('progress420("error",0,0,"Тестовая ошибка проверки подписи")')
    expect(q("#task")).to_be_hidden()
    expect(q("#importIssue")).to_contain_text("Тестовая ошибка проверки подписи")
    assert not errors,errors
    print("Dock, real fraction, indeterminate verification, manual fold, failure OK")
    # Reload the real packaged application with the production preload.
    # Record only the desk op sent to Tauri. Windows monitor placement is separate.
    from pathlib import Path
    p.add_init_script("""(() => {
        window.__BH_DESK=true;
        const setup=()=>{
          const bridge=window.__TAURI_INTERNALS__;
          if(!bridge?.invoke) return false;
          const original=bridge.invoke;
          window.reopen=[];
          bridge.invoke=async(cmd,args)=>{
            if(cmd==="desk" && args?.op?.kind==="launcherSize") {
              reopen.push(args.op);return true;
            }
            return original(cmd,args);
          };
          return true;
        };
        if(!setup())document.addEventListener("readystatechange",setup,{once:true});
    })();
    """+(Path(__file__).resolve().parents[1]/'src/preload.js').read_text())
    ev("localStorage.setItem('bh.launcherSize.420',JSON.stringify({width:1280,height:720}))")
    p.reload()
    wait("()=>!!model && window.reopen?.length===1")
    assert ev("reopen[0]")==dict(kind="launcherSize",width=1280,height=720)
    ev("show('settings')")
    expect(q("#windowResolution")).to_have_value("1280x720")
    ev("localStorage.removeItem('bh.launcherSize.420')")
    p.reload()
    wait("()=>!!model && !!window.reopen")
    assert ev("reopen.length")==0
    assert not errors,errors
    print("PASS preload + saved size, no implicit resize after Auto")
