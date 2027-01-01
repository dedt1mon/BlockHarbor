"""Synthetic renderer regression on two packed UIs, NOT native Windows timing.
Set D2_PRELOAD to the archived D2 desktop/src/preload.js before comparing.
python desktop/tests/d3_bench.py d2ui d3ui results.json 12
"""
import math,sys,statistics,os,json,mimetypes
from pathlib import Path
import ui
from d2_descriptions import SHELF,public_rows,FIXTURE,SETTLE
BOOT="""(()=>{
 window.testCatalog=[];
 window.__BH_DESK=true;window.__BH_ART=0;
 mock.coop=async()=>({});mock.maintenance=async()=>({});
 Object.assign(mock.state,{profiles:Array.from({length:10},(_,i)=>({id:String(i+1),name:'Bench '+i,
      version:'1.21.1',loader:'fabric',installed:true,favorite:false})),active:'1',nickname:'Harbor_Fox'});
 const invoke=window.__TAURI_INTERNALS__.invoke;
 window.__TAURI_INTERNALS__.invoke=async(cmd,args)=>{
   if(cmd!=='desk') return invoke(cmd,args);
   if(args.op.kind==='ready'){
      window.benchStart=performance.now();
      window.__BH_DISPLAYED=true;
      window.dispatchEvent(new Event('bh-displayed'));
   }
   if(args.op.kind==='interactive') window.newRecord=args.op;
 };
 function check(){
   const frame=performance.now();
   setTimeout(()=>{
     const q=s=>document.querySelector(s), play=q('#play'), nav=q('aside [data-view=builds]');
     const hit=e=>{if(!e || e.disabled) return false; const r=e.getBoundingClientRect();
       return r.height>0 && e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))};
     if(!benchReady() || frame<benchStart || !hit(play) || !hit(nav) || !q('#startup').hidden ||
        q('#heroTitle').textContent!=='Bench 0' || !q('#harborScene')?.width){
          requestAnimationFrame(check);return;
     }
     const turn=performance.now();
     window.sample={ready:benchStart,frame,turn};
   },0);
 }
 function benchReady(){return !!window.benchStart}
 requestAnimationFrame(check);
})();"""
TRANSLATE="""async(number)=>{
 const nodes=[...document.querySelectorAll('#packHits [data-catalog-description]')];
 const rect=n=>{let r=n.closest('[data-project]').getBoundingClientRect();return [r.x,r.y,r.width,r.height]};
 const geometry=JSON.stringify(nodes.map(rect));
 const inputs=nodes.map((n,i)=>number*10+i+2);
 const nap=ms=>new Promise(r=>setTimeout(r,ms));
 let creates=0, jobs=0, concurrent=0, peak=0;
 Object.defineProperty(window,'Translator',{configurable:true,value:{
   availability:async()=> 'available',
   create:async()=>{creates++; await nap(20);
      return {destroy(){},translate:async raw=>{
          jobs++;peak=Math.max(peak,++concurrent); await nap(25);concurrent--;
          return 'Добавляет '+raw.match(/[0-9]+/)[0]+' новых блоков.'}}
   }
 }});
 const all=()=>nodes.every((n,i)=>n.textContent.includes('Добавляет '+inputs[i]+' новых блоков.'));
 async function run(){
   const t=performance.now();
   nodes.forEach((node,i)=>{
     const r=node.getBoundingClientRect();
     if(r.bottom>innerHeight||r.top<0||!r.width||!r.height) throw Error('not visible');
     node.textContent='';
     CatalogCopy.bind(node,{description:'Adds '+inputs[i]+' new blocks.',translationToken:'bench'+i},{kind:'modpack'});
   });
   const immediate=nodes.every(n=>n.textContent.length>0);
   const warm=all();
   while(!all()){
     await nap(3);
     if(performance.now()-t>3000)throw Error(nodes.map(n=>n.textContent).join(' | '));
   }
   await new Promise(r=>requestAnimationFrame(()=>setTimeout(r,0)));
   if(!all()||!immediate||geometry!==JSON.stringify(nodes.map(rect)))throw Error('text or layout changed');
   return {ms:performance.now()-t,warm,creates,jobs,peak};
 }
 const cold=await run(), cached=await run();
 return {cold,cached};
}"""

