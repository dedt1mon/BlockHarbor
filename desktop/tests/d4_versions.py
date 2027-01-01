"""D7 shared in-flow versions. Local, synthetic IPC and catalogue data only."""
import os
from dev_inline import CATALOG, LOADERS
from d2_map_versions import MAPS
from r402_bulk import FIXTURE, SETTLE
from ui import expect,open_create,setup,snapshot,sync_playwright

# Inspect all three states using computed theme colours, not a hard-coded palette.
PREVIEW = """node=>{
    const menu=node.closest('[role=listbox]'),cs=getComputedStyle;
    const selected=menu.querySelector('[aria-selected=true]');
    const mark=el=>cs(el,'::after');
    const other=[...menu.children].filter(el=>el!==node && el!==selected);
    const transparent=el=>cs(el).backgroundColor==='rgba(0, 0, 0, 0)' && cs(el).boxShadow==='none';
    return {
        current:selected.dataset.version,
        candidate:node.dataset.version,
        selectedTick:mark(selected).content.includes('✓'),
        previewTick:mark(node).content.includes('✓'),
        previewColor:mark(node).color,
        label:cs(node.querySelector('bdi')).color,
        accent:mark(selected).color,
        clear:transparent(node)&&transparent(selected),
        other:other.some(el=>mark(el).content.includes('✓')),
        selectedCount:menu.querySelectorAll('[aria-selected=true]').length
    }
}"""

def check_preview(node,selected):
    result=node.evaluate(PREVIEW)
    assert result["selectedTick"] and result["previewTick"],result
    assert result["current"]==selected and result["selectedCount"]==1,result
    assert result["current"]!=result["candidate"] and result["clear"] and not result["other"],result
    assert result["accent"]==result["label"]!=result["previewColor"],result

def check_frame(menu,limit=None):
    if limit is None:
        limit = 5 if menu.evaluate("box=>!!box.closest('#packHits')") else 3
    state=menu.evaluate("""(box,limit)=>{
        const frame=box.closest('.version-frame');
        const rect=e=>e.getBoundingClientRect(), f=rect(frame), list=rect(box);
        const css=getComputedStyle(frame), rows=[...box.children];
        const visible=rows.filter(row=>rect(row).top>=list.top-.01 && rect(row).bottom<=list.bottom+.01);
        return {
            styled:css.boxShadow!=='none' && css.backgroundColor!=='rgba(0, 0, 0, 0)',
            noClose:!frame.querySelector('button'),
            width:f.width===list.width && box.scrollWidth===box.clientWidth,
            whole:box.clientHeight===rows[0].offsetHeight*Math.min(limit,rows.length),
            count:visible.length, expected:Math.min(limit,rows.length),
            scroll:box.scrollHeight>box.clientHeight,
            labelsFit:visible.every(row=>[...row.children].every(el=>rect(el).top>=rect(row).top-.01 &&
               rect(el).bottom<=rect(row).bottom+.01))
        }
    }""",limit)
    assert state["count"]==state["expected"] and state["scroll"]==(menu.locator("[role=option]").count()>limit),state
    assert all(state[k] for k in ("styled","noClose","width","whole","labelsFit")),state

