"""D3: the network fallback must stay bounded while the shelf changes."""
import ui,os

with ui.sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
    p,errors=ui.setup(browser,classic=True)
    p.wait_for_function("()=>typeof model!=='undefined' && !!model")
    p.evaluate("""()=>{
      for(const k of ['Translator','LanguageDetector'])
        Object.defineProperty(window,k,{value:undefined,configurable:true});
      window.stats={active:0,peak:0,requests:[],jobs:[]};
      mock.packs=async op=>{
        if(op.action!=='translate')return {hits:[],total:0};
        stats.requests.push(op.token);
        stats.peak=Math.max(stats.peak,++stats.active);
        const result=await new Promise(resolve=>stats.jobs.push(()=>resolve('Перевод '+op.token)));
        stats.active--;return result;
      };
      const table=document.createElement('section');
      Object.assign(table.style,{position:'fixed',top:'40px',left:'20px',background:'#fff',zIndex:'99999'});
      document.body.append(table);
      window.cards=Array.from({length:9},(_,i)=>{
        const node=document.createElement('div');
        table.append(node);
        CatalogCopy.bind(node,{description:'Adds new blocks for testing '+(i%8)+'.',translationToken:'row'+i%8},{kind:'mod'});
        return node;
      });
    }""")
    p.wait_for_function("()=>stats.jobs.length>=2")
    assert p.evaluate("stats.requests.length")==2
    p.evaluate("""()=>{
       for(const card of cards.slice(4,8)) card.remove();
       stats.jobs.splice(0).forEach(complete=>complete());
    }""")
    p.wait_for_function("()=>stats.jobs.length>=2")
    p.evaluate("stats.jobs.splice(0).forEach(complete=>complete())")
    p.wait_for_function("()=>cards.filter(n=>n.isConnected).every(n=>n.textContent.includes('Перевод'))")
    assert p.evaluate("stats.peak===2&&stats.requests.length===4&&new Set(stats.requests).size===4"),p.evaluate('stats.requests')
    p.reload()
    p.wait_for_function("()=>typeof model!=='undefined' && !!model")
    assert p.evaluate("""()=>{
      const n=document.createElement('p');document.body.append(n);
      CatalogCopy.bind(n,{description:'Adds new blocks for testing 0.'},{kind:'mod'});
      return n.textContent.includes('Перевод row0')
    }""")
    assert not errors,errors
    print("PASS native translation queue ≤2 concurrent, stale rows excluded, identical requests merged and pagehide cache restored")
