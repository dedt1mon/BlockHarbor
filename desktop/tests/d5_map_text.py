"""Usage: d5_map_text.py D4_UI D5_UI output.json. All artwork and translations synthetic."""
import sys
import d5_maps as m
import json
from pathlib import Path
script="""async()=>{
const worlds=mock.worlds, translated=[];
mock.worlds=async(id,op)=>{
  const value=await worlds(id,op);
  if(op.action==='curseSearch')for(const item of value.items)item.summary='Explore town '+item.id+' on a coastal island.';
  return value;
};
Object.defineProperty(window,'LanguageDetector',{configurable:true,value:undefined});
Object.defineProperty(window,'Translator',{configurable:true,value:{
    availability:async()=> 'available',create:async()=>({destroy(){},translate:async raw=>{
      await new Promise(r=>setTimeout(r,25));
      const id=Number(raw.match(/[0-9]+/)[0]);translated.push(id);return 'Перевод поселения '+id+'.';
    }})
}});
const q=s=>document.querySelector(s),sleep=t=>new Promise(r=>setTimeout(r,t));
async function visit(button,start){
 const before=translated.filter(id=>id>start&&id<=start+20).length,t=performance.now();
 q(button).click();
 let cards,art,copy,visible;
 while(cards==null||art==null||copy==null){
   await new Promise(r=>requestAnimationFrame(()=>setTimeout(r,0)));
   if(performance.now()-t>12000)throw Error('Timeout '+JSON.stringify([visible,before,cards,art,copy,translated]));
   const rows=[...document.querySelectorAll('#mapRows article.cf-project')];
   if(rows.length!==20||!rows.every((r,i)=>Number(r.dataset.project)===start+i+1))continue;
   const port=q('#mapRows').getBoundingClientRect();
   const shown=rows.filter(r=>{const rect=r.getBoundingClientRect();return rect.y<port.bottom&&rect.bottom>port.top});
   if(!shown.length)continue;
   visible=shown.length;
   cards??=performance.now()-t;
   if(shown.every(r=>r.querySelector('img')?.naturalWidth))art??=performance.now()-t;
   if(shown.every(r=>r.querySelector('.cf-summary').textContent.startsWith('Перевод поселения '+r.dataset.project+'.')))copy??=performance.now()-t;
 }
 return {before,visible,cards_ms:+cards.toFixed(1),art_ms:+art.toFixed(1),translations_ms:+copy.toFixed(1)};
}
const cold=await visit('#mapBrowse',0);await sleep(1700); const second=await visit('#cfNext',20),back=await visit('#cfBack',0);return {cold,second,back};
}"""
with m.ui.sync_playwright() as pw,pw.chromium.launch(executable_path=m.os.getenv("CHROMIUM")) as browser:
 report={'conditions':'Synthetic managed maps. 1362x842, local Translator mock +25ms, synthetic search +180ms and icons +10ms. 1700ms dwell before page 2. before counts pretranslated entries on target page.'}
 for label,path in zip(['D4','D5'],sys.argv[1:3]):
  p,errors=m.open_maps(browser,path,True)
  result=p.evaluate(script)
  assert not errors,errors
  p.close()
  print(label,result,flush=True)
  report[label]=result
 Path(sys.argv[3]).write_text(json.dumps(report,indent=2))
