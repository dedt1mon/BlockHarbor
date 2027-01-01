"""Full, unattended upgrade of a stock installation on a disposable Windows runner."""
import contextlib, hashlib, json, os, sqlite3, subprocess, sys, time, winreg
from pathlib import Path
if (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("BH_RUNNER") != "github-hosted"
        or sys.flags.optimize or os.name != "nt" or sys.maxsize <= 2**32):
    raise SystemExit("Requires an isolated x64 GitHub-hosted Windows runner and assertions enabled")
root=Path(os.environ["RUNNER_TEMP"])
local=Path(os.environ["LOCALAPPDATA"])
source=local/"BlockHarbor"
dest=local/"BlockHarbor-4"
assert not source.exists() and not dest.exists()
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
setup=root/"BlockHarbor-Setup-3.0.1.exe"
subprocess.run(["curl.exe","--fail","--silent","--show-error","--location","--retry","4","--proto","=https","--proto-redir","=https","-o",str(setup),
    "https://github.com/dedt1mon/BlockHarbor/releases/download/v3.0.1/BlockHarbor-Setup-3.0.1.exe"],check=True,timeout=185)
assert digest(setup)=="f8ef2e8706014ef8da0201f731a57d2415bdcc71fd272a5896374c00715edb87"
subprocess.run([str(setup),"/S"],timeout=145,check=True)
with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\BlockHarbor") as k:
    old=Path(winreg.QueryValueEx(k,"InstallLocation")[0])/"BlockHarbor.exe"
initial=digest(old)
assert initial=="09ef471857b4dbb5faed29e0af995900e6600c381808d4c275568284820381a7"
print("PASS official 3.0.1 installer, registry and launcher SHA-256",flush=True)
source.mkdir(exist_ok=True)
db="settings.sqlite3"
fixture=Path("core/src/manager/migration/tests.rs").read_text(encoding="utf-8").split("fn old_store(")[1]
schema=fixture.split('db.execute_batch("')[1].split('").unwrap()')[0]
profiles={str(10+i).zfill(32):("Мир "+str(i+1),version,loader) for i,(version,loader) in enumerate(
    [("1.20.1","fabric"),("1.21.1","vanilla"),("1.12.2","forge"),("1.21.10","neoforge")])}
active=list(profiles)[1]
files={}
with contextlib.closing(sqlite3.connect(source/db)) as c:
    c.executescript(schema)
    c.execute("UPDATE settings SET value='1' WHERE key='autoUpdate'")
    c.execute("INSERT INTO settings VALUES ('active',?)",[active])
    for ident,(name,version,loader) in profiles.items():
        c.execute("INSERT INTO profiles VALUES (?,?,?,?)",(ident,name,version,loader))
        for suffix in ["saves/Остров/level.dat","saves/Остров/region/r.-1.0.mca","options.txt","config/a.toml","screenshots/test.png","resourcepacks/example.zip","servers.dat"]+([] if loader=="vanilla" else ["mods/m.jar"]):
            rel=Path("instances")/ident/suffix
            p=source/rel
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(("fixture "+loader+" "+suffix).encode())
            files[rel]=digest(p)
    c.commit()
# Start ONLY the old product. Do not fetch the new setup, force a check, call
# the helper or start the new launcher. All four actions belong to the product.
proc=subprocess.Popen([str(old)],cwd=old.parent,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
updates=source/"updates"
result=None
for i in range(420):
    for p in updates.rglob("result-*.json"):
        result=json.loads(p.read_bytes())
        assert result.get("ok") and result.get("version")=="4.1.0" and result.get("exitCode")==0, result.get("exitCode")
    if i%15==0:
        state=updates/"state.json"
        status=json.loads(state.read_bytes()) if state.exists() else {}
        print("Seconds",i,"3.0.1 exit",proc.poll(),"found",(status.get("release") or {}).get("version"),"pending",(status.get("pending") or {}).get("stage"),"error",bool(status.get("error")),"setup complete",bool(result),flush=True)
    if (dest/db).exists():
        try:
            with contextlib.closing(sqlite3.connect((dest/db).as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
                prefs=dict(c.execute("select key,value from settings"))
                saved={row[0]:row[1:] for row in c.execute("select id,name,version,loader from profiles")}
            if "bh4:stable3x:imported:v1" in prefs and result: break
        except sqlite3.Error:
            pass
    time.sleep(1)
else:
    raise RuntimeError("The installed client did not finish in time")
print("PASS 3.0.1 discovered, fetched and ran the stable 4.1.0 installer and restarted without interaction",flush=True)
assert saved==profiles and prefs["active"]==active
assert prefs["uiSeason"]=="winter" and "Fox_01" in prefs["bh4:player"] and "4096" in prefs["bh4:player"]
assert digest(source/"updates/rollback/BlockHarbor-3.0.1.exe")==initial
with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4") as k:
    assert winreg.QueryValueEx(k,"DisplayVersion")[0]=="4.1.0"
    assert winreg.QueryValueEx(k,"DisplayName")[0]=="BlockHarbor"
    folder=Path(winreg.QueryValueEx(k,"InstallLocation")[0])
assert folder!=old.parent and folder.name=="BlockHarbor", folder
assert digest(folder/"BlockHarbor.exe")=="97b274db1554ecfc1949c4b483fc2ff5661a5c7b56eea61c5d53137f6ed97447"
for rel,expected in files.items():
    assert digest(source/rel)==digest(dest/rel)==expected,str(rel)
assert (local/"BlockHarbor-4-Backups").is_dir()
print("PASS Minecraft versions, loaders, names, active profile, season, nickname, RAM, backups and",len(files),"files across Fabric, Vanilla, Forge, NeoForge",flush=True)
