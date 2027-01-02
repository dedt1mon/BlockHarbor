"""Development 4.2.0. No user worlds, external API or real disk writes.
Exercise assembled snapshots, native metadata changes and out-of-order replies.
"""
import os
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, sync_playwright


SCANS = r"""()=>{
    const revision={mods:"1",shader:"1",resource:"1",worlds:"1",data:"1"};
    const trace=window.inventoryTest={revision,reads:[],bad:[],checks:0,icons:0};
    const delay=ms=>new Promise(ok=>setTimeout(ok,ms));
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=12;
    const icon=canvas.toDataURL();
    for(const cmd of ["mods","visual","worlds"]){
        const original=mock[cmd];
        mock[cmd]=async(id,op)=>{
            if (op.action==="inventoryRevision") {
                trace.checks++;
                return {...revision};
            }
            if (op.action==="localIcon") {trace.icons++;return icon;}
            const data=await original(id,op);
            if(!["list","installedWorlds","datapacks"].includes(op.action))return data;
            const key=op.action==="datapacks"?"data":op.kind||cmd;
            const items=data.worlds||data.items||data;
            const stamp=revision[key];
            trace.reads.push([id,key,stamp,op.world]);
            for (const [i,item] of items.entries()) {
                const text=key+"-r"+stamp+"-"+i;
                item.name=text;
                if (key==="data") item.file=text+".zip";
            }
            if (trace.hold===key) {
                trace.hold=null;
                await new Promise(ok=>{trace.release=ok});
            } else await delay(65);
            return data;
        };
    }
    const observer=new MutationObserver(changes=>{
        for (const {target} of changes) {
            if (!target.children.length) continue;
            const labels=Array.from(target.children,node=>node.querySelector("strong")?.textContent);
            const first=labels[0]?.split("-").slice(0,2).join("-");
            if (labels.length!==40 || labels.some((label,i)=>!label?.startsWith(first+"-"+i)))
                trace.bad.push([target.id,labels]);
        }
    });
    for (const sel of ["#modRows","#visualRows","#mapRows","#dataRows"])
        observer.observe(document.querySelector(sel),{childList:true});
}"""


def run(browser):
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate

    def change(kind, revision):
        ev("""([kind,stamp])=>{
            inventoryTest.revision[kind]=stamp;
            window.dispatchEvent(new Event('focus'));
        }""", [kind, revision])

    def ready(root, name):
        rows = q(root+" > *")
        expect(rows).to_have_count(40)
        expect(rows.last.locator("strong")).to_contain_text(name+"-39")
        ev(SETTLE)

    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(FIXTURE)
        ev(SCANS)
        q(".addition-grid [data-kind=mods]").click()
        ready("#modRows", "mods-r1")
        expect(q("#modRows [data-local-icon-ready] img").first).to_be_visible()
        ev("""()=>{inventoryTest.hold='mods';}""")
        change("mods", "2")
        p.wait_for_function("()=>!!inventoryTest.release")
        ready("#modRows", "mods-r1")
        change("mods", "3")
        ready("#modRows", "mods-r3")
        ev("inventoryTest.release()")
        ready("#modRows", "mods-r3")
        for kind in ("shader", "resource", "shader"):
            q("#addonTabs [data-kind="+kind+"packs]").click()
            ready("#visualRows", kind+"-r1")
            expect(q("#visualRows [data-local-icon-ready] img").first).to_be_visible()
            if kind=="shader":
                if ev("!!inventoryTest.same"):
                    assert ev("inventoryTest.same===document.querySelector('#visualRows > *')")
                ev("()=>{inventoryTest.same=document.querySelector('#visualRows > *')}")
        change("shader", "2")
        ready("#visualRows", "shader-r2")
        q("#addonTabs [data-open-page=maps]").click()
        ready("#mapRows", "worlds-r1")
        ev("window.dispatchEvent(new Event('blur'))")
        change("worlds", "2")
        ready("#mapRows", "worlds-r2")
        q("#addonTabs [data-open-page=worlds]").click()
        expect(q("#dataAdd")).to_be_disabled()
        q("#dataWorld").select_option("Island 0")
        ready("#dataRows", "data-r1")
        # No focus/blur or tab switch. Polling should also detect this edit.
        ev("inventoryTest.revision.data='2'")
        ready("#dataRows", "data-r2")
        assert q("#dataWorld").input_value()=="Island 0"
        assert not ev("inventoryTest.bad"), ev("inventoryTest.bad")
        assert not errors, errors
        print("PASS complete lists, stale reply discarded, thumbnail reuse, focus and live edits, save selected")
    finally:
        p.close()


if __name__=="__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as browser:
        run(browser)
