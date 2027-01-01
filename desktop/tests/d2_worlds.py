"""Chromium with synthetic worlds. The archive/lock/rollback tests run in bh_core."""
import os
from r402_bulk import FIXTURE, setup, expect, sync_playwright
from ui import snapshot

WORLDS = """()=>{
    const original=mock.worlds;
    window.actions=[];
    let backups=[], deleted=[]; window.binIDs=()=>deleted.map(e=>e.id);
    mock.worlds=async(id,op)=>{
        if (op.action==="worldBackups") {
            if (op.world==="Island 0") return {deleted:[...deleted,{world:"Island 1",id:"other",created:1711000000000}],backups:[...backups,
                {world:"Island 1",id:"other",created:1711000000000,bytes:1024,kind:"manual"}]};
            return {locked:true,backups:[
                {world:"Island 1",id:"other",created:1711000000000,bytes:1024,kind:"manual"}]};
        }
        if(op.action==="backup" || op.action==="restoreWorld" || op.action==="removeBackup" || op.action==="returnBackup"){
            actions.push({id,...op});
            if (op.action==="removeBackup"){
                deleted.push(...backups.filter(e=>e.world===op.world && e.id===op.backup));
                backups=backups.filter(e=>e.world!==op.world || e.id!==op.backup);
            }
            if (op.action==="returnBackup") {
                backups.push(...deleted.filter(e=>e.world===op.world && e.id===op.backup));
                deleted=deleted.filter(e=>e.world!==op.world || e.id!==op.backup);
            }
            if (op.action==="restoreWorld"){
                backups.unshift({world:"Island 0",id:"Safety",created:1711000000100,bytes:4000,kind:"restore"});
            }
            if (op.action==="backup") backups.push({
                world:"Island 0",id:"ABC",created:1711000000000,bytes:4194304,kind:"manual"});
            return true;
        }
        return original(id,op);
    };
}"""


def exercise(browser, width, height, dpi):
    os.environ["SCALE_FACTOR"]=str(dpi)
    page, errors=setup(browser,classic=True)
    page.set_viewport_size(dict(width=width,height=height))
    q, ev=page.locator,page.evaluate
    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(FIXTURE)
        ev(WORLDS)
        q(".addition-grid [data-kind=mods]").click()
        q("#addonTabs [data-open-page=maps]").click()
        row=q("#mapRows .map-local").first
        for style,label in (("map-edit","Переименовать"),("trash","Удалить")):
            button=row.locator("."+style)
            button.hover()
            assert button.evaluate("e=>getComputedStyle(e,'::after').content")== "none"
            expect(button).to_have_attribute("aria-label",label)
            assert button.evaluate("e=>getComputedStyle(e).borderTopWidth")=="1px"
        toggle=row.locator(".map-backups")
        toggle.click()
        panel=row.locator(".world-copies")
        expect(panel).to_contain_text("Для этого мира пока нет копий.")
        expect(panel.locator(".copy-choose")).to_have_count(0)
        expect(toggle).to_be_hidden()
        create=row.locator(".copy-create")
        close=row.locator(".copy-close")
        expect(create.locator("svg")).to_have_count(1)
        expect(close.locator("svg")).to_have_count(1)
        assert create.bounding_box()['x']<close.bounding_box()['x']
        close.click()
        expect(toggle).to_be_visible()
        expect(panel).to_have_count(0)
        toggle.click()
        create.click()
        choose=panel.locator(".copy-choose")
        expect(choose).to_have_count(1)
        expect(panel).to_contain_text("4 МиБ")
        expect(panel.locator("[role=status]")).to_be_hidden()
        expect(choose.locator("svg")).to_have_count(1)
        remove=panel.locator(".copy-remove")
        expect(remove.locator("svg")).to_have_count(1)
        assert panel.locator(".copy-line").evaluate("e=>getComputedStyle(e).borderTopWidth")=="0px"
        assert panel.evaluate("e=>getComputedStyle(e).borderTopWidth")=="1px"
        snapshot(page,f"d4-world-list-{dpi}")
        remove.click()
        expect(choose).to_have_count(0)
        expect(panel.locator(".copy-bin,details,.copy-return")).to_have_count(0)
        expect(q("dialog[open],.copy-check,.copy-apply")).to_have_count(0)
        assert ev("actions.at(-1)")==dict(id="1",action="removeBackup",world="Island 0",backup="ABC")
        close.click()
        toggle.click()
        expect(create).to_be_enabled()
        expect(panel.locator(".copy-bin,details,.copy-return,.copy-choose")).to_have_count(0)
        assert ev("binIDs()")==["ABC"]
        snapshot(page,f"d8-world-empty-{dpi}")
        create.click()
        expect(choose).to_have_count(1)
        assert ev("binIDs()")==["ABC"]
        assert row.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
        page.keyboard.press("Escape")
        expect(toggle).to_be_visible()
        other=q("#mapRows .map-local").nth(1)
        other.locator(".map-backups").click()
        expect(q(".world-copies")).to_have_count(1)
        expect(other.locator(".copy-choose")).to_be_disabled()
        expect(other.locator(".copy-create")).to_be_disabled()
        expect(other.locator(".copy-remove")).to_be_disabled()
        expect(other.locator("[role=status]")).to_be_hidden()
        snapshot(page,f"d4-world-locked-{dpi}")
        toggle.click()
        expect(choose).to_be_enabled()
        ev("()=>{job={playing:true,id:'1',kind:'launch'};renderControls()}")
        expect(choose).to_be_disabled()
        expect(create).to_be_disabled()
        expect(remove).to_be_disabled()
        expect(panel.locator("[role=status]")).to_be_hidden()
        ev("()=>{job=null;renderControls()}")
        expect(choose).to_be_enabled()
        choose.click()
        expect(choose).to_have_count(2)
        expect(q("dialog[open],.copy-check,.copy-apply")).to_have_count(0)
        expect(panel).to_contain_text("Перед восстановлением")
        expect(panel.locator("[role=status]")).to_be_hidden()
        expect(panel).not_to_contain_text("Мир восстановлен")
        snapshot(page,f"d4-world-restored-{dpi}")
        assert ev("actions")==[dict(id="1",action="backup",world="Island 0",live=False),
                dict(id="1",action="removeBackup",world="Island 0",backup="ABC"),
                dict(id="1",action="backup",world="Island 0",live=False),
                dict(id="1",action="restoreWorld",world="Island 0",backup="ABC")]
        assert not errors, errors
        print("PASS inline world actions",width,height,dpi,flush=True)
    finally:
        page.close()


if __name__=="__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
            for dimensions in [(1280,780,1),(940,620,1.25),(690,490,1.5)]:
                exercise(browser,*dimensions)
