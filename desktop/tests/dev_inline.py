"""Exercise both inline selectors with the real DOM. Runs entirely on mock IPC.
Set SCREENSHOTS to collect before/after evidence. For 4.0.8 use --baseline
and point BH_UI_DIR to its desktop/ui without changing the original tree.
"""
import os
import sys

from r402_bulk import FIXTURE, SETTLE
from ui import expect, open_create, setup, snapshot, sync_playwright

BASELINE = "--baseline" in sys.argv
CATALOG = """() => {
    const hits=Array.from({length:20},(_,i)=>({
        id:"workshop"+i,title:"Workshop "+i,author:"DedTimon",
        description:"Набор блоков для уютной деревни у реки. Каменные дорожки, фонари и деревянные мосты.",
        downloads:9999+i
    }));
    const rows=type=>{
        const loader={shader:"iris",resource:"minecraft",data:"datapack"}[type] || "fabric";
        const versions=Array.from({length:28},(_,i)=>({
            id:"release"+i,name:"Workshop "+(28-i),number:"2.0."+(28-i)+(i===2?"-"+"version".repeat(16):""),
            kind:["beta","release","alpha"][i%3],games:["1.21.1"],loaders:[loader],
            date:i===0?"2026-12-03T10:30:00Z":"2026-12-01T10:30:00Z",
            size:20000,sha512:(i===1?"a":"b").repeat(128)
        }));
        return [...versions,{...versions[0],id:"wrong-game",games:["1.21"]},
            {...versions[0],id:"wrong-loader",loaders:["forge"]}, versions[0]];
    };
    const send=(op,type,other)=>{
        if(["search","warm","shelf"].includes(op.action))return {hits,total:60};
        if(op.action==="versions"){
            let versions=rows(type);
            if(op.project==="workshop1") versions=versions.filter(v=>v.kind!=="release");
            return {versions};
        }
        if (op.action==="list" && type!=="data")
            return other().then(list=>{
                Object.assign(list.items[0],{project:"workshop0",size:20000,enabled:true,
                    sha512:"a".repeat(128)});
                return list;
            });
        if(["plan","remote","catalog"].includes(op.action)) {
            window.installRequests.push({type,project:op.project,version:op.version});
            return null;
        }
        return other();
    };
    const mods=mock.mods,visual=mock.visual,worlds=mock.worlds;
    window.installRequests=[];
    mock.mods=async(id,op)=>send(op,"mod",()=>mods(id,op));
    mock.visual=async(id,op)=>send(op,op.kind,()=>visual(id,op));
    mock.worlds=async(id,op)=>send(op,"data",()=>worlds(id,op));
    mock.packs=async op=>send(op,"pack",()=>null);
}"""
LOADERS = """() => {
    const invoke = window.__TAURI_INTERNALS__.invoke;
    window.__TAURI_INTERNALS__.invoke=async(cmd,args,...rest)=>cmd==="loaders" &&
        args.loader==="fabric" ? Array.from({length:60},(_,i)=>"0.17."+i)
        : invoke(cmd,args,...rest);
}"""
FORM = """() => {
    const rect=selector=>document.querySelector(selector).getBoundingClientRect();
    const panel=rect("#editorChoices"), form=rect("#editor"), save=rect("#save");
    const controls=Array.from(document.querySelectorAll("#versions .pair select")).filter(s=>s.offsetWidth);
    const bottoms=controls.map(s=>s.getBoundingClientRect().bottom);
    const list=document.querySelector("#editorChoices");
    return [
        Math.max(...bottoms)<=panel.top,
        panel.bottom<=save.top,
        save.bottom<=form.bottom+1,
        form.top>=0 && form.bottom<=innerHeight+1,
        panel.left>=form.left && panel.right<=form.right,
        !controls.some(s=>s.matches(":open")),
        document.activeElement===list,
        list.clientHeight===4*list.firstElementChild.offsetHeight+8,
        list.scrollHeight>list.clientHeight,
        !document.querySelector("#legacyPicker")
    ]
}"""
CARD = """row=>{
    const box=o=>{const {x,y,width,height}=o.getBoundingClientRect();return [x,y,width,height]};
    const menu=row.querySelector("#catalogChoices");
    const parent=row.parentElement;
    return {
        rect:box(row), scroll:parent.scrollTop, title:box(row.querySelector("h3")),
        summary:box(row.querySelector(".version-summary")), sibling:box(row.nextElementSibling),
        count:menu?.childElementCount,
        painted:menu?.clientHeight/menu?.firstElementChild.offsetHeight,
        rail:menu && menu.offsetWidth===menu.parentElement.clientWidth &&
          (row.closest("#packHits") ?
            !row.querySelector(".version-slot").getClientRects().length &&
            row.querySelector(".pack-head").getBoundingClientRect().bottom<=menu.getBoundingClientRect().top :
            row.querySelector(".version-summary").getBoundingClientRect().right<=menu.getBoundingClientRect().left) &&
          menu.getBoundingClientRect().right<=row.getBoundingClientRect().right &&
          menu.getBoundingClientRect().bottom<=row.getBoundingClientRect().bottom &&
          [...menu.parentNode.parentNode.querySelectorAll(":scope > button")].every(b=>b.offsetWidth===0) &&
          (row.closest("#packHits") ? row.querySelector(".version-summary p").clientHeight===0 :
           row.querySelector(".version-summary p").clientHeight>0 &&
           getComputedStyle(row.querySelector(".version-summary")).visibility==="visible"),
        slot:menu && menu.clientHeight<menu.scrollHeight &&
             menu.parentElement.clientHeight>=menu.offsetHeight &&
             !row.querySelector(":popover-open") && !row.querySelector("select:open")
    };
}"""


