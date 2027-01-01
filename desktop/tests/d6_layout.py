"""Offline D7 layout checks. Point BH_UI_DIR at packed D7 UI, or at D6 with
--baseline. SCREENSHOTS stores optional captures of representative open lists.
"""
import argparse
import os

from d4_versions import check_frame, check_preview
from d2_map_versions import MAPS
from dev_inline import CATALOG
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, snapshot, sync_playwright

# The first project has dozens of candidates, including long labels, one
# duplicate and incompatible files. The second fills a single viewport.
def fixture(baseline):
    limit = 5 if baseline else 3
    catalogs = CATALOG.replace('versions.filter(v=>v.kind!=="release")',
                               f'versions.slice(0,type==="pack"?5:{limit})')
    maps = MAPS.replace('length:12', f'length:op.project===2 ? {limit} : 12').replace(
        '],more:!op.offset', '],more:op.project!==2 && !op.offset')
    return FIXTURE.replace("await update();", f"({maps})(); ({catalogs})(); await update();")


KINDS = ('pack', 'mod', 'shader', 'resource', 'data', 'map')
SIZES = ((1362, 842, 100), (980, 650, 125), (680, 670, 150))

CARD = """row=>{
    const q=s=>row.querySelector(s);
    const rect=e=>{const {x,y,width,height}=e.getBoundingClientRect();return [x,y,width,height]};
    const summary=q('.version-summary'), isPack=!!row.closest('#packHits');
    const author=q('.addon-byline') || q('.pack-head small,.mod-meta,.map-copy p');
    const description=q('.cf-summary,.mod-info .version-summary p,.pack-head .version-summary p') ||
        q('.version-summary p');
    const menu=q('#catalogChoices');
    const info={
        card:rect(row), neighbour:rect(row.nextElementSibling),
        cover:rect(q('.mod-badge,.visual-icon,.pack-emblem,.map-symbol')),
        title:rect(q('h3,.map-copy strong')), author:rect(author), authorText:author.innerText,
        summary:rect(summary), description:rect(description), text:isPack ? description.textContent.split("\\n")[0] : description.textContent,
        buttons:[q('.btn.main'),q('.pack-version,[data-versions]')].map(el=>el.offsetWidth>0)
    };
    if(!menu)return info;
    const area=menu.getBoundingClientRect(), card=row.getBoundingClientRect();
    const fits=e=>{const r=e.getBoundingClientRect();return !r.height||r.bottom<=area.top+.01||
                       r.top>=area.bottom-.01||r.right<=area.left+.01||r.left>=area.right-.01};
    const item=menu.querySelector('[role=option]'), css=getComputedStyle(item);
    const options=[...menu.querySelectorAll('[role=option]')];
    const rows=options.filter(o=>{
        const r=o.getBoundingClientRect();
        return r.top>=area.top-.01 && r.bottom<=area.bottom+.01;
    });
    const colors=Array.from(new Set(options.map(e=>e.querySelector(':scope > span'))
        .filter(Boolean).map(el=>getComputedStyle(el).color)));
    info.menu={
        size:rect(menu), total:options.length, visible:rows.length,
        inside:area.left>=card.left && area.right<=card.right &&
               area.top>=card.top && area.bottom<=card.bottom,
        clear:[q('h3,.map-copy strong'),q('.mod-badge,.visual-icon,.pack-emblem,.map-symbol'),
               author,description].every(fits),
        whole:rows.every(el=>el.offsetHeight===item.offsetHeight),
        row:item.offsetHeight, font:parseFloat(getComputedStyle(item.querySelector('.release-label')).fontSize),
        inset:[parseFloat(css.paddingInlineStart),parseFloat(css.paddingInlineEnd)],
        hit:rows.every(el=>{
            const r=el.getBoundingClientRect();
            return [r.top+3,r.bottom-3].every(y=>el.contains(document.elementFromPoint(r.x+r.width/2,y)));
        }),
        ellipsis:rows.every(el=>{
            const name=el.querySelector('.release-label'), s=getComputedStyle(name);
            return name.offsetWidth>0 && (name.clientWidth>=name.scrollWidth ||
                (s.textOverflow==='ellipsis' && name.textContent.length>0 && s.overflow==='hidden'));
        }),
        tagsFit:rows.every(el=>{
            const tag=el.querySelector(':scope > span');
            return !!tag && tag.clientWidth>=tag.scrollWidth;
        }),
        installed:rows.some(el=>el.querySelector(':scope > span')?.textContent==='Установлен · Релиз'),
        numbersFit:rows.every(el=>{
            const name=el.querySelector('.release-label');
            return !/^2[.]0[.][0-9]+$/.test(name.textContent) || name.clientWidth>=name.scrollWidth;
        }),
        colours:colors.length, recommended:q('[data-recommended] .recommend-star')?.textContent,
        noGap:isPack ? area.top>=q('.pack-head').getBoundingClientRect().bottom-.01 :
              area.left>=summary.getBoundingClientRect().right-.01,
    };
    return info;
}"""