def catalog(page,kind):
    q=page.locator
    prefix="visual" if kind in ("shader","resource") else kind
    maps=kind=="map"
    q("#"+prefix+"Browse").click()
    if kind=="pack":
        q("#packLoader").select_option("fabric")
        q("#packGame").select_option("1.21.1")
    root=q("#mapRows" if maps else "#"+prefix+"Hits")
    row=root.locator("[data-project]").first
    toggle=row.locator(".pack-version,[data-versions]")
    expect(toggle).to_be_visible()
    page.evaluate(SETTLE)
    height=row.bounding_box()["height"]
    toggle.click()
    menu=row.locator("#catalogChoices")
    selected="120" if maps else "release1"
    next_id="121" if maps else "release0"
    target=menu.locator(f'[data-version="{next_id}"]')
    expect(target).to_be_visible()
    check_frame(menu)
    target.hover()
    check_preview(target,selected)
    assert height==row.bounding_box()["height"]
    snapshot(page,"d7-version-"+kind)
    before=menu.bounding_box()
    page.keyboard.press("End")
    page.evaluate(SETTLE)
    check_frame(menu)
    assert before==menu.bounding_box() and menu.evaluate("box=>box.scrollTop>0")
    last=menu.locator("[data-current]")
    check_preview(last,selected)
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(toggle).to_be_focused()
    assert not row.get_attribute("data-picked")
    toggle.click()
    target.click()
    expect(row).to_have_attribute("data-picked",next_id)
    expect(menu).to_have_count(0)
    for action in ("outside","escape"):
        toggle.click()
        expect(menu.locator("[aria-selected=true]")).to_have_attribute("data-version",next_id)
        other=menu.locator(f'[data-version="{selected}"]')
        other.hover()
        check_preview(other,next_id)
        if action=="outside":
            row.locator(".pack-head h3" if kind=="pack" else ".version-summary p").first.click()
        else:
            page.keyboard.press("Escape")
            expect(toggle).to_be_focused()
        expect(menu).to_have_count(0)
        expect(row).to_have_attribute("data-picked",next_id)
        expect(toggle).to_be_visible()
        assert height==row.bounding_box()["height"]
    toggle.click()
    expect(menu).to_be_focused()
    page.keyboard.press("Tab")
    expect(menu).to_have_count(0)
    expect(row).to_have_attribute("data-picked",next_id)
    assert page.evaluate("!installRequests.length && !filesRequested.length")
    if kind in ("pack","mod"):
        # Deliberately short lists should neither reserve empty rows nor
        # scroll until the viewport limit is exceeded.
        for n in range(1,7):
            short=root.locator("[data-project]").nth(n+1)
            start=short.bounding_box()["height"]
            short.locator(".pack-version,[data-versions]").click()
            box=short.locator("#catalogChoices")
            expect(box.locator("[role=option]")).to_have_count(n)
            check_frame(box)
            assert short.bounding_box()["height"]==start
            page.keyboard.press("Escape")
            expect(box).to_have_count(0)
        print("PASS",kind,"1–6 versions, exact viewport, no extra gutter")
    print("PASS",kind,5 if kind=="pack" else 3,"whole rows, no close, preview, label and tick, outside, Escape, old choice retained")

def run(browser):
    p,errors=setup(browser,classic=True)
    p.set_viewport_size({"width":1362,"height":842})
    q,ev=p.locator,p.evaluate
    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(LOADERS)
        open_create(p)
        q("#loader").select_option("fabric")
        expect(q("#loaderVersion option")).to_have_count(60)
        for name in ["loader","game","loaderVersion"]:
            field=q("#"+name)
            old=field.input_value()
            field.click()
            listbox=q("#editorChoices")
            expect(listbox).to_be_focused()
            assert listbox.evaluate("b=>b.clientHeight===4*b.children[0].offsetHeight+8")
            candidate=listbox.locator('[aria-selected=false]:not([aria-disabled])').first
            candidate.hover()
            check_preview(candidate,old)
            expect(field).to_have_value(old)
            snapshot(p,"d7-editor-"+name)
            p.keyboard.press("Escape")
            expect(field).to_have_value(old)
            print("PASS",name,"four rows and noncommitting preview")
        q("#loaderVersion").click()
        q('#editorChoices [data-version="0.17.1"]').click()
        q("#loaderVersion").click()
        expect(q("#editorChoices [aria-selected=true]")).to_have_attribute("data-version","0.17.1")
        p.keyboard.press("Escape")
        p.keyboard.press("Escape")
        shorts=CATALOG.replace("return {versions};","""
            const n=Number(op.project.slice(8))-1;
            return {versions:n>0 && n<7 ? versions.slice(0,n) : versions};""")
        ev(FIXTURE.replace("await update();","("+MAPS+")(); ("+shorts+")(); await update();"))
        catalog(p,"pack")
        q("aside [data-view=home]").click()
        q(".addition-grid [data-kind=mods]").click()
        catalog(p,"mod")
        q("#modManage").click()
        for kind in ("shader","resource"):
            q("#addonTabs [data-kind="+kind+"packs]").click()
            catalog(p,kind)
            q("#visualMine").click()
        q("#addonTabs [data-open-page=worlds]").click()
        q("#dataWorld").select_option("Island 0")
        catalog(p,"data")
        q("#addonTabs [data-open-page=maps]").click()
        catalog(p,"map")
        assert not errors,errors
    finally:
        p.close()

if __name__=="__main__":
    with sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),ignore_default_args=["--hide-scrollbars"]) as browser:
        run(browser)