def check_tick(page):
    selected=page.locator("#editorChoices [aria-selected=true]")
    expect(selected).to_have_css("box-shadow","none")
    expect(selected).to_have_css("background-color","rgba(0, 0, 0, 0)")
    assert selected.evaluate("""e=>{
        const mark=getComputedStyle(e,"::after"),style=getComputedStyle(e);
        const end=e.lastElementChild.getBoundingClientRect().right+
            parseFloat(style.gap)+parseFloat(mark.width)+parseFloat(style.paddingRight);
        return mark.content.includes("✓") && Math.abs(e.getBoundingClientRect().right-end)<1;
    }""")


def editor(page, label):
    q, ev = page.locator, page.evaluate
    ev(LOADERS)
    open_create(page)
    q("#loader").select_option("fabric")
    expect(q("#loaderVersion option")).to_have_count(60)
    ev(SETTLE)
    compact = q("#editor").bounding_box()["height"]
    for name in ("game", "loaderVersion"):
        field = q("#" + name)
        before = field.input_value()
        field.click()
        ev(SETTLE)
        snapshot(page, label + "-" + name)
        if BASELINE:
            field_top = field.bounding_box()["y"]
            top = field.locator(".picker-list").bounding_box()["y"]
            print(label, name, "popup", top, "field", field_top,
                  "dialog", q("#editor").bounding_box(), "up", top < field_top)
            page.keyboard.press("Escape")
            continue
        assert all(checks := ev(FORM)), (label, name, checks)
        check_tick(page)
        assert field.evaluate("e=>getComputedStyle(e,'::picker-icon').transform")=="matrix(-1, 0, 0, -1, 0, 0)"
        if name=="game":
            types=ev("""()=>['release','snapshot','old_beta','old_alpha'].map(type=>{
                const tag=document.querySelector('#editorChoices [data-type="'+type+'"] span');
                return [tag.textContent,getComputedStyle(tag).color];
            })""")
            assert len({i[0] for i in types})==len({i[1] for i in types})==4,types
            if label.endswith("100"):
                for channel in ("snapshot","old_alpha"):
                    ev("""type=>{
                      const menu=document.getElementById('editorChoices');
                      menu.scrollTop=menu.querySelector('[data-type="'+type+'"]').offsetTop-72;
                    }""",channel)
                    snapshot(page,label+"-"+channel)
        assert q("#editor").bounding_box()["height"] > compact
        page.keyboard.press("End")
        assert ev("document.getElementById('editorChoices').scrollTop>0")
        page.keyboard.press("Escape")
        expect(q("#editorChoices")).to_have_count(0)
        expect(field).to_be_focused()
        expect(field).to_have_value(before)
        assert abs(q("#editor").bounding_box()["height"] - compact) < 1
    if not BASELINE:
        q("#loaderVersion").press("Enter")
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        expect(q("#loaderVersion")).to_have_value("0.17.59")
        expect(q("#editorChoices")).to_have_count(0)
        q("#loaderVersion").click()
        q("#editorChoices [data-version='0.17.12']").click()
        expect(q("#loaderVersion")).to_have_value("0.17.12")
        expect(q("#loaderVersion")).to_be_focused()
        q("#game").click()
        q("#loader").click()
        expect(q("#editorChoices")).to_have_count(1)
        expect(q("#loader")).to_have_attribute("aria-expanded", "true")
        check_tick(page)
        snapshot(page,label+"-loader")
        short="""e=>[e.clientHeight,e.scrollHeight,e.clientWidth,e.offsetWidth-2,
                       e.firstElementChild.offsetHeight,e.childElementCount]"""
        for count in (4,2,1):
            if count<4:
                q("#loader").evaluate("(s,n)=>s.length=n",count)
            menu=q("#editorChoices")
            expect(menu.locator("[role=option]")).to_have_count(count)
            ch,sh,cw,ow,rh,n=menu.evaluate(short)
            assert ch==sh==rh*n+8 and cw==ow,(ch,sh,cw,ow,rh,n)
        page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(q("#editor")).to_be_hidden()


