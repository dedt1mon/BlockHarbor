import os
from d2_worlds import WORLDS, FIXTURE
from ui import setup, sync_playwright, expect, snapshot
with sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
 p,errors=setup(browser,classic=True)
 q,ev=p.locator,p.evaluate
 expect(q("#classicWelcome")).to_be_visible()
 ev(FIXTURE);ev(WORLDS)
 q(".addition-grid [data-kind=mods]").click()
 q("#addonTabs [data-open-page=maps]").click()
 q('.map-local .map-backups').first.click()
 q('.copy-create').click()
 expect(q('.copy-choose')).to_be_visible()
 ev("""()=>{
  const api=mock.worlds;
  window.commits=0;
  mock.worlds=(id,op)=>{
   if(op.action!=='restoreWorld') return api(id,op);
   ++commits;
   return new Promise((_,reject)=>window.failWorld=()=>reject('Архив повреждён.'));
  };
  const b=document.querySelector('.copy-choose');
  b.click(); b.click();
 }""")
 p.wait_for_function('()=>!!window.failWorld')
 assert ev("window.commits")==1
 expect(q('.copy-create')).to_be_disabled()
 expect(q('.copy-remove')).to_be_disabled()
 ev("()=>failWorld()")
 expect(q('#importIssue')).to_be_visible()
 expect(q('#importIssue')).to_have_text('Архив повреждён.')
 expect(q('.copy-choose')).to_be_enabled()
 expect(q('dialog[open]')).to_have_count(0)
 expect(q('.world-copies [role=status]')).to_be_hidden()
 snapshot(p,"d4-world-error")
 assert not errors,errors
 print("PASS restore error → one real notification, no extra dialog, unchanged list, commands re-enabled, duplicate suppressed")
