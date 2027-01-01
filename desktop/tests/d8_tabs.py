"""D7/D8 installed inventories. Use BH_UI_DIR=<bundle> python desktop/tests/d8_tabs.py >run.json.
No network, local profiles or real worlds. The 125 ms delay models a native list scan,
not a measured SSD, HTTP service or translation. Appended descriptions are localized fixtures.
"""
import json
import math
import os
import statistics
from ui import expect, setup, sync_playwright, UI

FIXTURE = r"""async () => {
    const many=make=>Array.from({length:40},(_,i)=>make(i));
    const profiles=['A','B'].map(id=>({id,name:'Сборка '+id,version:'1.21.1',
                         loader:'fabric', installed:true, favorite:false}));
    Object.assign(mock.state,{profiles,active:'A',nickname:'Harbor_Fox'});
    const reads=[], sleep=ms=>new Promise(ok=>setTimeout(ok,ms));
    const scan=async (id,kind,value)=>{
        const rec={kind,id,at:performance.now()};
        reads.push(rec);
        await sleep(125);
        rec.done=performance.now();
        return value;
    };
    const label=(id,kind,i)=>id+'-'+kind+'-'+i+' — Локализованное название дополнения для сборки с длинной строкой';
    const description='В этом описании много текста для проверки отрисовки всех строк на вкладке. '.repeat(5);
    const files=(id,kind)=>many(i=>({
        file:label(id,kind,i)+(kind==='mods'?'.jar':'.zip'),name:label(id,kind,i),description,
        version:'1.0',enabled:kind!=='shader',ids:['test_'+i],sha512:'fixture'+i,
        size:3000,bytes:3000,format:'48',issues:[],warnings:[],selected:false,folder:false
    }));
    const empty={hits:[],total:0};
    mock.mods=async(id,op)=>op.action==='list'
        ? scan(id,'mods',{items:files(id,'mods'),canUndo:false}) : op.action==='localIcon'?null:empty;
    mock.visual=async(id,op)=>op.action==='list'
        ? scan(id,op.kind,{items:files(id,op.kind),canUndo:false,shaderMod:'Iris',warnings:[]}) : empty;
    mock.worlds=async(id,op)=>{
        switch(op.action){
        case 'installedWorlds':return scan(id,'maps',{worlds:many(i=>({
            name:label(id,'maps',i),folder:id+'-Island '+i,saveId:id+'-'+id+'-Island '+i,version:'1.21.1'
        }))});
        case 'datapackTarget':return {folder:op.world,saveId:id+'-'+op.world,locked:false};
        case 'mapCatalog':return {catalog:[],managed:false};
        case 'mapIcons':return {icons:{}};
        case 'datapacks':
            if(op.world!==id+'-Island 0')throw Error('Wrong world '+op.world);
            return scan(id,'data',{items:files(id,'data')}).then(r=>r.items);
        default:return empty;
        }
    };
    const tab=(key,home=false)=>{
        const sel=home?'.addition-grid':'#addonTabs';
        const attr=key==='maps'||key==='worlds'?(home?'data-home-page':'data-open-page'):'data-kind';
        return document.querySelector(sel+' ['+attr+'="'+key+'"]');
    };
    const roots={mods:'modRows',shaderpacks:'visualRows',resourcepacks:'visualRows',maps:'mapRows',data:'dataRows'};
    const kinds={shaderpacks:'shader',resourcepacks:'resource'};
    const isVisible=node=>node&&node.getClientRects().length&&!node.closest('[inert],[aria-busy="true"]');
    function ready(key,id) {
        const field=document.querySelector('#dataWorld');
        const current=tab(key==='data'?'worlds':key);
        if(current?.getAttribute('aria-pressed')!=='true'||!isVisible(current))return false;
        if(key==='worlds')return isVisible(field)&&!field.disabled&&!field.value&&field.options.length===41&&
            Array.from(field.options).slice(1).every((o,i)=>o.text.includes(label(id,'maps',i))&&o.value===id+'-Island '+i)&&
            document.querySelector('#dataAdd').disabled&&document.querySelector('#dataBrowse').disabled;
        const root=document.getElementById(roots[key]);
        if(!isVisible(root)||root.children.length!==40||!isVisible(root.firstElementChild))return false;
        if(key==='data'&&(field.value!==id+'-Island 0'||document.querySelector('#dataAdd').disabled))return false;
        return Array.from(root.children).every((el,i)=>{
            if(!el.querySelector('strong')?.textContent.includes(label(id,kinds[key]||key,i)))return false;
            return !['data','shaderpacks','resourcepacks'].includes(key)||
                el.querySelector('p')?.textContent===description.trim()||el.querySelector('p')?.textContent===description;
        });
    }
    const frame=()=>new Promise(ok=>requestAnimationFrame(ok));
    async function measure(key,home=false) {
        const field=document.querySelector('#dataWorld');
        const id=mock.state.active,button=key!=='data'?tab(key,home):field;
        if(!isVisible(button)||button.disabled)throw Error('Unavailable '+key);
        const index=reads.length,start=performance.now();
        if(key==='data'){
            field.value=id+'-Island 0';
            field.dispatchEvent(new Event('change',{bubbles:true}));
        } else button.click();
        // Require two consecutive correct frames. A paint opportunity must
        // elapse after the complete list became available for interaction.
        let consecutive=0;
        while(consecutive<2){
            await frame();
            consecutive=ready(key,id)?consecutive+1:0;
            if(performance.now()-start>3500){
                const el=document.getElementById(key==='worlds'?'dataWorld':roots[key]);
                throw Error([id,key,el?.children.length,el?.outerHTML.slice(0,550),tab(key==='data'?'worlds':key)?.outerHTML,
                 document.querySelector('#dataRequirement')?.textContent,reads.slice(-3).map(r=>r.id+r.kind)].join(' '));
            }
        }
        return {key,id,ms:performance.now()-start,reads:reads.slice(index).map(v=>v.kind)};
    }
    window.tabTest={measure,ready,sleep,reads,tab};
    await document.fonts.ready;
    await update();
}"""

