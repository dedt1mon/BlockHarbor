"""Compare D8 and D9 packed resources using the same isolated Chromium renderer check.
python desktop/tests/d9_start.py D8_PACKED D9_PACKED perf.json 12
Set D8_PRELOAD if the earlier native preload differs. Production preloads D8 and D9 are identical.
Never call these numbers Windows launcher startup times.
"""
import os
import sys
import json
from pathlib import Path
from d3_bench import boot,summary,ui

if __name__=="__main__":
    renderers={"D8":Path(sys.argv[1]).resolve(),"D9":Path(sys.argv[2]).resolve()}
    assert all((p/'launcher.js').is_file() for p in renderers.values())
    out=Path(sys.argv[3])
    stats={"raw":{},"summary":{}}
    count=int(sys.argv[4])
    with ui.sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        stats["chromium"]=browser.version
        for i in range(count):
            for cpu in ([1,4] if i%4<2 else [4,1]):
                versions=list(renderers)
                if (i+int(cpu==4))%2:versions.reverse()
                for ver in versions:
                    ui.UI=renderers[ver]
                    values=boot(browser,ver,cpu)
                    for mode,val in zip(["context","reload"],values):
                        stats["raw"].setdefault(f"{ver}-{cpu}x-{mode}",[]).append(val)
                    print("PASS",i,ver,cpu,[round(v['turn'],1) for v in values],flush=True)
            stats["summary"]={k:summary([r["turn"] for r in rows]) for k,rows in stats["raw"].items()}
            out.write_text(json.dumps(stats,indent=2))
    assert len(stats['summary'])==8 and all(v['n']==count for v in stats['summary'].values())
    print(json.dumps(stats["summary"],indent=1))