def enter(p, kind):
    q = p.locator
    if kind == 'pack':
        q('aside [data-view=builds]').click()
    elif kind == 'mod':
        q('aside [data-view=home]').click()
        q('.addition-grid [data-kind=mods]').click()
    elif kind in ('shader', 'resource'):
        q('#addonTabs [data-kind='+kind+'packs]').click()
    elif kind == 'data':
        q('#addonTabs [data-open-page=worlds]').click()
        q('#dataWorld').select_option('Island 0')
    else:
        q('#addonTabs [data-open-page=maps]').click()
    prefix = 'visual' if kind in ('shader', 'resource') else kind
    q('#'+prefix+'Browse').click()
    if kind == 'pack':
        q('#packLoader').select_option('fabric')
        q('#packGame').select_option('1.21.1')
    result = q('#mapRows' if kind=='map' else '#'+prefix+'Hits').locator('[data-project]')
    expect(result.nth(1)).to_be_visible()
    p.evaluate(SETTLE)
    return result


def check_unchanged(before, after, hidden=False):
    fields = ['card', 'neighbour', 'cover', 'author', 'authorText', 'title']
    if not hidden:
        fields.extend(['description', 'summary', 'text'])
    else:
        assert after['description'][3] == 0, after
    for key in fields:
        assert before[key] == after[key], (key, before[key], after[key])


