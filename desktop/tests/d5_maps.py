"""Offline map pagination regression. Arguments: D4 packed UI, D5 packed UI, results.json.
The simulated bridge does not use any live service, key, install action or world.
"""
import json, math, os, statistics, sys
from pathlib import Path
import ui
from r402_bulk import FIXTURE

MOCK = r"""() => {
 const bridge=mock.worlds;
 const count=407;
 const atlas=Array.from({length:count},(_,i)=>{
    const c=document.createElement('canvas'); c.width=c.height=48;
    const g=c.getContext('2d'); g.fillStyle='hsl('+(i*7%360)+' 60% 48%)';g.fillRect(0,0,48,48);
    g.fillStyle='white';g.font='15px sans-serif';g.fillText(String(i),5,28);
    return c.toDataURL();
 });
 const rows=atlas.map((icon,i)=>({project:'Local '+i,author:'Author '+i,category:'parkour',size:11111,icon}));
 const stats=window.mapStats={pages:[],icons:[],peak:0,open:0,queries:0,maxQueries:0,delay:180,
     fail:'',fetches:0,decoded:[],visits:[],cancelledIcons:0,overlap:0};
 const nap=ms=>new Promise(r=>setTimeout(r,ms));
 const frame=()=>new Promise(r=>requestAnimationFrame(()=>setTimeout(r,0)));
 let token=0, files=0;
 const decode=HTMLImageElement.prototype.decode;
 HTMLImageElement.prototype.decode=function(){
   const idx=atlas.indexOf(this.src);
   if(idx!==-1) stats.decoded.push(idx);
   return decode.call(this);
 };
 mock.worlds=async (id,op)=>{
   switch(op.action){
    case 'mapCatalog':
      stats.fetches++;
      return {catalog:window.managedTest?[]:rows, managed:window.managedTest};
    case 'curseAccess': return {configured:true};
    case 'curseSearch': {
      ++token;
      if(files)stats.overlap++;
      const off=op.offset, q=op.query;
      stats.pages.push([id,off,q,op.sort,document.documentElement.lang]);
      stats.maxQueries=Math.max(stats.maxQueries,++stats.queries);
      const fail=stats.fail;stats.fail='';
      await nap(q==='stale'?890:stats.delay);stats.queries--;
      if(fail)throw fail;
      const total=407, items=[];
      for(let i=off;i<Math.min(total,off+20);i++){
        items.push({id:i+1,project:'Region '+id+' '+q+' '+i,author:'Group '+i,
          allowed:true,summary:'Город на острове '+i+'.',hasIcon:true});
      }
      return {items,more:off+20<total,total,offset:off};
    }
    case 'curseIcon':{
      const stamp=token;
      stats.peak=Math.max(stats.peak,++stats.open);
      stats.icons.push(op.project-1);
      await nap(10);
      stats.open--;
      if(stamp!==token){stats.cancelledIcons++;throw 'CURSE_INVALID'}
      return atlas[op.project-1];
    }
    case 'curseFiles':{
      ++files;await nap(440);--files;
      return {items:[{id:99,name:'v1.0',allowed:true,compatible:true,versions:['1.21.1'],size:500,release:1}]};
    }
    case 'installCurse':
      if(!stats.testInstall)throw Error('Unexpected install');
      stats.install=[id,op.project,op.file];
      await nap(670);
      stats.finished=true;
      return null;
    default:return bridge(id,op);
   }
 };
 window.turnMap=async({turn,pos,dwell=0})=>{
   if(dwell) await nap(dwell);
   await frame();
   const q=s=>document.querySelector(s), first=pos*20;
   const button=q(turn===0?'#mapBrowse':turn>0?'#cfNext':'#cfBack');
   if(button.disabled || !button.offsetWidth)throw Error('Pager unavailable '+pos);
   const n=stats.pages.length;
   const started=performance.now();
   button.click();
   const total=Math.min(20,count-first);
   let correct,full;
   const remote=window.managedTest;
   const check=()=>{
     const cards=Array.from(q('#mapRows').children);
     if(cards.length && cards.length!==7 && cards.length!==20)throw Error('Partial DOM '+cards.length);
     if(cards.length!==total || q('#mapRows').inert || q('#cfPage').textContent!==(pos+1)+' / 21')return;
     const hit=cards[0].querySelector('.btn.main'), r=hit?.getBoundingClientRect();
     if(!r?.height || !hit.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)))return;
     let loaded=true;
     for(const [index,el] of cards.entries()){
       const i=first+index;
       const title=el.querySelector('strong').textContent;
       const name=remote?'Region 1  '+i:'Local '+i;
       const source=el.querySelector(remote?'.cf-summary':'.map-copy p').textContent;
       const author=el.querySelector('.addon-byline > :first-child');
       const credited=author ? author.textContent===(remote?'Group ':'Author ')+i :
          remote || source.includes('Author '+i+' · ');
       if(title!==name || !credited || !source || (remote && !source.includes('Город на острове '+i+'.')) ||
          !el.querySelector('.btn.main:not(:disabled)') || !el.offsetHeight)
          throw Error('Stale row '+JSON.stringify({i,title,source,name}));
       const img=el.querySelector('.map-symbol img');
       if(!img?.complete || !img.naturalWidth || img.currentSrc!==atlas[i])loaded=false;
     }
     if(correct==null)correct=performance.now()-started;
     if(loaded)full=performance.now()-started;
   };
   while(full==null) {
     await frame();
     check();
     if(performance.now()-started>9000)throw Error('Map timeout '+JSON.stringify({pos,correct,
       label:q('#cfPage').textContent,first:q('#mapRows strong')?.textContent,header:q('#cfFeedback').textContent}));
   }
   return {pos,cards:+correct.toFixed(2),complete:+full.toFixed(2),searches:stats.pages.length-n};
 };
}"""

