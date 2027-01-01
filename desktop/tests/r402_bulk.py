"""Regression test for stationary bulk actions. Run with desktop/tests/ui.py and mock.js.
Set BH_UI_DIR to an absolute path to exercise the bundled UI or a previous release.
"""
import os
from ui import expect, setup, sync_playwright


FIXTURE = """async () => {
    const many = make => Array.from({length:40}, (_, i) => make(i));
    const profiles = many(i => ({id:String(i + 1), name:'Сборка '+i, version:'1.21.1',
                                loader:'fabric', installed:true, favorite:false}));
    Object.assign(mock.state,{profiles,active:'1',nickname:'Harbor_Fox'});
    const files = (label, ext, enabled=true) => many(i => ({
        file:label+i+ext, name:label+i, description:'', version:'1.0', enabled,
        ids:['test_'+i], sha512:'fixture'+i, size:3000, bytes:3000, format:'48',
        issues:[], warnings:[], selected:false, folder:false
    }));
    const empty = {hits:[],total:0};
    mock.mods = async (id,op) => op.action==='list'
        ? {items: files('Mod ','.jar'), canUndo:false} : empty;
    mock.visual = async (id,op) => op.action==='list'
        ? {items: files(op.kind,'.zip',op.kind!=='shader'), canUndo:false,
           shaderMod:'Iris', warnings:[]} : empty;
    mock.worlds = async (id,op) => {
        switch(op.action){
            case 'installedWorlds': return {worlds:many(i=>({name:'Island '+i,folder:'Island '+i,saveId:id+'-Island '+i,version:'1.21.1'}))};
            case 'datapackTarget': return {folder:op.world,saveId:id+'-'+op.world,locked:false};
            case 'mapCatalog': return {catalog:[],managed:false};
            case 'mapIcons': return {icons:{}};
            case 'datapacks': return files('Data ','.zip');
            default: return empty;
        }
    };
    const invoke=window.__TAURI_INTERNALS__.invoke;
    const png=document.createElement('canvas').toDataURL().split(',')[1];
    window.__TAURI_INTERNALS__.invoke=async(cmd,args,...rest)=>{
        if(cmd!=='media') return invoke(cmd,args,...rest);
        const op=args.op;
        if(op.kind==='preview')return {png};
        const items=op.removed?[]:Array.from({length:24},(_,i)=>({
            image:{name:'Shot-'+i+'.png',token:String(i),batch:''},size:42,modified:123456
        }));
        return {items,total:items.length,page:0,pages:1};
    };
    await update();
    await document.fonts.ready;
}"""


CASES = [
    ('builds', '#buildAll', '#buildDelete', '#library'),
    ('mods', '#modAll', '#modDisable', '#modRows'),
    ('shaderpacks', '#visualAll', '#visualEnable', '#visualRows'),
    ('resourcepacks', '#visualAll', '#visualDisable', '#visualRows'),
    ('maps', '#mapAll', '#mapRemove', '#mapRows'),
    ('worlds', '#dataAll', '#dataDisable', '#dataRows'),
    ('media', '#mediaAll', '#mediaDelete', '#mediaGrid'),
]

SETTLE = '() => new Promise(ok => requestAnimationFrame(() => requestAnimationFrame(() => ok(true))))'
MEASURE = """all=>{
    const bar=all.closest('.addon-batch,.gallery-controls');
    const buttons=[...bar.querySelectorAll('button')].filter(el=>el.offsetWidth);
    const rects=buttons.map(b=>{
        const {x,y,width,height}=b.getBoundingClientRect();
        return [b.id,x,y,width,height];
    });
    const covered=buttons.filter(b=>{
        const {x,y,width,height}=b.getBoundingClientRect();
        return !b.contains(document.elementFromPoint(x+width/2,y+height/2));
    }).map(b=>b.id);
    return {rects,covered};
}"""


