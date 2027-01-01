"""Header position, keyboard support and icons in a disposable Chromium page."""
import os
from ui import setup,expect,snapshot,sync_playwright

MOCK="""()=>{
  const bridge=window.__TAURI_INTERNALS__,invoke=bridge.invoke;
  window.actions4=[];
  window.__BH_DESK=true;
  window.journal4={automatic:true,channel:'development',version:'4.1.0',history:['4.0.8','4.0.6']};
  mock.maintenance=()=>structuredClone(journal4);
  mock.coop=async()=>({});
  window.mock.state.nickname='Safe_Preview';
  window.mock.transfers=[{name:'demo-1.0.jar',state:'complete'}];
  window.protected4=()=>JSON.stringify([mock.state,mock.transfers,journal4,
                          localStorage.getItem('bh4:transfers:versions'),localStorage.getItem('bh4:transfers:hidden')]);
  const mb=1024*1024;
  bridge.invoke=async (cmd,args,...rest)=>{
    if(cmd==='desk'){
      const op=args.op.kind;actions4.push(op);
      return {installationDirectory:'C:/Tests/BlockHarbor',installed:true,
              changeDirectory:false,fonts:[]}[op];
    }
    if(cmd==='storage'){
      if(args.op.action!=='stats')throw Error('unexpected cleanup');
      return {total:9000*mb,capacity:120000*mb,free:82000*mb,instances:2000*mb,
              count:4,cache:400*mb,runtimes:350*mb,logs:100*mb,removed:0,deletedCount:0,
              skipped:0,removedIds:[],locked:false,token:'review'};
    }
    return invoke(cmd,args,...rest);
  };
  ReleaseNews.sync(journal4);
}"""
ICON="""([id,icon])=>{
 const button=document.getElementById(id),svg=button.querySelector('i svg');
 if(!svg||svg.querySelector('path')?.getAttribute('d')!==paths[icon])return {id,error:'icon'};
 const a=button.getBoundingClientRect(), b=svg.getBoundingClientRect();
 return {id,w:b.width,h:b.height,delta:Math.abs(a.top+a.height/2-b.top-b.height/2),
  fits:button.scrollWidth<=button.clientWidth+1&&b.left>=a.left&&b.right<=a.right,
  hidden:svg.parentNode.getAttribute('aria-hidden')==='true'};
}"""

def run(browser,scale,width,height):
    os.environ['SCALE_FACTOR']=str(scale)
    p,errors=setup(browser,classic=True)
    p.set_default_timeout(16000)
    p.set_viewport_size({"width":width,"height":height})
    ev,q=p.evaluate,p.locator
    before=bool(os.getenv("BASELINE"))
    try:
        p.wait_for_function("()=>!!model")
        ev(MOCK)
        tag="d4-"+str(width)
        for i in range(80):
            ev("i=>ReleaseNews.sync({...journal4,available:{version:'4.2.'+i}})",i)
        ev("ReleaseNews.sync(journal4)")
        safe=ev('protected4()')
        q("#alerts").click()
        expect(q("#notices article")).to_have_count(90)
        clear=q("#clearAlerts")
        if before:
            print("D3 original bottom action visible in viewport",clear.evaluate("b=>b.getBoundingClientRect().bottom<=innerHeight"))
            snapshot(p,"d3-inbox-top")
        else:
            expect(q('#inbox [data-close-box]')).to_be_focused()
            assert clear.evaluate("b=>b.closest('.dialog-top')!==null")
            expect(clear).to_have_accessible_name("Очистить историю")
            y=clear.bounding_box()['y']
            ev("document.getElementById('notices').scrollTop=1000000")
            assert ev("document.getElementById('notices').scrollTop>0")
            assert abs(clear.bounding_box()['y']-y)<1
            snapshot(p,tag+"-notifications")
            clear.focus()
            p.keyboard.press('Enter')
            expect(q("dialog[open]")).to_have_count(1)
            expect(q("#notices article")).to_have_count(0)
            expect(clear).to_be_hidden()
            expect(q("#inbox [data-close-box]")).to_be_focused()
            assert ev('protected4()')==safe
            snapshot(p,tag+"-empty")
        p.keyboard.press("Escape")
        q("aside [data-view=settings]").click()
        for tab,icons in [
            ("Downloads",{"changeDirectory":"folder","clearTransfers":"trash"}),
            ("Storage",{"storageCache":"trash","storageRuntimes":"trash","storageLogs":"trash"}),
            ("Support",{"openTelegram":"external","openWebsite":"external"})]:
            q("#settings"+tab+"Tab").click()
            expect(q('#'+next(iter(icons)))).to_be_visible()
            if tab=="Downloads":
                expect(q("#transferList strong")).to_have_count(3)
            if tab=="Storage":
                expect(q("#storageCache")).to_be_enabled()
            if before:
                snapshot(p,"d3-"+tab)
                continue
            for lang in ("ru","de","ar","en"):
                ev("lang=>BlockHarborLanguage.set(lang,false)",lang)
                p.wait_for_function("lang=>document.documentElement.lang===lang",arg=lang)
                for key,name in icons.items():
                    info=ev(ICON,[key,name])
                    assert info.get('w')==info.get('h')==16 and info['fits'] and info['hidden'] and info['delta']<1,(scale,lang,info)
                if lang=="ru":
                    q('#'+list(icons)[-1]).scroll_into_view_if_needed()
                    snapshot(p,tag+"-"+tab)
            ev("()=>BlockHarborLanguage.set('ru',false)")
            if tab=="Downloads":
                q("#changeDirectory").click()
                p.wait_for_function("()=>actions4.includes('changeDirectory')")
            if tab=="Support":
                q("#openTelegram").click()
                q("#openWebsite").click()
                assert ev("actions4.filter(k=>['telegram','website'].includes(k))")==['telegram','website']
        assert not errors,errors
        print("PASS",tag,scale,"header 90 entries and scoped clear, icons, four locales and unchanged commands" if not before else "baseline")
    finally:
        p.close()
if __name__=='__main__':
    with sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
        for scale,w,h in [(1,1362,842),(1.25,930,620),(1.5,540,490)]:
            run(browser,scale,w,h)
            if os.getenv("BASELINE"):break