def open_maps(browser, path, remote):
    ui.UI=Path(path).resolve()
    p,errors=ui.setup(browser,classic=True)
    p.set_viewport_size(dict(width=1362,height=842))
    ui.expect(p.locator("#classicWelcome")).to_be_visible()
    p.evaluate("window.managedTest="+("true" if remote else "false"))
    p.evaluate(FIXTURE.replace("await update();", "("+MOCK+")();await update();"))
    p.locator(".addition-grid [data-kind=mods]").click()
    p.locator("#addonTabs [data-open-page=maps]").click()
    ui.expect(p.locator('#mapBrowse')).to_be_visible()
    p.wait_for_function('()=>mapStats.fetches>0')
    return p,errors

def stats(turns):
    def summary(name):
        data=sorted(x[name] for x in turns)
        return dict(n=len(data),median=round(statistics.median(data),2),
                    p95=data[math.ceil(.95*len(data))-1],maximum=data[-1],
                    over100=sum(x>100 for x in data))
    return dict(cards=summary("cards"),complete=summary("complete"),raw=turns)

def bench(browser,path,ver,remote):
    p,errors=open_maps(browser,path,remote)
    def turn(direction,pos,dwell=0):
        return p.evaluate("opts=>turnMap(opts)",dict(turn=direction,pos=pos,dwell=dwell))
    try:
        cold=turn(0,0)
        if remote:
            second=turn(1,1,1300)
            if ver=="D5":
                p.wait_for_function('()=>mapStats.icons.includes(59) && !mapStats.open')
                assert second['searches']==0,second
            turns=[turn(-1 if i%2==0 else 1,i%2) for i in range(24)]
            assert all(t["searches"]==0 for t in turns)
            assert p.evaluate("mapStats.peak")<=4
        else:
            p.wait_for_timeout(280)
            if ver=="D5":
                p.wait_for_function("()=>mapStats.decoded.includes(59)")
            second=turn(1,1)
            turns=[second]+[turn(1,i,70) for i in range(2,21)]+[turn(-1,i,70) for i in range(19,-1,-1)]
            assert p.evaluate("mapStats.fetches===1")
        assert not errors,errors
        summary=stats(turns)
        print(ver, 'managed' if remote else 'local',cold,second,summary['complete'],flush=True)
        return dict(cold=cold,second=second,**summary)
    finally:
        p.close()

