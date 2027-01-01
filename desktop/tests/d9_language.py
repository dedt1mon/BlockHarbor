"""Paired long public descriptions. Local Chromium only. One pinned set per language."""
import json, os, math, statistics,sys
from pathlib import Path
import ui,d5_pages as pages
from d8_tabs import stats
pages.BIND=pages.BIND.replace(' houses to the village.";',' houses to the village. "+"A coastal village with a tall lighthouse, cliffs, docks and buildings. ".repeat(5).trim();').replace('+key+".";','+key+". "+(lang==="ru"?"Прибрежная деревня с маяком, скалами, пристанью и домами. ":"Küstendorf mit Leuchtturm, Klippen, Hafen und Häusern. ").repeat(6).trim();')
script=r"""async()=>{
 const {group,click,read}=pageBench, set=group(), switched=[],returns=[];
 const frame=()=>new Promise(ok=>requestAnimationFrame(ok));
 const valid=()=>{
   const r=read(set,0);
   return r.cards&&r.captionReady&&r.labelsReady&&r.artReady;
 };
 async function measure(lang) {
   const t=performance.now();
   if (!BlockHarborLanguage.set(lang,false))throw Error("Language switch failed");
   let ok=0;
   while(ok<2){
      await frame();
      if(performance.now()-t>5000)throw Error('Language did not settle '+JSON.stringify(read(set,0)));
      ok=document.documentElement.lang===lang && valid()?ok+1:0;
   }
   return {lang,ms:performance.now()-t};
 }
 const first=await click(0,"Browse");
 switched.push(await measure("de"));
 for(let i=0;i<6;i++)returns.push(await measure(i%2?"de":"ru"));
 await new Promise(done=>setTimeout(done,200));
 if(!valid())throw Error("Late translation changed page");
 return {first,switched,returns};
}"""
def run(browser,bundle,kind):
    ui.UI=bundle.resolve()
    p,errors=ui.setup(browser,classic=True)
    p.set_viewport_size(dict(width=1362,height=842))
    try:
        pages.open_catalog(p,kind)
        p.wait_for_timeout(740) # same visit to the installed tab before Browse
        result=p.evaluate(script)
        assert not errors,errors
        return result
    finally:p.close()
def main():
    with ui.sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        out={'D8':{},'D9':{}}
        for i,kind in enumerate(pages.KINDS):
            for v in (['D8','D9'] if i%2==0 else ['D9','D8']):
                out[v][kind]=run(browser,Path(sys.argv[1 if v=='D8' else 2]),kind)
        sums={}
        for v,values in out.items():
            sums[v]={k:stats([r for item in values.values() for r in item[k]]) for k in ['switched','returns']}
            for key in ['translations','complete']:
                sums[v][key]=stats([{'ms':item['first'][key]} for item in values.values()])
        print(json.dumps(dict(chromium=browser.version,stats=sums,observations=out),indent=2))
if __name__=='__main__': main()
