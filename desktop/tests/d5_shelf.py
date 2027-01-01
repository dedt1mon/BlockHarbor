"""Offline native integration. argv[1] is cargo's bh_core example ui_test."""
import json
import subprocess
import sys

def request(**kwargs):
    return json.dumps(dict(command="packs",args={"op":dict(action="shelf",**kwargs)}))+"\n"

base={"kind":"mod","game":"1.18.1","loader":"fabric"}
page={"query":"","sort":"relevance","offset":20,"category":""}
commands=request(**base,page=page)+request(**base,page=page)
p=subprocess.run([sys.argv[1]],input=commands,encoding="utf-8",capture_output=True,check=True,timeout=45)
root,a,b=map(json.loads,p.stdout.splitlines())
assert root.endswith("BlockHarbor-4")
assert "Ok" in a and a==b
row=a['Ok']
seen=[hit['id'] for hit in row['hits']]
print(json.dumps(dict(test="Production shelf IPC, temporary empty Stable catalogue",game=base["game"],
    loader=base["loader"],offset=20,ids=seen,remoteCount=row.get("remoteCount"),remoteTotal=row.get("remoteTotal"),
    preview=row.get("preview"),offline=row.get("offline"),partial=row.get("partial"),more=row.get("more"))))
assert row["offline"] and row["preview"] and not row["partial"]
assert row['more'] and 0<len(seen)<20

