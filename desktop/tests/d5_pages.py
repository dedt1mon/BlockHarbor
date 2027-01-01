"""Offline Chromium page timing. See d5_pages.js for timestamp and correctness checks.
python desktop/tests/d5_pages.py D4_PACKED D4.json --baseline
python desktop/tests/d5_pages.py D5_PACKED D5.json
No network or files outside the project and the output path are used.
"""
import argparse
import json
import math
import os
import statistics
from pathlib import Path
import ui
from r402_bulk import FIXTURE,SETTLE

KINDS = ('mod','modpack','shader','resourcepack','datapack')
BIND = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')


def open_catalog(p,kind):
    q=p.locator
    ui.expect(q("#classicWelcome")).to_be_visible()
    p.evaluate(FIXTURE.replace("await update();", BIND+'('+json.dumps(kind)+');await update();'))
    if kind=='modpack':
        q('aside [data-view=builds]').click()
        browse='pack'
    else:
        q('.addition-grid [data-kind=mods]').click()
        browse='mod'
        if kind in ('shader','resourcepack'):
            tab='shaderpacks' if kind=='shader' else 'resourcepacks'
            q('#addonTabs [data-kind='+tab+']').click()
            browse='visual'
        if kind=='datapack':
            q('#addonTabs [data-open-page=worlds]').click()
            q('#dataWorld').select_option("Island 0")
            browse='data'
    ui.expect(q('#'+browse+'Browse')).to_be_visible()
    p.evaluate(SETTLE)


def summary(items):
    keys=['cards','covers','translations','labels','complete']
    def score(key):
        values=sorted(r[key] for r in items)
        return dict(n=len(items),median=round(statistics.median(values),1),
            p95=round(values[math.ceil(.95*len(items))-1],1),maximum=round(max(values),1),
            over100=sum(x>100 for x in values))
    return {key:score(key) for key in keys}


def sample(browser,kind,args):
    p,errors=ui.setup(browser,classic=True)
    p.set_viewport_size(dict(width=1362,height=842))
    try:
        open_catalog(p,kind)
        data=p.evaluate('n=>pageBench.run(n)',args.n)
        for row in [*data['warm']]:
            assert row['prepared'] and not row['flicker'],row
        data['summary']=summary(data['warm'])
        print(kind,'cold',round(data['cold']['complete']),'slow',round(data['slow']['complete']),
              data['slow']['flicker'],'warm',data['summary']['complete'],flush=True)
        print(kind,'walk',[(v['dest'],v['prepared'],round(v['complete']),v['flicker']) for v in data['traverse']],flush=True)
        print(kind,'forward',[(v['dest'],v['readyBefore'],round(v['complete']),v['flicker']) for v in data['forward']],flush=True)
        if not args.baseline:
            assert not any(i['flicker'] for i in [data['slow'],*data['traverse'],*data['forward']]),data
        if not args.skip_races:
            result=p.evaluate("()=>pageBench.races()")
            data['races']=result['calls'][len(data['calls']):]
            print(kind,'PASS search + sort + category + offline retry + language',flush=True)
            if kind=='mod':
                data['switch']=p.evaluate("()=>pageBench.profileRace()")
                print('Profile transition',data['switch'],flush=True)
                if not args.baseline:
                    assert data['switch']['actual'].get('cards'),data['switch']
        assert not errors,errors
        return data
    except Exception:
        print('page errors',errors,'calls',p.evaluate('pageBench?.report()?.calls?.slice(-6)'),flush=True)
        raise
    finally:
        p.close()


def main():
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('packed',type=Path)
    cli.add_argument('out',type=Path)
    cli.add_argument('--n',type=int,default=20)
    cli.add_argument('--baseline',action='store_true')
    cli.add_argument('--skip-races',action='store_true')
    cli.add_argument('--kinds',nargs='+',choices=KINDS,default=KINDS)
    args=cli.parse_args()
    ui.UI=args.packed.resolve()
    assert (ui.UI/'launcher.js').exists()
    with ui.sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv('CHROMIUM')) as browser:
        results={'chromium':browser.version,'baseline':args.baseline,'kinds':{}}
        for kind in args.kinds:
            results['kinds'][kind]=sample(browser,kind,args)
            args.out.write_text(json.dumps(results,indent=2))
        for key in ('warm','forward','traverse'):
            rows=[v for row in results['kinds'].values() for v in row[key]]
            ready=[v for v in rows if v['readyBefore']]
            results[key]={'all':summary(rows),'readyCount':len(ready),
                          'metadata':sum(v['prepared'] for v in rows),
                          'fullyPrepared':summary(ready) if ready else None,
                          'partial':sum(bool(v['flicker']) for v in rows)}
            print(key,len(ready),'fully prepared of',len(rows),results[key]['all']['complete'])
        results['all']=results['warm']['all']
        args.out.write_text(json.dumps(results,indent=2))
        print(results['all'],flush=True)

if __name__=='__main__':
    main()
