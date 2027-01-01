"""Development UI with synthetic profiles, PNGs and saves only.

Set SCREENSHOTS to preserve PNGs and SCALE_FACTOR for one specific DPI.
Baseline capture only: BH_UI_DIR=<.../4.0.8/ui> BH_LAYOUT_REFERENCE=1.
The setup here intercepts every request. This is not a game or Steam test.
"""
import json
import os
from r402_bulk import FIXTURE, SETTLE, expect, setup, sync_playwright
from ui import snapshot

REFERENCE = os.getenv("BH_LAYOUT_REFERENCE") == "1"
# The fixture deliberately separates list completion, next-frame rendering
# and artwork decode. Count a row only after geometry and its title agree.
DATA = """() => {
    const original=mock.visual, world=mock.worlds, mod=mock.mods;
    const wait=ms=>new Promise(ok=>setTimeout(ok,ms));
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=64;
    canvas.getContext("2d").fillRect(0,0,64,64);
    const png=canvas.toDataURL();
    mock.counts={resource:0,shader:0};
    mock.home=async id=>({id,counts:{mods:40,shaderpacks:40,resourcepacks:40,
        diagnostics:1,datapacks:40,maps:40}});
    mock.skins=async()=>({name:"Harbor_Fox",account:"test",items:Array.from(
      {length:30},(_,i)=>({id:"skin"+i,invalid:true,name:"Skin "+i}))});
    mock.coop=async()=>({connected:false,guests:[],role:"idle",phase:"off",
      visits:[],friends:[],rooms:[]});
    mock.mods=async(id,op)=>{
        if(op.action==="localIcon"){await wait(65); return png;}
        return mod(id,op);
    };
    mock.visual=async(id,op)=>{
        if(op.action==="list"){
            mock.counts[op.kind]++;
            await wait(op.kind==="resource"?140:40);
        }
        return original(id,op);
    };
    mock.worlds=async(id,op)=>{
        if (op.action==="mapCatalog") return {managed:false,catalog:Array.from({length:60},
          (_,k)=>({project:"Adventure "+k,author:"Author",category:"adventure",size:314159,key:"k"+k}))};
        return world(id,op);
    };
}"""

CSS = """e=>{const c=getComputedStyle(e);
return [c.fontSize,c.lineHeight,c.paddingInline,c.borderWidth,c.backgroundColor,c.color]}"""
RECT = """e=>{const rect=e.getBoundingClientRect(), svg=e.querySelector("svg");
    const c=getComputedStyle(e), i=getComputedStyle(svg);
    return [rect.width,rect.height,c.padding,c.borderWidth,c.borderRadius,i.strokeWidth,i.width,i.height]}"""
READY = """async selector=>{
    const now=performance.now(), rows=document.querySelector(selector);
    const pane=rows.closest(".inventory-scroll") || rows;
    await new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok)));
    const r=pane.getBoundingClientRect();
    const shown=Array.from(rows.children).filter(node=>{
        const b=node.getBoundingClientRect();
        return b.width>0 && b.top<r.bottom-1 && b.bottom>r.top+1;
    });
    const ready=shown.length && shown.every(row=>row.innerText.trim());
    const hit=document.elementFromPoint(r.x+r.width/2,Math.min(innerHeight-2,r.y+16));
    return {ready:!!ready,count:shown.length,pane:pane.clientHeight,scroll:pane.scrollHeight,
        settledFrameMs:Math.round(performance.now()-now),visibleHit:!!hit&&pane.contains(hit),
        mainOverflow:document.querySelector("main").scrollHeight-document.querySelector("main").clientHeight};
}"""


