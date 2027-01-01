"""Simulated native map API. No access keys, downloads, or real worlds."""
import os
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, snapshot, sync_playwright

MAPS = """() => {
    const worlds=mock.worlds;
    window.filesRequested=[];
    mock.worlds=async (id,op)=>{
        switch(op.action) {
          case "mapCatalog": return {catalog:[],managed:true};
          case "curseAccess": return {configured:true};
          case "curseSearch": return {items:Array.from({length:20},(_,i)=>({
            id:1+i+(op.offset||0),project:"Town "+(i+1),author:"Builder",allowed:i!==2,
            summary:"Приморский город с ратушей и парком на острове.",downloads:127})),
            total:40,more:!op.offset};
          case "curseFiles": {
            const base={id:120,name:"Город",versions:["1.21.1"],release:1,size:11200,
                        compatible:true,allowed:true};
            return {
              items:[
                ...Array.from({length:12},(_,i)=>({...base,id:120+i+op.offset,release:i%3+1,
                     name:"Town 1."+i+" "+"VersionName".repeat(16)})),
                {...base,id:200,compatible:false},
                {...base,id:201,versions:["1.21"]},
                {...base,id:202,allowed:false},
                base
              ],more:!op.offset
            };
          }
          case "installCurse": filesRequested.push(op);return null;
          default: return worlds(id,op);
        }
    };
}"""


def check(browser,width,height=760):
    p,errors=setup(browser, classic=True)
    q,ev=p.locator,p.evaluate
    p.set_viewport_size({"width":width,"height":height})
    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(FIXTURE.replace("await update();", "("+MAPS+")(); await update();"))
        q(".addition-grid [data-kind=mods]").click()
        q("#addonTabs [data-open-page=maps]").click()
        q("#mapBrowse").click()
        rows=q("#mapRows .cf-project")
        expect(rows).to_have_count(20)
        if height<700:
            q("#cfOrder").select_option("6")
            expect(q("#mapRows")).not_to_have_attribute("aria-busy","true")
        first=rows.first
        toggle=first.locator("[data-versions]")
        install=first.locator(".btn.main")
        expect(rows.nth(2).locator("[data-versions]")).to_be_disabled()
        expect(rows.nth(2).locator(".btn.main")).to_have_count(0)
        def layout():
            return [el.bounding_box() for el in (first,rows.nth(1),first.locator(".version-summary"),first.locator(".map-controls"))]
        ev(SETTLE)
        before=layout()
        assert toggle.get_attribute("aria-label") and toggle.bounding_box()["width"]<44
        assert abs(install.bounding_box()["height"]-toggle.bounding_box()["height"])<1
        assert abs(install.bounding_box()["x"]+install.bounding_box()["width"]-toggle.bounding_box()["x"])<1
        toggle.press("ArrowDown")
        menu=first.locator("#catalogChoices")
        expect(menu).to_be_focused()
        expect(menu.locator("[role=option]")).to_have_count(13)
        assert before==layout(),(before,layout())
        expect(toggle).to_be_hidden()
        expect(install).to_be_hidden()
        expect(menu.locator("[data-recommended]")).to_have_attribute("data-version","120")
        assert abs(menu.bounding_box()["width"]-before[-1]["width"])<1
        assert menu.bounding_box()["x"]>=before[-2]["x"]+before[-2]["width"]
        assert menu.evaluate("b=>b.clientHeight===3*b.firstElementChild.offsetHeight && b.scrollHeight>b.clientHeight")
        # The whole list can still be clipped by its outer pane even
        # when all three rows fit inside the listbox itself.
        assert menu.evaluate("""el=>{
            const rect=el.getBoundingClientRect();
            return [rect.y+2,rect.bottom-2].every(y=>el.contains(document.elementFromPoint(rect.x+rect.width/2,y)));
        }""")
        assert q("#cfNext").bounding_box()["height"]==36
        assert q("#cfBack").bounding_box()["height"]==36
        expect(first.locator(".cf-summary")).to_be_visible()
        snapshot(p,"map-versions-"+str(width))
        p.keyboard.press("End")
        p.keyboard.press("Enter")
        expect(menu.locator("[data-version='prev']")).to_have_count(1)
        menu.locator("[data-version='141']").click()
        expect(toggle).to_be_focused()
        expect(first).to_have_attribute("data-picked","141")
        assert not ev("filesRequested")
        assert layout()==before
        toggle.click()
        expect(menu.locator("[aria-selected=true]")).to_have_attribute("data-version","141")
        rows.nth(1).locator("[data-versions]").click()
        expect(menu).to_have_count(0)
        expect(q("#catalogChoices")).to_have_count(1)
        p.keyboard.press("Escape")
        expect(q("#catalogChoices")).to_have_count(0)
        install.click()
        p.wait_for_function("filesRequested.length===1")
        assert ev("filesRequested[0].file===141 && filesRequested[0].project===1")
        q("#cfNext").click()
        expect(first).to_have_attribute("data-project","21")
        expect(q("#mapRows .inline-pin")).to_have_count(0)
        expect(q("#mapRows [data-picked]")).to_have_count(0)
        q("#cfBack").click()
        expect(first).to_have_attribute("data-project","1")
        if height<700:
            expect(q("#cfOrder")).to_have_value("6")
            assert ev("""()=>{
              const main=document.querySelector("main"), pane=document.querySelector("#mapRows");
              return main.hasAttribute("data-single-flow") && pane.scrollHeight<=pane.clientHeight+1;
            }""")
        assert not errors,errors
        print("PASS simulated paged map file selection",width)
    finally:
        p.close()


if __name__=="__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as browser:
        for width in (1362,1280,810):
            check(browser,width)
        check(browser,680,670)