KEYS = ['mods', 'shaderpacks', 'resourcepacks', 'maps', 'worlds']
WARM = """async ({keys,loops})=>{
    const {measure,ready,sleep,reads,tab}=tabTest;
    const visits=[],chosen=[],fast=[];
    // Exercise every panel before measuring revisits. Selection is never
    // silently restored. Separate first-time reads from prewarmed clicks.
    for(const key of keys) await measure(key,key===keys[0]);
    await sleep(900);
    for(let round=0;round<loops;round++){
        const order=round%2?[...keys].reverse():keys;
        for(const key of order){
            if(tab(key).getAttribute('aria-pressed')==='true')continue;
            visits.push(await measure(key));
            if(key==='worlds')chosen.push(await measure('data'));
            await sleep(55);
        }
    }
    for(let i=0;i<10;i++){
        const seq=keys.slice(i%5).concat(keys.slice(0,i%5));
        for(const key of seq.slice(0,-1)){
            if(tab(key).getAttribute('aria-pressed')!=='true')tab(key).click();
            await sleep(12);
        }
        const last=seq.at(-1);
        fast.push(await measure(last));
        await sleep(225);
        if(!ready(last,'A'))throw Error('Late response replaced '+last);
    }
    tab('mods').click();
    await sleep(12);
    await update({action:'select',id:'B'});
    await measure('shaderpacks');
    await sleep(220);
    if(!ready('shaderpacks','B'))throw Error('Previous profile returned');
    await measure('worlds');
    await measure('data');
    window.dispatchEvent(new Event('blur'));
    window.dispatchEvent(new Event('focus'));
    const j=reads.length;
    await measure('resourcepacks');
    await sleep(220);
    if(!ready('resourcepacks','B'))throw Error('Wrong profile after blur');
    return {visits,chosen,fast,afterBlur:reads.slice(j).map(r=>r.kind),reads};
}"""


def stats(rows):
    values = sorted(row['ms'] for row in rows)
    return {'n':len(values),'median':round(statistics.median(values),1),
            'p95':round(values[math.ceil(.95*len(values))-1],1),
            'max':round(max(values),1),'over100':sum(t>100 for t in values)}


def run(browser, key=None):
    page, errors = setup(browser, classic=True)
    try:
        expect(page.locator('#classicWelcome')).to_be_visible()
        page.evaluate(FIXTURE)
        if key:
            result = page.evaluate("key=>tabTest.measure(key,true)", key)
        else:
            result = page.evaluate(WARM, {'keys':KEYS,'loops':int(os.getenv('BH_TAB_LOOPS','12'))})
        assert not errors, errors
        return result
    except Exception:
        if errors:
            raise AssertionError(errors)
        raise
    finally:
        page.close()


def bench(browser):
    cold = [run(browser, key) for _ in range(int(os.getenv('BH_TAB_COLD','3'))) for key in KEYS]
    rows = run(browser)
    groups = {'cold':cold, 'warm':rows['visits'], 'rapid':rows['fast'], 'explicitSave':rows['chosen']}
    return dict(bundle=str(UI),version=browser.version,summary={k:stats(v) for k,v in groups.items()},
                byTab={key:stats([v for v in rows['visits'] if v['key']==key]) for key in KEYS},cold=cold,**rows)


if __name__=='__main__':
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
            print(json.dumps(bench(browser),indent=2,ensure_ascii=False))
