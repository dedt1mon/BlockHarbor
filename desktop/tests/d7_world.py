"""D7. Browser checks with disposable mock saves, no account, disk or remote APIs."""
import os

from dev_inline import CATALOG
from r402_bulk import FIXTURE
from ui import expect, setup, snapshot, sync_playwright

DATA = """
    window.one = {folder:"Island",name:"Port",saveId:"1-a",locked:false};
    window.two = {folder:"Neighbour",name:"Port",saveId:"1-b",locked:false};
    window.saves = [one];
    window.writes = [];
    const previous = mock.worlds;
    mock.worlds = async(id,op)=>{
        const rows = id==="1" ? saves : [{...one,saveId:"2-c"}];
        const row = rows.find(w=>w.folder===op.world);
        if(op.action==="installedWorlds") return {worlds:structuredClone(rows)};
        if(op.action==="datapackTarget") {
            if (!row) throw Error("missing");
            return structuredClone(row);
        }
        if(op.action==="datapacks") {
            if(window.slow && row.folder==="Island") await new Promise(r=>window.releaseScan=r);
            return [];
        }
        if(["remote","local","confirm","discard"].includes(op.action)) {
            writes.push({id,...op});
            if(op.action==="confirm" || op.action==="discard") return true;
            return {saveId:window.wrongSave ? "replacement" : row.saveId,token:"plan"};
        }
        return previous(id,op);
    };
"""
IPC = FIXTURE.replace("await update();", f"({CATALOG})(); {DATA} await update();")


def run(browser):
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate
    p.set_default_timeout(5000)
    field, browse, add = q('#dataWorld'), q('#dataBrowse'), q('#dataAdd')
    button = q('#dataHits .mod-options .btn.main').first

    def blocked():
        expect(browse).to_be_disabled()
        expect(add).to_be_disabled()

    def select(name='Island'):
        field.select_option(name)
        expect(browse).to_be_enabled()
        expect(add).to_be_enabled()

    try:
        expect(q('#classicWelcome')).to_be_visible()
        ev(IPC)
        q('.addition-grid [data-kind=mods]').click()
        q('#addonTabs [data-open-page=worlds]').click()
        expect(field.locator('option')).to_have_count(2)
        expect(field).to_have_value('')
        blocked()
        expect(q('#worldStatus')).to_contain_text('Выбери мир')
        snapshot(p, 'd7-world-unselected')
        ev('async()=>{saves=[{...one,saveId:undefined}]; await Worlds.reloadTargets("1")}')
        field.select_option("Island")
        expect(field).to_have_value('')
        blocked()
        ev('async()=>{saves=[one]; await Worlds.reloadTargets("1")}')
        select()
        field.select_option('')
        blocked()
        ev('async()=>{saves=[one,{...two,locked:true}]; await Worlds.reloadTargets("1")}')
        expect(field).to_have_value('')
        field.select_option('Neighbour')
        expect(q('#dataWorldInfo')).to_be_visible()
        blocked()
        ev('async()=>{saves=[one,two]; await Worlds.reloadTargets("1")}')
        ev('window.slow=true')
        field.select_option('Island')
        p.wait_for_function('!!window.releaseScan')
        blocked()
        field.select_option('')
        ev('window.slow=false; releaseScan()')
        blocked()
        select()
        ev('async()=>{saves=[two,one]; await Worlds.reloadTargets("1")}')
        expect(field).to_have_value('Island')
        browse.click()
        expect(button).to_be_enabled()
        ev('saves=[two]; window.dispatchEvent(new Event("focus"))')
        expect(field).to_be_visible()
        expect(field).to_have_value('')
        blocked()
        select('Neighbour')
        browse.click()
        expect(button).to_be_enabled()
        ev('saves=[{...two,saveId:"new"}]')
        button.click()
        expect(field).to_be_visible()
        blocked()
        assert ev('writes') == []
        select('Neighbour')
        ev('window.wrongSave=true')
        add.click()
        p.wait_for_function('writes.length===2')
        assert ev('writes.map(w=>w.action)') == ['local', 'discard']
        blocked()
        ev('window.wrongSave=false; writes=[]')
        select('Neighbour')
        snapshot(p, 'd7-world-selected')
        browse.click()
        button.click()
        p.wait_for_function('writes.length===2')
        records = ev('writes')
        assert [w['action'] for w in records] == ['remote', 'confirm'], records
        assert records[0]['id']=='1' and records[0]['world']=='Neighbour' and records[0]['saveId']=='new'
        q('#dataManage').click()
        ev('async()=>{saves=[]; await Worlds.reloadTargets("1")}')
        expect(field).to_be_disabled()
        blocked()
        ev('async()=>{saves=[one]; await Worlds.reloadTargets("1")}')
        select()
        ev('async()=>{mock.state.active=mock.state.home="2"; await update()}')
        expect(field).to_have_value('')
        blocked()
        expect(q('dialog[open]')).to_have_count(0)
        assert not errors, errors
        print('D7 datapack destinations passed: explicit, reset, locked, slow scan, reorder, '
              'disappeared, replaced, discarded, installed, empty, profile change')
    finally:
        p.close()


if __name__=='__main__':
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
        run(browser)
