"""R55 settings with a deterministic quota, no access to Windows operations."""
import os
from ui import setup, expect, snapshot, sync_playwright

def exercise(browser):
    page, errors=setup(browser,classic=True)
    q,ev=page.locator,page.evaluate
    page.set_default_timeout(8500)
    expect(q("#home")).to_be_visible()
    ev("""() => {
      window.__BH_DESK=true;
      const bridge=window.__TAURI_INTERNALS__, original=bridge.invoke;
      const mb=2**20;
      window.stat={total:14232*mb,capacity:512*1024*mb,free:157728*mb,
        instances:9734*mb,count:7,deletedCount:2,cache:486*mb,runtimes:342*mb,
        logs:18*mb,removed:0,token:"review",locked:false,skipped:0,removedIds:[]};
      window.calls55=[];window.wizard=0;
      bridge.invoke=async(cmd,args,...rest)=>{
        if(cmd==="desk"){
          if(args.op?.kind==="uninstall"){
            wizard++;
            if(window.failWizard) throw Error("unavailable");
            return new Promise(r=>window.resolveWizard=r);
          }
          return {installed:true,fonts:[],installationDirectory:"D:/Games"}[args.op?.kind];
        }
        if(cmd!=="storage") return original(cmd,args,...rest);
        const op=args.op;
        calls55.push(op);
        if(window.storageError) throw window.storageError;
        if(window.pause55) await new Promise(r=>window.resume55=r);
        if(op.action==="clean"){
           stat.removed=stat[op.category]; stat[op.category]=0;stat.total-=stat.removed;
        }else if(op.action!=="stats") throw Error("Unexpected storage action");
        return structuredClone(stat);
      };
    }""")
    q("[data-view=settings]").click()
    expect(q("#classicConfig [data-pref-tab]")).to_have_count(4)
    expect(q("#removeDev")).to_be_hidden()
    assert ev("calls55.length")==0
    q("#settingsStorageTab").click()
    expect(q("#storagePanel")).to_be_visible()
    expect(q("#storageCount")).to_have_text("7")
    expect(q("#storageCache")).to_be_enabled()
    expect(q("#storageCacheSize")).to_contain_text("486")
    expect(q("#storageReclaim")).to_contain_text("846")
    expect(q("#storageMeter")).to_be_visible()
    assert ev("calls55")==[{"action":"stats"}]
    expect(q("#storageDelete,#storageTrash,#storageRefresh,#storageVerify,#storageCountInput,#storageExpected")).to_have_count(0)
    expect(q("#storagePanel")).not_to_contain_text("Удалить все сборки")
    expect(q("#storageInstaller")).to_have_text("Деинсталлятор")
    expect(q("#removeDev")).to_be_enabled()
    page.wait_for_function(r"""() => {
        const [r,g,b]=getComputedStyle(document.querySelector("#removeDev")).color.match(/\d+/g).map(Number);
        return r>g && r>b;
    }""")
    snapshot(page,"r55-storage")
    expect(q("#storageDialog,#storageWarning,#storageConfirm")).to_have_count(0)
    assert q("#removeDev").get_attribute("aria-haspopup") is None
    ev("window.failWizard=true")
    q("#removeDev").click()
    expect(q("#importIssue")).to_contain_text("Не удалось открыть деинсталлятор")
    expect(q("#removeDev")).to_be_enabled()
    assert ev("wizard")==1
    ev("window.failWizard=false")
    q("#removeDev").dblclick()
    page.wait_for_function("!!window.resolveWizard")
    expect(q("dialog:modal")).to_have_count(0)
    expect(q("#removeDev")).to_be_disabled()
    expect(q("#storageCache")).to_be_disabled()
    ev("removeDev.click()")
    assert ev("wizard")==2
    ev("resolveWizard()")
    expect(q("#storageCache")).to_be_enabled()
    # The mock doesn't actually close this WebView after launching the wizard.
    expect(q("#removeDev")).to_be_disabled()
    ev("removeDev.click()")
    assert ev("wizard")==2
    assert ev("calls55.length")==1
    ev("window.pause55=true")
    q("#storageCache").click()
    expect(q("#storagePanel")).to_have_attribute("aria-busy","true")
    expect(q("#storageLogs")).to_be_disabled()
    q("#settingsGeneralTab").click()
    expect(q("#storagePanel")).to_be_hidden()
    q("#settingsStorageTab").click()
    ev("pause55=false;resume55()")
    expect(q("#storagePanel")).to_have_attribute("aria-busy","false")
    assert ev("calls55.map(op=>op.action)")==["stats","clean","stats"]
    expect(q("#storageCache")).to_be_disabled()
    for key in ["Runtimes","Logs"]:
        q("#storage"+key).click()
        expect(q("#storage"+key)).to_be_disabled()
    assert ev("calls55.filter(c=>c.action==='clean').map(c=>c.category)")==["cache","runtimes","logs"]
    print("PASS lazy disk scan, independent cleanup buttons, direct Windows wizard launch, retry and double-click guard",flush=True)
    def reopen():
        q("#settingsGeneralTab").click()
        q("#settingsStorageTab").click()
    ev("Object.assign(stat,{cache:111,runtimes:null,capacity:null,free:null,skipped:3,locked:true})")
    reopen()
    expect(q("#storageLocked")).to_be_visible()
    expect(q("#storageCache")).to_be_disabled()
    expect(q("#removeDev")).to_be_disabled()
    expect(q("#storageUnverified")).to_have_count(0)
    expect(q("#storageSkipped")).to_contain_text("3")
    expect(q("#storageMeter")).to_be_hidden()
    ev("stat.locked=false")
    # Lock expiry from the core alone, without a page change or a click.
    expect(q("#storageCache")).to_be_enabled()
    expect(q("#storageRuntimes")).to_be_disabled()
    ev("window.storageError='STORAGE_BUSY'")
    q("#storageCache").click()
    expect(q("#storageLocked")).to_be_visible()
    ev("""window.storageError=null;Object.assign(stat,{locked:false,capacity:2**40,free:2**38,token:'new',runtimes:1234,skipped:0})""")
    expect(q("#storageRuntimes")).to_be_enabled()
    expect(q("#storageCacheSize")).to_contain_text("111")
    # A busy cleanup must never be repeated automatically.
    assert ev("calls55.filter(c=>c.action==='clean').length")==4
    ev("window.storageError='STORAGE_FAILED'")
    reopen()
    expect(q("#storageStatus")).to_have_attribute("data-error","")
    expect(q("#importIssue")).to_contain_text("Операция не завершена")
    expect(q("#storageCache")).to_be_disabled()
    ev("window.storageError=null; stat.count=8; window.dispatchEvent(new Event('focus'))")
    expect(q("#storageCount")).to_have_text("8")
    expect(q("#storageStatus")).to_be_hidden()
    expect(q("#storageCache")).to_be_enabled()
    labels=set()
    for lang in ev("Object.keys(Coop.locales)"):
        ev("code=>BlockHarborLanguage.set(code)",lang)
        labels.add(q("#storageHeading").inner_text())
        for width in (1280,960,720,480):
            page.set_viewport_size({"width":width,"height":810})
            ev("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
            bad=ev("""() => [...document.querySelectorAll('#storagePanel, #storagePanel button, #storagePanel .storage-row,#storagePanel .storage-overview')].filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+2).map(e=>[e.id||e.className,e.scrollWidth,e.clientWidth])""")
            assert not bad,(lang,width,bad)
            if width==480 and lang in ("ru","de","ar"):
                snapshot(page,"r55-compact-"+lang)
    assert len(labels)==10,labels
    ev("BlockHarborLanguage.set('ru')")
    assert ev("calls55.every(c=>['clean','stats'].includes(c.action))")
    assert not errors, errors
    print("PASS 40 layouts, unavailable quota, auto recovery on unlock, re-entry, focus, no automatic cleanup replay",flush=True)
    page.close()

if __name__=="__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"),headless=True) as browser:
            exercise(browser)