def races(browser,path):
    p,errors=open_maps(browser,path,True)
    wait,ev,q=p.wait_for_function,p.evaluate,p.locator
    try:
        ev('()=>turnMap({turn:0,pos:0})')
        wait('()=>mapStats.pages.some(call=>call[1]===20)')
        ev("()=>document.querySelector('#cfNext').click()")
        wait("()=>document.querySelector('#cfPage').textContent==='2 / 21'")
        wait("()=>mapStats.icons.includes(79)&&!mapStats.open")
        assert ev('mapStats.pages.filter(call=>call[1]===20).length===1')
        ev("""()=>{mapStats.delay=20;document.querySelector('#cfBack').click();
            document.querySelector('#cfNext').click();document.querySelector('#cfNext').click()}""")
        ui.expect(q("#mapRows strong").first).to_have_text("Region 1  40")
        q("#mapSearch").fill('stale')
        wait("()=>mapStats.pages.some(call=>call[2]==='stale')")
        q("#mapSearch").fill('new')
        ui.expect(q("#mapRows strong").first).to_have_text("Region 1 new 0")
        p.wait_for_timeout(950)
        ui.expect(q("#mapRows strong").last).to_have_text("Region 1 new 19")
        ev("""()=>{document.documentElement.lang='en';window.dispatchEvent(new CustomEvent('bhLanguage'))}""")
        wait("()=>mapStats.pages.some(c=>c[4]==='en' && c[2]==='new' && c[1]===0)")
        wait("()=>!document.querySelector('#mapRows').inert")
        q('#mapRows [data-versions]').first.click()
        wait("()=>document.querySelector('#catalogChoices [data-version]')")
        assert ev('mapStats.overlap')==0
        first=q('#mapRows .cf-project').first
        q('#catalogChoices [data-version="99"]').click()
        ev("mapStats.testInstall=true")
        first.locator(".btn.main").click()
        wait("()=>mapStats.install")
        ev("()=>document.querySelector('#cfNext').click()")
        wait("()=>mapStats.finished")
        assert ev("mapStats.install")==['1',1,99]
        ui.expect(q("#mapRows strong").first).to_have_text("Region 1 new 20")
        ev("""async()=>{mock.state.active='2';await update();}""")
        q('#mapBrowse').click()
        ui.expect(q("#mapRows strong").first).to_have_text("Region 2  0")
        q("#mapSearch").fill('offline')
        ui.expect(q("#mapRows strong").first).to_have_text("Region 2 offline 0")
        ev("()=>{mapStats.fail='CURSE_UNAVAILABLE';document.querySelector('#cfNext').click()}")
        ui.expect(q("#cfRetry")).to_be_visible()
        ui.expect(q("#mapRows strong").first).to_have_text("Region 2 offline 0")
        q("#cfRetry").click()
        ui.expect(q("#mapRows strong").first).to_have_text("Region 2 offline 20")
        q('#mapSearch').fill('limited')
        ui.expect(q("#mapRows strong").first).to_have_text("Region 2 limited 0")
        ev("()=>{mapStats.fail='CURSE_LIMIT';document.querySelector('#cfNext').click()}")
        ui.expect(q("#cfRetry")).to_be_visible()
        n=ev("mapStats.pages.length")
        p.wait_for_timeout(620)
        ev("()=>document.querySelector('#cfRetry').click()")
        assert n==ev("mapStats.pages.length")
        assert ev("mapStats.peak<=4 && mapStats.maxQueries<=2")
        assert not errors,errors
        print("PASS prefetch promotion, back/forward, stale filter, locale, profile, file-read protection, scoped mock install, retry and rate limiting")
    finally:
        p.close()

if __name__=="__main__":
    with ui.sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        report={"chromium":browser.version,"environment":"Mock IPC, Linux, 1362x842, 407 synthetic maps, 180 ms search, 10 ms icon, 48x48 synthetic PNG, native-language summaries"}
        for remote in [False,True]:
            for ver,path in zip(["D4","D5"],sys.argv[1:3]):
                report[ver+("-managed" if remote else "-local")]=bench(browser,path,ver,remote)
                Path(sys.argv[3]).write_text(json.dumps(report,indent=2))
        races(browser,sys.argv[2])