def boot(browser,ver,cpu):
    p=browser.new_page(viewport=dict(width=1362,height=842),reduced_motion="reduce")
    errors=[]
    p.on("pageerror",lambda e:errors.append(str(e)))
    dev=p.context.new_cdp_session(p)
    dev.send("Emulation.setCPUThrottlingRate",dict(rate=cpu))
    def serve(r):
        name=r.request.url.removeprefix("http://tauri.localhost/")
        if "/" in name or not (ui.UI/name).is_file():
            errors.append(name)
            return r.abort()
        r.fulfill(path=ui.UI/name,content_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                  headers={"Content-Security-Policy":ui.CSP})
    p.route("**/*",serve)

    preload=os.getenv(ver+"_PRELOAD",str(ui.HERE.parent/"src/preload.js"))
    p.add_init_script((ui.HERE/"mock.js").read_text()+"\n"+BOOT+"\n"+Path(preload).read_text())
    try:
        values=[]
        for i in range(2):
            if i: p.reload()
            else: p.goto("http://tauri.localhost/index.html")
            p.wait_for_function("()=>!!window.sample",timeout=5000)
            if ver in ("D3","D4","D5"):
                p.wait_for_function("()=>!!window.newRecord",timeout=2000)
                stamps=list(p.evaluate("window.newRecord").values())[1:]
                assert stamps==sorted(stamps),stamps
            values.append(p.evaluate("window.sample"))
            p.locator("aside [data-view=builds]").click()
            ui.expect(p.locator("#library")).to_contain_text("Bench 0")
            assert not errors,errors
        return values
    except Exception:
        print(errors,p.evaluate("[window.benchStart,window.sample,window.newRecord,document.body.innerText.slice(0,230)]"))
        raise
    finally:
        p.close()

def translation(browser,i):
    p,errors=ui.setup(browser,classic=True)
    try:
        p.set_viewport_size({"width":1580,"height":880})
        ui.expect(p.locator("#classicWelcome")).to_be_visible()
        p.evaluate(SHELF,public_rows());p.evaluate(FIXTURE)
        p.locator("aside [data-view=builds]").click()
        p.locator("#packBrowse").click()
        ui.expect(p.locator("#packHits [data-catalog-description]")).to_have_count(3)
        p.evaluate(SETTLE)
        stats=p.evaluate(TRANSLATE,i)
        assert stats["cold"]["jobs"]==stats["cached"]["jobs"]==3 and stats["cached"]["warm"],stats
        assert not errors,errors
        return stats
    finally:
        p.close()

def summary(series):
    return dict(n=len(series),median=round(statistics.median(series),1),
                p95=round(sorted(series)[math.ceil(len(series)*.95)-1],1),
                maximum=round(max(series),1),over100=sum(x>100 for x in series))

if __name__=="__main__":
    results={"raw":{},"summary":{}}
    with ui.sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        results["chromium"]=browser.version
        for i in range(int(sys.argv[4])):
            for ver in (["D2","D3"] if i%2==0 else ["D3","D2"]):
                ui.UI=Path(sys.argv[1 if ver=="D2" else 2]).resolve()
                for cpu in [1,4]:
                    values=boot(browser,ver,cpu)
                    for mode,val in zip(["context","reload"],values):
                        results["raw"].setdefault(f"{ver}-{cpu}x-{mode}",[]).append(val)
                tr=translation(browser,i)
                if ver=="D3":assert tr["cold"]["creates"]==1 and tr["cold"]["peak"]<=4,tr
                for mode,val in tr.items():results["raw"].setdefault(ver+"-translations-"+mode,[]).append(val)
                print("PASS",i,ver,tr["cold"],flush=True)
                results["summary"]={k:summary([r.get("turn",r.get("ms")) for r in rows]) for k,rows in results["raw"].items()}
                Path(sys.argv[3]).write_text(json.dumps(results,indent=2))
        print(json.dumps(results["summary"],indent=1))