def catalog(page, label, kind):
    q, ev = page.locator, page.evaluate
    prefix = "visual" if kind in ("shader", "resource") else kind
    q("#" + prefix + "Browse").click()
    if prefix == "pack":
        q("#packLoader").select_option("fabric")
        q("#packGame").select_option("1.21.1")
    root = q("#" + prefix + "Hits")
    expect(root).not_to_have_attribute("aria-busy", "true")
    row = root.locator("[data-project]").first
    toggle = row.locator(".pack-version,[data-versions]")
    expect(toggle).to_be_visible()
    ev(SETTLE)
    if kind=="pack" and not BASELINE:
        expect(toggle).to_contain_text("★ 2.0.27")
        expect(root.locator(".pack-version").nth(1)).to_have_text("★ 2.0.28 · Бета")
        snapshot(page,label+"-recommend")
    if kind in ("mod","shader","resource") and not BASELINE:
        expect(row.locator(".btn")).to_be_disabled()
        expect(row.locator(".btn")).to_contain_text("Установлено")
        expect(row.locator(".btn svg")).to_have_count(1)
    before = row.evaluate(CARD)
    toggle.click()
    ev(SETTLE)
    if BASELINE:
        if kind == "pack":
            expect(row.locator(".pack-choices:popover-open")).to_be_visible()
        else:
            q("#" + prefix + "Version").click()
        snapshot(page, label + "-" + kind)
        print(label, kind, "before", before["rect"], "after", row.evaluate(CARD)["rect"],
              "popovers", ev("document.querySelectorAll(':popover-open').length"))
        page.keyboard.press("Escape")
        if kind != "pack":
            page.keyboard.press("Escape")
        return
    menu = row.locator("#catalogChoices")
    expect(menu.locator("[role=option]")).to_have_count(28)
    expect(menu).to_be_focused()
    ev(SETTLE)
    current = row.evaluate(CARD)
    for key in ("rect", "scroll", "title", "summary", "sibling"):
        if kind=="pack" and key=="summary":
            assert current[key]==[0,0,0,0]
            continue
        assert current[key] == before[key], (label, kind, key, before[key], current[key])
    assert current["slot"] and current["rail"] and current["painted"]==(5 if kind=="pack" else 3), current
    for suffix in ("Prev","Next"):
        pager=q("#"+prefix+suffix)
        expect(pager).to_be_visible()
        assert pager.bounding_box()["height"]==36
        assert pager.is_disabled()==(suffix=="Prev")
    expect(toggle).to_be_hidden()
    expect(menu.locator("[data-recommended]")).to_have_attribute("data-version","release1")
    expect(menu.locator("[data-recommended] .recommend-star")).to_have_text("★")
    snapshot(page, label + "-" + kind)
    page.keyboard.press("End")
    assert menu.evaluate("s=>s.scrollTop>0")
    assert row.evaluate(CARD)["scroll"] == before["scroll"]
    page.keyboard.press("Escape")
    expect(toggle).to_be_focused()
    expect(row.locator(".btn").first).to_be_visible()
    expect(menu).to_have_count(0)
    assert row.evaluate(CARD)["summary"]==before["summary"]
    toggle.click()
    expect(menu.locator("[role=option]")).to_have_count(28)
    row.locator("[role=option][data-version='release0']").click()
    expect(row).to_have_attribute("data-picked", "release0")
    if kind=="pack":
        expect(toggle).to_have_text("2.0.28 · Бета")
    else:
        expect(row.locator(".inline-pin")).to_contain_text("2.0.28")
        expect(row.locator(".btn")).to_be_enabled()
        expect(row.locator(".btn")).to_have_text("Установить")
    assert row.evaluate(CARD)["rect"]==before["rect"]
    expect(toggle).to_be_focused()
    assert not ev("window.installRequests"), ev("window.installRequests")
    toggle.click()
    expect(menu.locator("[aria-selected=true]")).to_have_attribute("data-version","release0")
    root.locator("[data-project]").nth(1).locator(".pack-version,[data-versions]").click()
    expect(root.locator("#catalogChoices")).to_have_count(1)
    expect(menu).to_have_count(0)
    page.keyboard.press("Escape")
    # A request changing compatible parameters invalidates the old card.
    old = row.element_handle()
    q("#" + prefix + "Order").select_option("downloads")
    page.wait_for_function("card => !card.isConnected", arg=old)
    expect(root.locator("[data-picked]")).to_have_count(0)
    expect(q("#catalogChoices")).to_have_count(0)
    assert not ev("window.installRequests")


