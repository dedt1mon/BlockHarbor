"""D2 UI regressions. No access to real files, profiles, network or installer."""
import os
from ui import setup, sync_playwright, snapshot, expect
baseline = bool(os.getenv('D1_BASELINE'))
with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
    p,errors = setup(browser, classic=True)
    ev,q,wait = p.evaluate,p.locator,p.wait_for_function
    p.set_default_timeout(5300)
    wait('()=>!!model')
    ev("""async()=>{
       mock.skins=()=>({name:mock.state.nickname,items:[],renderAvailable:true});
       let test = id=>({id,name:"Island "+id,version:"1.21.1",loader:"fabric",installed:true,favorite:false});
       Object.assign(mock.state,{profiles:[test('one'),test('two')],active:'two',home:'one',nickname:''});
       mock.packs=async op=>{
         if(op.action==='local')return {format:"zip",token:"opaque",name:"Island one",version:"1.21.1",loader:"fabric",warnings:[],files:1,bytes:16};
         if(op.action==='import'){
           if(op.token!=='opaque'||op.optional)throw Error('wrong plan');
           mock.state.profiles.push({...test('three'),name:op.name});mock.state.active='three';
           return {id:'three',name:op.name};
         }
         return {hits:[],total:0};
       };
       await update(); show('home');
    }""")
    q('#play').click()
    expect(q('#nick')).to_be_focused()
    print('Play without name',q('#nick').get_attribute('aria-invalid'),flush=True)
    snapshot(p,'nickname')
    if not baseline:
        expect(q('#nick')).to_have_attribute('aria-invalid','true')
        assert q('#nick').evaluate('n=>getComputedStyle(n).borderTopColor')=='rgb(255, 84, 90)'
        expect(q('#importIssue')).to_have_text('Укажи ник в профиле игрока.')
    q('#nick').fill("ab")
    expect(q('#nick')).to_have_attribute('aria-invalid','true')
    q('#nick').fill('Alex_01')
    expect(q('#nick')).to_have_attribute('aria-invalid','false')
    q('#nick').press('Enter')
    wait("()=>model.nickname==='Alex_01'")
    assert ev('()=>model.active==="two" && model.home==="one"')
    q("aside [data-view=builds]").click()
    q("#packImport").click()
    wait("()=>!!document.querySelector('#packPlan[open]')||model.profiles.length===3")
    print('ZIP modal', q("#packPlan[open]").count(), 'profiles',ev("model.profiles.length"),flush=True)
    if baseline: q('#packPlan').evaluate('d=>d.close()')
    else:
        assert not q('dialog[open]').count()
        assert ev('model.profiles.map(p=>p.id)')==['one','two','three']
    ev("""()=>{
        window.beginBatch=(key,kind)=>{submitWork('',key,async()=>{
            for(let i=0;i<2;i++){
              mock.progress={running:true,kind,done:23,total:100,stage:'Test '+key+' #'+i};
              const ok=await foreground(kind,'',mock.progress.stage,()=>new Promise(resolve=>window.finishStep=resolve));
              if(!ok)return;
            }
        })};beginBatch("first","mods");
    }""")
    dock=q('#task')
    expect(q('#downloadPercent')).to_have_text('23%')
    snapshot(p,"transfer-open")
    p.wait_for_timeout(1150)
    ev("()=>{mock.progress.done=49;mock.progress.stage='Verifying'}")
    expect(q('#downloadPercent')).to_have_text('49%')
    q("aside [data-view=builds]").click()
    p.wait_for_timeout(1850)
    print('Auto collapse',dock.get_attribute('data-collapsed'),flush=True)
    if baseline: quit()
    expect(dock).to_have_attribute('data-collapsed','true')
    snapshot(p,'transfer-background')
    ev("()=>{beginBatch('next','visual');finishStep(true)}")
    expect(q('#stage')).to_have_text('Test first #1')
    expect(dock).to_have_attribute('data-collapsed','true')
    q('#downloadToggle').click()
    ev("()=>finishStep(true)")
    expect(q('#stage')).to_have_text('Test next #0')
    p.wait_for_timeout(3200)
    expect(dock).to_have_attribute('data-collapsed','false')
    q('#downloadToggle').click()
    ev("()=>finishStep(true)")
    expect(q('#stage')).to_have_text('Test next #1')
    expect(dock).to_have_attribute('data-collapsed','true')
    q('#downloadToggle').click()
    q('#cancel').click()
    wait("()=>mock.progress.cancelled")
    ev("()=>finishStep(false)")
    expect(dock).to_be_hidden()
    ev("()=>beginBatch('clean','packs')")
    expect(dock).to_have_attribute('data-collapsed','false')
    q('#downloadToggle').click()
    q('#downloadToggle').click()
    p.wait_for_timeout(3220)
    expect(dock).to_have_attribute('data-collapsed','false')
    ev("()=>finishStep(false)")
    expect(dock).to_be_hidden()
    ev("""()=>{show('builds');mock.packs=async op=>{
        if(op.action==='local')return {token:'bad',format:'zip',name:'Broken',warnings:[]};
        if(op.action==='import')throw 'Архив изменился.';
        if(op.action==='discard')window.discarded=op.token;
    }}""")
    q('#packImport').click()
    wait("()=>window.discarded==='bad'")
    expect(q('#importIssue')).to_have_text('Архив изменился.')
    assert ev("()=>model.profiles.length===3 && !document.querySelector('dialog[open]')")
    ev("()=>{mock.packs=async op=>null;}")
    q('#packImport').click()
    wait("()=>!job && !dispatching")
    assert ev("()=>model.profiles.length===3 && !document.querySelector('dialog[open]')")
    assert not errors,errors
    print('PASS nick validation and profile retention, direct ZIP, cancel, error and disposal, queue, progress, timers, tabs, manual intent')
