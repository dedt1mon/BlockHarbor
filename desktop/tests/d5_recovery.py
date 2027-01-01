"""A failed turn must re-enable the prior page while Retry targets the failed offset.
The temporary browser bridge uses no live network. Pass D5's packed UI directory.
"""
import os
import sys
from pathlib import Path
from d5_pages import ui, KINDS, open_catalog

TEST="""async kind=>{
 const pre={mod:'mod',modpack:'pack',resourcepack:'visual',shader:'visual',datapack:'data'}[kind];
 const q=id=>document.getElementById(pre+id);
 let retry,el;
 const sleep=n=>new Promise(r=>setTimeout(r,n));
 const wait=async f=>{for(let i=0;i<200;i++){if(f())return;await sleep(32);}throw Error(pre+':'+q('Result').innerText+' '+el.children.length);};
 const replace=key=>{
  const old=mock[key];
  mock[key]=async(...args)=>{
    const op=args.at(-1);
    if(['search','warm','shelf'].includes(op.action)) {
      const {query,offset=0}=op.page||op;
      if (query==='test' && offset===20 && !resumed) {
        if(op.action==='shelf')return null;
        await sleep(45);throw Error('offline-test');
      }
      if (query==='short' && op.action==='shelf') {
        return {partial:true,offline:false,hits:[{id:'BHghP01',title:'Subset',author:'X',description:'Preview only'}],total:1};
      }
      if (query==='offline-test') {
        if(op.action==='shelf')return {offline:true,preview:true,partial:false,hits:[{id:'OFFLINE0',title:'Offline',author:'X',description:'Offline only',downloads:0}],total:1};
        throw Error('offline-test');
      }
    }
    return old(...args);
  };
 };
 let resumed=false;
 for(const key of ['packs','mods','visual','worlds'])replace(key);
 q('Browse').click();
 retry=q(pre==='pack'?'Retry':'TryAgain');el=q('Hits');
 await wait(()=>!el.inert&&el.children.length===20);
 pageBench.change('test');
 await wait(()=>!el.inert&&el.children.length===20&&pageBench.read(pageBench.group(kind,{query:'test'}),0).cards);
 const prior=el.firstElementChild;
 q('Next').click();
 await wait(()=>!retry.hidden&&q('Result').textContent.includes('offline-test'));
 if(el.firstElementChild!==prior||el.inert||el.children.length!==20||q('Pages').inert||
     !q('Prev').disabled||q('Next').disabled)throw Error('lost prior page');
 resumed=true;retry.click();
 await wait(()=>pageBench.read(pageBench.group(kind,{query:'test'}),20).cards);
 if(!retry.hidden||q('Prev').disabled)throw Error('retry wrong offset');
 let subset=false;
 const observer=new MutationObserver(()=>{if(el.textContent.includes('Subset'))subset=true;});
 observer.observe(el,{childList:true});
 pageBench.change('short');
 await wait(()=>pageBench.read(pageBench.group(kind,{query:'short'}),0).cards);
 observer.disconnect();if(subset)throw Error('publisher preview flashed');
 pageBench.change('offline-test');
 await wait(()=>!el.inert && el.children.length===1 && el.firstElementChild.dataset.project==='OFFLINE0');
 if(!q('Result').textContent.includes('Сохранённые результаты'))throw Error('offline not identified');
 return 'error restores previous rows, successful retry, no transient publisher list and verified offline fallback';
}"""
ui.UI=Path(sys.argv[1]).resolve()
with ui.sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
    for kind in KINDS:
        p,errors=ui.setup(browser,classic=True)
        try:
            open_catalog(p,kind)
            print("PASS",kind,p.evaluate(TEST,kind),flush=True)
            assert not errors,errors
        finally:
            p.close()

