"""Render actual D1 search excerpts with mock IPC. No network or game files."""
import json
import os
import struct
from pathlib import Path
from r402_bulk import FIXTURE, SETTLE
from ui import PROJECT, setup, expect, snapshot, sync_playwright


def public_rows():
    root = PROJECT / "core/src/mods/api"
    blob = (root / 'addon-catalog.bin').read_bytes()
    offsets = struct.unpack_from(f'<{int.from_bytes(blob[:4],"little")//4}I', blob)
    ids = ('1KVo5zza', 'l9m9tuPN', '5FFgwNNP')
    rows = {}
    for start, end in zip(offsets, offsets[1:]):
        if blob[start:start+2] == b'h/' and blob[start+2:start+10].decode() in ids:
            row = json.loads(blob[start+11:end])
            rows[row['id']] = row
    for line in (root / 'addon-search.bin').read_bytes().splitlines():
        if line[:8] in [i.encode() for i in ids]:
            row = rows[line[:8].decode()]
            text = line.decode().split('\t')[-1]
            row['description'] = text.removeprefix((row['author']+' '+row['id']).lower()+' ')
    for line in (root / 'release_index.jsonl').read_text().splitlines():
        if not line.startswith('["modpack"'):
            continue
        _, project, releases = json.loads(line)
        if project in rows:
            rows[project]['releases'] = releases
    return [rows[k] for k in ids]


SHELF = """(hits) => {
    Object.defineProperty(window,'LanguageDetector',{value:undefined,configurable:true});
    Object.defineProperty(window,'Translator',{value:undefined,configurable:true});
    window.requests=[];
    window.reply={};
    mock.packs=async op=>{
        if(op.action==="translate"){
            requests.push(op);
            if (op.token==="failure") throw Error("offline");
            if (op.token==="markup") return "<img src=bad>";
            return new Promise(resolve=>reply[op.target+op.token]=resolve);
        }
        if(["search","shelf","warm","featured"].includes(op.action))
            return {hits,total:hits.length};
        if(op.action==="versions") return {versions:hits.find(h=>h.id===op.project)?.releases || []};
        return null;
    };
}"""


def run(browser):
    page, errors = setup(browser, classic=True)
    page.set_viewport_size({"width": 1580, "height": 880})
    q, ev = page.locator, page.evaluate
    try:
        expect(q("#classicWelcome")).to_be_visible()
        rows = public_rows()
        ev(SHELF, rows)
        ev(FIXTURE)
        q("aside [data-view=builds]").click()
        q("#packBrowse").click()
        captions = q("#packHits [data-catalog-description]")
        expect(captions).to_have_count(3)
        ev(SETTLE)
        assert "графика" in captions.nth(0).text_content()
        assert "зомби" in captions.nth(1).text_content()
        assert "мода Cobblemon" in captions.nth(2).text_content()
        assert "\n" in captions.nth(2).text_content()
        saved = {row["id"]:set() for row in rows}
        for language in ["ru","en","de","es","fr","pt-BR","pl","zh-Hans","ja","ar"]:
            assert ev("lang=>BlockHarborLanguage.set(lang,false)", language)
            ev(SETTLE)
            if language in ("ru","en","zh-Hans","ar"):
                snapshot(page, "catalog-" + language)
            for i,row in enumerate(rows):
                block = q("#packHits [data-project]").nth(i)
                assert block.locator("h3").text_content() == row["title"]
                assert block.locator("small").text_content() == row["author"]
                saved[row['id']].add(captions.nth(i).text_content().splitlines()[0])
        assert all(len(strings)==10 for strings in saved.values()), saved
        assert not ev("requests")
        print("PASS three original D1 shelf entries in 10 languages, names and attribution preserved")
        ev("()=>BlockHarborLanguage.set('ru',false)")
        ev("""()=>{
          window.probe=document.querySelectorAll("#packHits [data-catalog-description]")[0];
          window.other=document.querySelectorAll("#packHits [data-catalog-description]")[1];
          window.show=(node,description,token)=>CatalogCopy.bind(node,{description,translationToken:token},{kind:"mod",game:"1.21.1",loader:"fabric"});
          show(probe,'Adds more mountains.','mountain');
          show(other,'Adds more mountains.','mountain');
        }""")
        page.wait_for_function("!!reply.rumountain")
        assert ev("requests.length")==1
        assert set(ev("requests[0]"))=={"action","source","target","token"}
        assert "Adds more mountains." in captions.nth(0).text_content()
        ev("()=>{show(probe,'Adds more trees.','trees');reply.rumountain('Больше гор.');}")
        expect(captions.nth(1)).to_contain_text("Больше гор.")
        expect(captions.nth(0)).to_contain_text("Adds more trees.")
        page.wait_for_function("!!reply.rutrees")
        ev("()=>BlockHarborLanguage.set('de',false)")
        page.wait_for_function("!!reply.detrees")
        ev("()=>{reply.detrees('Mehr Bäume.');reply.rutrees('Больше деревьев.');}")
        expect(captions.nth(0)).to_contain_text("Mehr Bäume.")
        page.wait_for_function("!!reply.demountain")
        ev("()=>reply.demountain('Mehr Berge.')")
        ev("()=>BlockHarborLanguage.set('ru',false)")
        expect(captions.nth(0)).to_contain_text("Больше деревьев.")
        assert ev("requests.length")==4
        ev("""()=>{
          show(probe,'Original after failure.','failure');
          show(other,'Original on markup.','markup');
        }""")
        page.wait_for_function("requests.length===6")
        ev(SETTLE)
        expect(captions.nth(0)).to_contain_text("Original after failure.")
        expect(captions.nth(1)).to_contain_text("Original on markup.")
        assert not ev("other.querySelector('img')")
        assert not errors, errors
        print("PASS async paint, deduplication, language/source cache, late replies, offline, markup rejection")
    finally:
        page.close()



