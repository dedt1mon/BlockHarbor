"""D7 responsive catalogue regression. All art, text, translation and IPC are offline fixtures."""
import os

from d4_versions import check_frame
from d6_layout import CARD, KINDS, enter, fixture
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, snapshot, sync_playwright


LONG = ("Пакет для строительства и обустройства деревень с каменными тропами, мостами и фонарями. "
        "Рассмотрите дома у пристани, откройте старую мастерскую и найдите деревянную лодку у мельницы. "
        "Путь от деревни до маяка проходит по сосновому лесу.")
TITLE = 'Workshop — ' + 'LongUnbrokenTitle' * 6
AUTHOR = "Studio_" + "VeryLongName" * 4
WIDTHS = ((1362,842), (980,650), (810,450), (680,670), (1600,940), (1362,842))

# Render through the app's own cover pipeline, including decode. Short source
# descriptions become long localized summaries, not modified text nodes.
BOOT = """({text,title,author})=>{
  Object.defineProperty(window,'LanguageDetector',{value:undefined,configurable:true});
  Object.defineProperty(window,'Translator',{value:{
    availability:async()=> 'available',
    create:async opts=>({translate:async value=>{
      window.translations.push([opts,value]);
      return text;
    }})
  },configurable:true});
  window.translations=[];
  window.testArt=(i)=>{
    const c=document.createElement("canvas"); c.width=c.height=96;
    const g=c.getContext("2d");
    g.fillStyle='hsl('+(197+i*24)%360+' 48% 32%)';g.fillRect(0,0,96,96);
    g.fillStyle='#c4edfa';g.fillRect(13,14,70,9);g.fillRect(13,73,70,9);
    g.font='bold 32px sans-serif';g.textAlign='center';g.fillText(String(1+i),48,60);
    return c.toDataURL();
  };
  window.entry=(i)=>({
    title:i===0?title:i===1?'Sodium':i===2?'Iris':'Workshop '+i,
    author:i===0?author:'Author '+i,
    description:'A small coastal village and a lighthouse.',
    downloads:87654321,
    iconAsset:"art"+i
  });
}"""


def managed():
    return (fixture(False)
        .replace('downloads:9999+i', '...entry(i)')
        .replace('id:1+i+(op.offset||0),project:"Town "+(i+1),author:"Builder",allowed:i!==2,',
                 'id:1+i+(op.offset||0),project:entry(i).title,author:entry(i).author,allowed:true,')
        .replace('summary:"Приморский город с ратушей и парком на острове.",downloads:127',
                 'summary:entry(i).description,downloads:entry(i).downloads,icon:testArt(i)')
        .replace('mock.packs=async op=>send(op,"pack",()=>null);',
                 'mock.packs=async op=>op.action==="cover"?testArt(+op.asset.slice(3)):send(op,"pack",()=>null);'))


LOCAL = """{
    const prior=mock.worlds;
    const maps=Array.from({length:24},(_,i)=>({
        project:entry(i).title,author:entry(i).author,category:'parkour',size:12000,icon:testArt(i),
        description:i===0?'Авторская полоса препятствий в Minecraft.':''
    }));
    mock.worlds=async(id,op)=>{
        if(op.action==='mapCatalog')return {catalog:maps,managed:false};
        if(op.action==='installMap')throw Error('Unexpected map install');
        return prior(id,op);
    };
}"""


MEASURE = """row=>{
    const at=e=>e.getBoundingClientRect(), q=s=>row.querySelector(s);
    const header=q('.addon-heading-line'), title=q('h3,.map-copy strong');
    const credit=q('.addon-byline'), image=q('.map-symbol,.visual-icon,.mod-badge');
    const description=q('[data-catalog-description]') || q('.map-copy p:not(.addon-byline)');
    const content=q('.version-frame') || q('.btn.main');
    const container=at(row), limit=at(content);
    const ok=el=>{
        const {top,bottom,left,right,width,height}=at(el);
        return width>0 && height>0 && top>=container.top-0.1 && bottom<=container.bottom+0.1
            && left>=container.left-0.1 && right<=container.right+0.1;
    };
    const bounded=el=>el.scrollWidth<=el.clientWidth+1 ||
        ['hidden','clip'].includes(getComputedStyle(el).overflowX);
    const wrap=at(credit).top>=at(title).bottom-.1;
    const details=description && at(description).height>0;
    const children=[header,credit,image,title,...(details?[description]:[])];
    const art=image.querySelector('img');
    return {
        imageReady:!!art && art.complete && art.naturalWidth>0,
        title: title.textContent,
        credit: credit.textContent,
        coverDelta:at(title).top-at(image).top,
        imageLeft:at(image).right<=at(title).left+.1,
        differentInk:getComputedStyle(title).color!==getComputedStyle(credit).color,
        inside:children.every(ok) && ok(content),
        bounded:children.every(bounded) && row.scrollWidth<=row.clientWidth+1,
        separate:children.every(el=>at(el).right<=limit.left+.1),
        meta:wrap || at(title).right<=at(credit).left+.1,
        below:!details || at(description).top>=Math.max(at(title).bottom,at(credit).bottom)-.1,
        width:container.width, height:container.height, wrap, details,
        titleWidth:at(title).width, authorWidth:at(credit).width,
        icon:!!credit.querySelector('svg') && ok(credit.querySelector('svg')),
        desc:description?.textContent
    }
}"""