def examine(p, row, kind, exact, label, baseline):
    toggle = row.locator('.pack-version,[data-versions]')
    menu = row.locator('#catalogChoices')
    p.mouse.move(10, 10)
    row.evaluate("r=>r.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
    p.evaluate(SETTLE)
    before = row.evaluate(CARD)
    assert all(before['buttons']) and before['text'] and before['authorText'], before
    assert all(before[field][3]>0 for field in ('author','cover','description','title')), before
    limit = 5 if kind=='pack' or baseline else 3
    if not exact:
        snapshot(p, label+'-'+kind+'-closed')
    if kind != 'pack' and not baseline:
        # These descriptions are under the old 100-character threshold
        # where the launcher appended an extra generated metadata line.
        authored = ("Приморский город с ратушей и парком на острове." if kind == "map" else
                    "Набор блоков для уютной деревни у реки. Каменные дорожки, фонари и деревянные мосты.")
        assert before['text'] == authored, (kind, before['text'])
        assert before['card'][3] < 176 and abs(before['title'][1]-before['cover'][1]) <= 2, before
        assert before['cover'][0]+before['cover'][2] <= before['title'][0], before
        assert before['description'][1] >= max(before[k][1]+before[k][3] for k in ('title','author'))-.01, before
        source = "Builder" if kind == "map" else "DedTimon"
        total = "127" if kind == "map" else ("10000" if exact else "9999")
        assert source in before['authorText'] and total in "".join(before['authorText'].split()), before
        if p.viewport_size['width'] >= 1200:
            assert before['title'][0]+before['title'][2] <= before['author'][0], before
            assert before['author'][1] < before['title'][1]+before['title'][3], before
        expect(row.locator('.addon-byline svg')).to_be_visible()
    toggle.click()
    expect(menu.locator('[role=option]').first).to_be_visible()
    expect(menu).to_be_focused()
    p.evaluate(SETTLE)
    state = row.evaluate(CARD)
    info = state['menu']
    name = label+'-'+kind+(f'-{limit}' if exact else '-many')
    print(name, 'titleTop-coverTop', before['title'][1]-before['cover'][1], 'height',
          before['card'][3], 'author', before['authorText'], 'menu', info, flush=True)
    check_frame(menu, limit)
    assert info['visible']==limit and (info['total']==limit if exact else info['total']>limit)
    assert info['recommended']=='★' and info['colours']>=3
    assert not any(state['buttons'])
    check_unchanged(before, state, hidden=kind=='pack')
    if not baseline:
        assert all(info[key] for key in ['inside','clear','hit','whole','ellipsis','noGap']), info
        assert (info['row'],info['font'],info['inset'])==(31,14,[12,10]), info
        assert info['tagsFit'] and info['numbersFit'], info
        if not exact and kind in ('shader', 'resource'):
            assert info['installed'], info
    selected = '120' if kind=='map' else 'release1'
    candidate = '121' if kind=='map' else 'release0'
    next_item = menu.locator('[data-version="'+candidate+'"]')
    next_item.hover()
    check_preview(next_item, selected)
    if not exact or label.endswith('100'):
        snapshot(p, name)
    if exact:
        # Select the last candidate with the mouse. Reopening and then
        # clicking outside must retain this ID, with no installation.
        last = menu.locator('[role=option]').nth(limit-1)
        choice = last.get_attribute('data-version')
        last.click()
        expect(menu).to_have_count(0)
        expect(row).to_have_attribute('data-picked', choice)
        check_unchanged(before, row.evaluate(CARD))
        toggle.click()
        expect(menu.locator('[aria-selected=true]')).to_have_attribute('data-version', choice)
        row.locator('h3,.map-copy strong').first.click()
        expect(menu).to_have_count(0)
        expect(row).to_have_attribute('data-picked', choice)
    else:
        p.keyboard.press('End')
        p.evaluate(SETTLE)
        check_frame(menu, limit)
        assert menu.evaluate('b=>b.scrollTop>0')
        assert info['size']==row.evaluate(CARD)['menu']['size']
        p.keyboard.press('Escape')
        expect(toggle).to_be_focused()
        assert not row.get_attribute('data-picked')
    expect(menu).to_have_count(0)
    p.evaluate(SETTLE)
    after = row.evaluate(CARD)
    assert all(after['buttons']), after
    check_unchanged(before, after)
    assert p.evaluate('!installRequests.length && !filesRequested.length')
    return (info['row'], info['font'], info['inset'])


def run(browser, size, baseline):
    w,h,dpi = size
    os.environ['SCALE_FACTOR'] = str(dpi/100)
    label = ('d6' if baseline else 'd7') + f'-{w}-{h}-{dpi}'
    p, errors = setup(browser, classic=True)
    try:
        p.set_viewport_size(dict(width=w, height=h))
        expect(p.locator('#classicWelcome')).to_be_visible()
        p.evaluate(fixture(baseline))
        geometry = None
        for kind in KINDS:
            rows = enter(p, kind)
            for i in (0,1):
                measured = examine(p,rows.nth(i),kind,i==1,label,baseline)
                if not geometry:
                    geometry = measured
                if not baseline:
                    assert measured==geometry, (label,kind,measured,geometry)
            if kind=='mod':
                p.locator('#modManage').click()
            elif kind in ('shader','resource'):
                p.locator('#visualMine').click()
        assert not errors, errors
        print('PASS', label, 'all six catalogues, exact and long lists, outside, Escape, selection, no installs', flush=True)
    except Exception:
        snapshot(p, label+'-failure')
        raise
    finally:
        p.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--baseline',action='store_true')
    parser.add_argument('--viewport',type=int,nargs=3,metavar=('WIDTH','HEIGHT','DPI'))
    args=parser.parse_args()
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
                                                  ignore_default_args=["--hide-scrollbars"]) as browser:
        for case in ([args.viewport] if args.viewport else SIZES):
            run(browser,case,args.baseline)