def drag_select(page, root, button):
    # The scroll owner can be a nested list. Holding the pointer down while
    # turning the wheel should still extend the selection to newly visible rows.
    first = page.locator(root + " > *").first
    rect = first.bounding_box()
    mouse = page.mouse
    mouse.move(rect["x"] + 6, rect["y"] + 30)
    mouse.down()
    try:
        mouse.wheel(0, 325)
        expect(page.locator(root + " .is-picked").nth(1)).to_be_visible(timeout=3500)
        mouse.move(rect["x"] + 6, page.viewport_size["height"] - 4)
        expect(page.locator(root + " .is-picked").nth(12)).to_be_visible(timeout=3500)
    finally:
        mouse.up()
    assert not button.evaluate(MEASURE)['covered']
    print("PASS drag selection", root, flush=True)


def exercise(browser, width, height, dpr, scale):
    os.environ['SCALE_FACTOR'] = str(dpr)
    page, errors = setup(browser, classic=True)
    page.set_viewport_size(dict(width=width, height=height))
    q, ev = page.locator, page.evaluate
    failures = []
    try:
        expect(q('#classicWelcome')).to_be_visible()
        ev(FIXTURE)
        q('aside [data-view=settings]').click()
        q('#typeScale').select_option(str(scale) + '%')
        assert ev('devicePixelRatio') == dpr
        for section, select, action, root in CASES:
            if section == 'builds':
                q('aside [data-view=builds]').click()
            elif section == 'mods':
                q('aside [data-view=home]').click()
                q('.addition-grid [data-kind=mods]').click()
            elif section == 'media':
                ev('MediaGallery.open(active().id)')
            elif section in ('shaderpacks', 'resourcepacks'):
                q('#addonTabs [data-kind=' + section + ']').click()
            else:
                q('#addonTabs [data-open-page=' + section + ']').click()
            if section == 'worlds':
                q('#dataWorld').select_option(value='Island 0')
            all_items = q(select)
            expect(all_items).to_be_enabled()
            all_items.click()
            expect(q(action)).to_be_enabled()
            expect(all_items).to_have_attribute('aria-pressed', 'true')
            ev(SETTLE)
            initial = all_items.evaluate(MEASURE)
            first = q(root + ' > *').first
            top = first.bounding_box()['y']
            x, y = first.evaluate("""row=>{
                const r=row.getBoundingClientRect();
                return [r.left+r.width/2,Math.min(innerHeight-12,r.top+r.height/2)];
            }""")
            page.mouse.move(x, y)
            page.mouse.wheel(0, 325)
            page.wait_for_function(
                '([sel,y])=>document.querySelector(sel).firstElementChild.getBoundingClientRect().top<y-20',
                arg=[root, top], timeout=3500)
            ev(SETTLE)
            middle = all_items.evaluate(MEASURE)
            page.mouse.wheel(0, 40000)
            page.wait_for_function(
                'sel=>document.querySelector(sel).lastElementChild.getBoundingClientRect().bottom<=innerHeight+1',
                arg=root, timeout=3500)
            ev(SETTLE)
            end = all_items.evaluate(MEASURE)
            if initial['covered'] or initial != middle or initial != end:
                failures.append((section, initial, middle, end))
            print(section, [round(x['rects'][0][2], 1) for x in (initial, middle, end)],
                  'scrolled', round(top - first.bounding_box()['y']), flush=True)
            if not end['covered']:
                all_items.click()
                expect(q(action)).to_be_disabled()
                if dpr == 1 and section in ('builds', 'mods', 'media'):
                    page.mouse.move(x, y)
                    page.mouse.wheel(0, -40000)
                    page.wait_for_function(
                        '([sel,y])=>Math.abs(document.querySelector(sel).firstElementChild.getBoundingClientRect().top-y)<1',
                        arg=[root, top], timeout=3500)
                    drag_select(page, root, all_items)
        assert not errors, errors
        assert not failures, failures
        print(f'PASS {width}x{height}, DPR {dpr}, text {scale}%')
    finally:
        page.close()


if __name__ == '__main__':
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
            for case in [(1280,780,1,100),(1024,700,1.25,120),(800,600,1.5,150),(680,440,1.25,150)]:
                exercise(browser,*case)