def catalogs(browser):
    from dev_inline import CATALOG
    from d2_map_versions import MAPS
    page, errors = setup(browser, classic=True)
    q, ev = page.locator, page.evaluate
    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev("""()=>{
            window.pairs=[];
            Object.defineProperty(window,'LanguageDetector',{value:undefined,configurable:true});
            Object.defineProperty(window,'Translator',{value:{
                availability:async()=> 'available',
                create:async opts=>({translate:async text=>{
                    pairs.push([opts,text]);
                    return text==="A seaside town." ? "Приморский город." : "Предметы для деревни.";
                }})
            },configurable:true});
        }""")
        cat=CATALOG.replace("Набор блоков для уютной деревни у реки. Каменные дорожки, фонари и деревянные мосты.","Village items.")
        maps=MAPS.replace("Приморский город с ратушей и парком на острове.","A seaside town.")
        ev(FIXTURE.replace("await update();", "("+cat+")();("+maps+")();await update();"))
        def check(kind):
            q("#"+kind+"Browse").click()
            selector = "#"+kind+"Hits [data-catalog-description]"
            if kind=="pack":
                expect(q(selector).first).to_contain_text("Предметы для деревни.")
            else:
                expect(q(selector).first).to_have_text("Предметы для деревни.")
        q("aside [data-view=builds]").click()
        check("pack")
        q("aside [data-view=home]").click()
        q(".addition-grid [data-kind=mods]").click()
        check("mod")
        q("#modManage").click()
        for kind in ("shader","resource"):
            q("#addonTabs [data-kind="+kind+"packs]").click()
            check("visual")
            q("#visualMine").click()
        q("#addonTabs [data-open-page=worlds]").click()
        q("#dataWorld").select_option("Island 0")
        check("data")
        q("#addonTabs [data-open-page=maps]").click()
        q("#mapBrowse").click()
        expect(q("#mapRows .cf-summary").first).to_have_text("Приморский город.")
        assert ev("pairs.length===2 && pairs.every(([p])=>p.sourceLanguage==='en' && p.targetLanguage==='ru')"), ev("pairs")
        assert not errors, errors
        print("PASS all six catalog integrations, mock on-device model, same-source cache reused between tabs")
    finally:
        page.close()

if __name__=="__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        run(browser)
        catalogs(browser)