def check_row(row, local):
    box = row.evaluate(MEASURE)
    keys = ('imageReady','imageLeft','differentInk','inside','bounded','separate','meta','below')
    assert all(box[k] for k in keys), box
    assert abs(box['coverDelta']) <= 2 and box['height'] < 176, box
    assert box['title']==TITLE and AUTHOR in box['credit'], box
    if local:
        assert box['details'] and not box['icon'] and '1.21.1' not in box['desc'], box
        assert box['desc'].startswith('Авторская полоса препятствий в Minecraft.'), box
    else:
        assert box['details'] and box['desc']==LONG and box['icon'], box
        assert '87654321' in ''.join(box['credit'].split()), box
    return box


def exercise(p, row, kind, local):
    toggle = row.locator('[data-versions]')
    menu = row.locator('#catalogChoices')
    if local:
        expect(row.locator('.btn.main')).to_be_enabled()
        expect(p.locator('#mapRows [data-versions], #catalogChoices')).to_have_count(0)
    else:
        expect(row.locator('[data-catalog-description]')).to_have_text(LONG)
    expect(row.locator('img').first).to_be_visible()
    p.evaluate(SETTLE)
    wrapped = False
    for w,h in WIDTHS:
        p.set_viewport_size(dict(width=w,height=h))
        p.evaluate(SETTLE)
        row.evaluate("r=>r.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})")
        p.evaluate(SETTLE)
        if not local and not menu.is_visible():
            before = row.evaluate(CARD)
            toggle.click()
            expect(menu.locator('[role=option]').first).to_be_visible()
            p.evaluate(SETTLE)
            after = row.evaluate(CARD)
            for field in ('card','cover','neighbour','title','description','author'):
                assert before[field]==after[field], (kind,w,field,before[field],after[field])
        box = check_row(row,local)
        wrapped |= box['wrap']
        if not local:
            check_frame(menu)
            info = row.evaluate(CARD)['menu']
            assert all(info[k] for k in ('inside','clear','hit','whole','noGap')), (kind,w,info)
            assert info['visible']==3 and info['row']==31, info
        print(kind, w, 'height', box['height'], 'wrapped', box['wrap'],
              'title', box['titleWidth'], 'byline', box['authorWidth'], flush=True)
        if w in (680,1362):
            snapshot(p,f'd7-long-{w}-{kind}')
    assert wrapped, (kind,'metadata never wrapped')
    if not local:
        p.keyboard.press('Escape')
        expect(menu).to_have_count(0)
        expect(toggle).to_be_focused()
        p.evaluate(SETTLE)
        check_row(row,local)
        snapshot(p,'d7-long-1362-'+kind+'-closed')
        assert p.evaluate('!filesRequested.length && !installRequests.length')


def run(browser,local):
    p,errors=setup(browser, classic=True)
    try:
        p.set_viewport_size(dict(width=1362,height=842))
        expect(p.locator('#classicWelcome')).to_be_visible()
        p.evaluate(BOOT,dict(text=LONG,title=TITLE,author=AUTHOR))
        if local:
            p.evaluate(FIXTURE.replace("await update();", LOCAL+"await update();"))
            p.locator(".addition-grid [data-kind=mods]").click()
            p.locator("#addonTabs [data-open-page=maps]").click()
            p.locator('#mapBrowse').click()
            rows=p.locator('#mapRows .map-catalog')
            expect(rows).to_have_count(20)
            exercise(p,rows.first,'local-map',True)
        else:
            p.evaluate(managed())
            for kind in KINDS[1:]:
                row=enter(p,kind).first
                exercise(p,row,kind,False)
                if kind=='mod':
                    p.locator('#modManage').click()
                elif kind in ('shader','resource'):
                    p.locator('#visualMine').click()
            assert p.evaluate('translations.length===1 && translations[0][0].targetLanguage==="ru"'), p.evaluate('translations')
        assert not errors,errors
        print('PASS', 'ordinary maps without a selector' if local else '5 add-on catalogues, mocked translation, resize',flush=True)
    except Exception:
        snapshot(p, 'd7-long-failure')
        raise
    finally:
        p.close()


if __name__=='__main__':
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
                                                    ignore_default_args=["--hide-scrollbars"]) as browser:
        for mode in (False,True):
            run(browser,mode)