def run(browser, width, height, scale):
    os.environ["SCALE_FACTOR"] = str(scale)
    page, errors = setup(browser, classic=True)
    page.set_viewport_size({"width":width,"height":height})
    q, ev = page.locator, page.evaluate
    label = ("base" if BASELINE else "dev") + f"-{width}-{height}-{int(scale*100)}"
    try:
        expect(q("#classicWelcome")).to_be_visible()
        editor(page, label)
        if height > 500:
            ev(FIXTURE.replace("await update();", "(" + CATALOG + ")(); await update();"))
            catalog(page, label, "pack")
            q("aside [data-view=home]").click()
            q(".addition-grid [data-kind=mods]").click()
            catalog(page, label, "mod")
            q("#modManage").click()
            for kind in ("shader","resource"):
                q("#addonTabs [data-kind="+kind+"packs]").click()
                catalog(page, label, kind)
                q("#visualMine").click()
            q("#addonTabs [data-open-page=worlds]").click()
            q("#dataWorld").select_option("Island 0")
            catalog(page, label, "data")
            if not BASELINE:
                toggle=q("#dataHits [data-versions]").first
                toggle.click()
                expect(q("#catalogChoices [role=option]")).to_have_count(28)
                page.keyboard.press("End")
                page.keyboard.press("Enter")
                assert not ev("window.installRequests")
                q("#dataHits .mod-options .btn").first.click()
                page.wait_for_function("window.installRequests.length===1")
                assert ev("window.installRequests[0].version") == "release27"
        assert not errors, errors
        print("PASS inline choices",label)
    finally:
        page.close()


if __name__=="__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as browser:
        for dims in [(1362,842,1),(1280,780,1),(980,650,1.25),(1600,940,1.5),(810,450,1.5)]:
            run(browser,*dims)
