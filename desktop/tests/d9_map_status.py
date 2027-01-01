"""D9 maps. Offline IPC doubles, synthetic receipts and in-memory trash only."""
import os
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, snapshot, sync_playwright

BRIDGE = """() => {
  const original=mock.worlds;
  const key=n=>n.toString(16).padStart(128,"0");
  const games=["1.21.1"];
  const projects=["Amber","Birch"].map((project,i)=>({
    id:11+i,project,author:"Builder",allowed:true,category:"parkour",size:8192,
    summary:"Город у подножия горы.",downloads:244,key:key(i+1)
  }));
  const save=(name,extra={})=>({folder:name,name,saveId:"dir-"+name,version:games[0],...extra});
  const state=window.d9maps={calls:[],removed:[],worlds:[
    save("Renamed",{mapKey:key(1),curseProject:11,curseFile:120}),
    save("Birch",{mapKey:key(99),curseProject:13,curseFile:121})
  ]};
  mock.worlds=async(id,op)=>{
    switch(op.action){
      case "mapCatalog": return {managed, catalog:managed?[]:projects};
      case "installedWorlds": return {worlds:id==="1"?structuredClone(state.worlds):[]};
      case "curseAccess": return {configured:true};
      case "curseSearch": return {items:projects.map(({key,...row})=>row),total:2,more:false};
      case "curseFiles": {
        const first=op.project===11?120:150;
        return {items:[0,1,2,3].map(i=>({id:first+i,release:(i%3)+1,name:"Edition "+(first+i),
          size:8192,versions:games,compatible:true,allowed:true})),more:false};
      }
      case "downloadCatalogMap":
      case "installCurse": {
        state.calls.push({id,...op});
        await new Promise(resolve=>{state.finish=resolve});
        const result=save("Added",managed?{
          mapKey:key(3),curseProject:op.project,curseFile:op.file
        }:{mapKey:op.key});
        state.worlds.push(result);
        return structuredClone(result);
      }
      case "trash":
        state.removed.push(op.world);
        state.worlds=state.worlds.filter(w=>w.folder!==op.world);
        return {restore:"opaque-1"};
      default: return original(id,op);
    }
  };
}"""


def check(browser, managed, width):
    page, errors = setup(browser, classic=True)
    q, ev = page.locator, page.evaluate
    mode = "managed" if managed else "bundled"
    page.set_viewport_size(dict(width=width, height=842))
    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev("v=>window.managed=v", managed)
        ev(FIXTURE.replace("await update();", "(" + BRIDGE + ")();await update();"))
        q(".addition-grid [data-kind=mods]").click()
        q("#addonTabs [data-open-page=maps]").click()
        q("#mapBrowse").click()
        projects = q("#mapRows .cf-project" if managed else "#mapRows .map-catalog")
        expect(projects).to_have_count(2)
        amber = projects.filter(has_text="Amber")
        birch = projects.filter(has_text="Birch")
        target = amber if managed else birch
        button = target.locator(".btn.main")
        arrow = target.locator("[data-versions]")

        def installed(control):
            expect(control).to_be_disabled()
            expect(control).to_contain_text("Установлено")
            assert control.evaluate("""b=>b.textContent.includes("✓") || !!b.querySelector("svg") ||
                getComputedStyle(b, "::before").content.includes("✓")"""), control.inner_html()

        def available(control):
            expect(control).to_be_enabled()
            expect(control).to_have_text("Установить")

        def choose(file_id):
            expect(arrow).to_be_enabled()
            arrow.click()
            q(f"#catalogChoices [data-version='{file_id}']").click()
            expect(target).to_have_attribute("data-picked", str(file_id))

        def geometry():
            ev(SETTLE)
            elements = [target, button, arrow] if managed else [target, button]
            return [el.bounding_box() for el in elements]

        def same_layout(before):
            after = geometry()
            for a, b in zip(before, after):
                assert all(abs(a[k]-b[k]) < 1 for k in a), (before, after)

        # Renamed world has the exact receipt. "Birch" is just a title match.
        available(birch.locator(".btn.main"))
        if managed:
            # The unexpanded selector resolves the actual preferred release.
            installed(button)
            arrow.hover()
            page.wait_for_timeout(250)
            assert arrow.evaluate("""b=>{
                const s=getComputedStyle(b);
                return s.borderTopWidth==='1px' && s.borderTopColor!=='rgba(0, 0, 0, 0)' &&
                    s.borderTopColor===s.borderLeftColor;
            }""")
            choose(120)
        else:
            expect(projects.locator("[data-versions]")).to_have_count(0)
        installed(amber.locator(".btn.main"))
        amber.locator(".btn.main").evaluate("b=>b.click()")
        before = geometry()
        if managed:
            choose(121)
            available(button)
            same_layout(before)
            choose(120)
            installed(button)
            choose(121)
            available(button)
        assert not ev("d9maps.calls.length")
        button.evaluate("b=>{b.click(); b.click()}")
        page.wait_for_function("()=>!!d9maps.finish")
        expect(button).to_be_disabled()
        same_layout(before)
        button.evaluate("b=>b.click()")
        assert ev("d9maps.calls.length") == 1
        request = ev("d9maps.calls[0]")
        assert request["id"] == "1", request
        if managed:
            assert (request["project"], request["file"]) == (11, 121), request
        else:
            assert (request["project"], request["key"]) == ("Birch", f"{2:0128x}"), request
        ev("()=>d9maps.finish()")
        installed(button)
        same_layout(before)
        button.evaluate("b=>b.click()")
        if managed:
            choose(122)
            available(button)
            choose(121)
            installed(button)
        snapshot(page, f"d9-maps-{mode}-{width}")
        q("#mapManage").click()
        added = q("#mapRows > *").filter(has_text="Added")
        added.locator(".map-controls .trash").click()
        expect(added).to_have_count(0)
        expect(q("#mapUndo button")).to_be_enabled()
        assert ev("d9maps.removed") == ["Added"]
        q("#mapBrowse").click()
        if managed:
            choose(121)
        available(button)
        if managed:
            choose(120)
        installed(amber.locator(".btn.main"))
        assert ev("d9maps.calls.length") == 1
        ev("async()=>{mock.state.active='2';await update();}")
        q("#mapBrowse").click()
        if managed:
            choose(120)
        available(amber.locator(".btn.main"))
        assert not errors, errors
        print("PASS", mode, width, "exact identity, click guard, geometry, install, trash, profile")
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as browser:
        for managed in (False, True):
            for width in (1362, 810):
                check(browser, managed, width)
