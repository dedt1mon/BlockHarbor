"""Run with Playwright and the same launcher fixtures as r402_bulk.py."""
import os
from r402_bulk import FIXTURE, SETTLE, setup, expect, sync_playwright


OBSERVE = """() => {
    window.flashes=[];
    window.edits=[];
    const watched='#modEmpty,#visualEmpty,#mapStatus,#worldStatus,#mediaEmpty,#diagRecords';
    new MutationObserver(()=>{
        for(const node of document.querySelectorAll(watched)){
            if(node.offsetWidth && /Читаем|Загружаем/.test(node.textContent))
                flashes.push(node.textContent);
        }
    }).observe(document.body,{subtree:true,attributes:true,childList:true,characterData:true});
    for(const key of ['mods','visual','worlds']) {
        const orig=mock[key];
        mock[key]=async(id,op)=>{
            if (op.action==='rename'||op.action==='trash'){
                edits.push(op);
                return {restore:'world-token'};
            }
            if(['list','installedWorlds','datapacks'].includes(op.action))
                await new Promise(ok=>setTimeout(ok,30));
            return orig(id,op);
        };
    }
}"""

MEASURE = """root=>{
    const row=root.firstElementChild.getBoundingClientRect();
    return [root.scrollHeight>root.clientHeight,row.x,row.width,root.clientWidth];
}"""


def check_inventory(browser):
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate

    def check_width(root, search, query):
        rows=q(root+' > *')
        expect(rows).to_have_count(40)
        ev(SETTLE)
        full=q(root).evaluate(MEASURE)
        q(search).fill(query)
        expect(rows).to_have_count(1)
        ev(SETTLE)
        short=q(root).evaluate(MEASURE)
        assert full[0] and not short[0] and full[1:]==short[1:], (root,full,short)
        q(search).fill('')
        expect(rows).to_have_count(40)
        print('PASS',root,query,full[1:],flush=True)

    try:
        expect(q('#classicWelcome')).to_be_visible()
        ev(FIXTURE)
        ev(OBSERVE)
        q('.addition-grid [data-kind=mods]').click()
        check_width('#modRows','#modFilter','Mod 10')
        shaders=q('#addonTabs [data-kind=shaderpacks]')
        resources=q('#addonTabs [data-kind=resourcepacks]')
        shaders.click()
        check_width('#visualRows','#visualFilter','shader10')
        resources.click()
        check_width('#visualRows','#visualFilter','resource10')
        q('#addonTabs [data-open-page=maps]').click()
        check_width('#mapRows','#mapSearch','Island 10')
        row=q('#mapRows .map-local').first
        for style,label in [('pencil','Переименовать'),('trash','Удалить')]:
            button=row.locator('button.tool.'+style)
            button.hover()
            assert button.evaluate("el=>getComputedStyle(el,'::after').content") in ("none","normal")
            expect(button).to_have_attribute('aria-label',label)
            expect(button).to_have_text('')
            expect(button.locator('svg')).to_be_visible()
        row.locator('.map-edit').click()
        field=row.locator('.map-name')
        original=field.input_value()
        field.fill('Draft')
        row.locator('.map-cancel').click()
        expect(row.locator('strong')).to_have_text(original)
        row.locator('.map-edit').click()
        field.fill('Harbor')
        row.locator('.map-save').click()
        expect(row.locator('strong')).to_have_text('Harbor')
        row.locator('.trash').click()
        expect(q('#mapUndo button')).to_be_enabled()
        assert ev('edits')==[dict(action='rename',world=original,name='Harbor'),
                             dict(action='trash',world=original)]
        q('#addonTabs [data-open-page=worlds]').click()
        q('#dataWorld').select_option(value='Island 0')
        expect(q('#dataRows > *')).to_have_count(40)
        assert not ev('flashes'),ev('flashes')
        print('PASS map actions and fast reads',flush=True)
        ev("""()=>{
            window.dispatchEvent(new Event("blur")); // External change invalidates the prepared read.
            const read=mock.visual;
            mock.visual=async(id,op)=>{
                if(op.action==='list' && op.kind==='shader')
                    await new Promise(ok=>{window.resumeShader=ok});
                return read(id,op);
            };
        }""")
        shaders.click()
        expect(q('#visualEmpty')).to_contain_text('Читаем')
        resources.click()
        expect(q('#visualRows > *').first).to_contain_text('resource')
        ev('resumeShader()')
        p.wait_for_timeout(100)
        expect(q('#visualRows > *').first).to_contain_text('resource')
        expect(q('#visualEmpty')).to_be_hidden()
        assert not errors,errors
        print('PASS slow reads and tab races',flush=True)
    finally:
        p.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv('CHROMIUM'),
                                ignore_default_args=['--hide-scrollbars']) as browser:
            check_inventory(browser)