def test(browser, dpr):
    os.environ["SCALE_FACTOR"] = str(dpr)
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate
    metrics = []
    failures = []

    def check(value, msg):
        if not value:
            failures.append(msg)

    def photo(name):
        ev(SETTLE)
        snapshot(p, f'{"reference" if REFERENCE else "dev"}-layout-{dpr}-{name}')

    def cycle(root, fixed, count=40):
        expect(q(root + " > *")).to_have_count(count)
        pane = q(root)
        for width, height in [(1060,680), (1664,970), (1180,720), (1800,1060), (1280,780)]:
            p.set_viewport_size(dict(width=width, height=height))
            facts = ev(READY, root)
            metrics.append(dict(root=root, width=width, **facts))
            check(facts["ready"] and facts["visibleHit"] and facts["mainOverflow"] <= 1,
                  (root, width, facts))
            initial = q(fixed).bounding_box()
            pane.evaluate('e=>{const v=e.closest(".inventory-scroll")||e;v.scrollTop=v.scrollHeight}')
            end = ev(READY, root)
            check(initial == q(fixed).bounding_box() and end["ready"], (root, "interrupted", end))
            pane.evaluate('e=>{const v=e.closest(".inventory-scroll")||e;v.scrollTop=0}')

    def pinned(root, fixed):
        before = q(fixed).bounding_box()
        scroll = q(root).evaluate("""v=>{v.scrollTop=v.scrollHeight;return [v.scrollTop,
            document.querySelector("main").scrollHeight-document.querySelector("main").clientHeight]}""")
        ev(SETTLE)
        check(scroll[0]>0 and scroll[1]<=1 and before==q(fixed).bounding_box(),(root,scroll))

    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(FIXTURE)
        ev(DATA)
        ev('Classic.inventoryCount("1","diagnostics",1)')
        diagnostics = q(".addition-grid [data-home-page=diagnostics] small")
        expect(diagnostics).to_have_text("1")
        positive = diagnostics.evaluate(CSS)
        other = q(".addition-grid [data-kind=mods] small").evaluate(CSS)
        check(positive[:5] == other[:5] and positive[-1] != other[-1], ("counter",positive,other))
        photo("home")
        ev('Classic.inventoryCount("1","diagnostics",0)')
        check(diagnostics.evaluate(CSS) == other, "zero warning")
        q("aside [data-view=builds]").click()
        cycle("#library","#buildBatch")
        star = q("#library .star").first
        album = q("#library .image").first
        check(star.evaluate(RECT)==album.evaluate(RECT), "icon button sizes")
        p.mouse.move(10,10)
        base = star.evaluate(CSS)[-1]
        star.hover()
        ev(SETTLE)
        over = star.evaluate(CSS)[-1]
        check(over!=base,("star hover",base,over))
        photo("favorites")
        album.hover()
        ev(SETTLE)
        check(album.evaluate(CSS)[-1]==over, "album hover")
        star.click()
        expect(q("#library .star").first).to_have_attribute("aria-pressed","true")
        q("#onlyFavorites").click()
        expect(q("#onlyFavorites")).to_have_attribute("aria-pressed","true")
        q("#onlyFavorites").click()
        q("aside [data-view=home]").click()
        q(".addition-grid [data-kind=mods]").click()
        cycle("#modRows","#modBatch")
        standard = q("#modAll").bounding_box()["height"]
        for kind in ("shader","resource"):
            selector = f'#addonTabs [data-kind={kind}packs]'
            ev('''sel=>{
              const button=document.querySelector(sel);
              button.addEventListener("click",()=>{mock.start=performance.now()},true);
            }''',selector)
            q(selector).click()
            expect(q("#visualRows .mod-row").first).to_contain_text(kind+"0")
            ready = ev("""()=>performance.now()-mock.start""")
            p.wait_for_function("""()=>document.querySelector('#visualRows [data-local-icon-ready="1"] img')?.naturalWidth>0""")
            artwork = ev("""()=>performance.now()-mock.start""")
            print("visual",kind,"content_ms",int(ready),"first_cover_ms",int(artwork), flush=True)
            check(ev("kind=>mock.counts[kind]",kind)==1,(kind,"redundant scan"))
            cycle("#visualRows","#visualBatch")
            photo(kind)
            q("#visualBrowse").click()
            check("40" in q("#visualMine").inner_text(),kind+" catalog count")
            q("#visualMine").click()
        q("#addonTabs [data-open-page=maps]").click()
        cycle("#mapRows","#mapBatch")
        q("#mapBrowse").click()
        expect(q("#mapRows .map-catalog")).to_have_count(20)
        check("40" in q("#mapManage").inner_text(), "map count")
        check(q("#mapRows").evaluate(CSS)[4]=="rgba(0, 0, 0, 0)", "map surface")
        cycle("#mapRows","#mapTools",20)
        photo("maps")
        q("#addonTabs [data-open-page=worlds]").click()
        expect(q("#dataWorld option")).to_have_count(41)
        expect(q("#dataBrowse")).to_be_disabled()
        expect(q("#dataAdd")).to_be_disabled()
        photo("data-select")
        expect(q("#worldStatus")).to_contain_text("Выбери мир")
        q("#dataWorld").select_option("Island 0")
        cycle("#dataRows","#dataBatch")
        q("#dataBrowse").click()
        check("40" in q("#dataManage").inner_text(),"data count")
        check(not q("#dataRequirement").is_visible(),"available world")
        q("#dataManage").click()
        ev('MediaGallery.open(active().id)')
        expect(q("#mediaAll")).to_be_enabled()
        check(q("#mediaAll").bounding_box()["height"]==standard,"gallery pick-all")
        pinned("#mediaBody","#mediaAll")
        q("aside [data-view=skins]").click()
        expect(q("[data-remove]").first).to_be_visible()
        check(q("[data-remove]").first.evaluate("b=>b.classList.contains('danger')"), "skin delete")
        photo("profile")
        pinned("#skins","#characterCard")
        q("aside [data-view=coop]").click()
        expect(q(".coop-forms")).to_be_visible()
        # Stress only presentation. This mock is not a simulated Steam handshake.
        ev("""()=>{const root=document.querySelector("#coopDetails") || document.querySelector("#coop");
          for(let i=0;i<80;i++){const p=document.createElement("p");p.textContent="Player "+i;root.append(p)}}""")
        photo("coop")
        if q("#coopDetails").count():
            pinned("#coopDetails",".coop-forms")
        else:
            failures.append("missing multiplayer scroll area")
        q("aside [data-view=settings]").click()
        ev(SETTLE)
        check(not ev('document.querySelector("main").hasAttribute("data-single-flow")'),"settings flow")
        print("resize",dpr,json.dumps(metrics),flush=True)
        print("checks",dpr,failures,"errors",errors,flush=True)
        assert REFERENCE or not (failures or errors), (failures, errors)
    finally:
        p.close()


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as browser:
        for scale in ([float(os.environ["SCALE_FACTOR"])] if "SCALE_FACTOR" in os.environ else [1, 1.25, 1.50]):
            test(browser,scale)
