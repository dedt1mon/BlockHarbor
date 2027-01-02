"""Full, unattended upgrade of a stock installation on a disposable Windows runner."""
import contextlib, hashlib, json, os, sqlite3, subprocess, sys, time, winreg
from pathlib import Path
if (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("BH_RUNNER") != "github-hosted"
        or sys.flags.optimize or os.name != "nt" or sys.maxsize <= 2**32):
    raise SystemExit("Requires an isolated x64 GitHub-hosted Windows runner and assertions enabled")
import runpy
assert sys.argv[1:] in ([], ["--offline"])
offline=sys.argv[1:]==["--offline"]
fx=runpy.run_path(".release/fixtures-4.2.0.py")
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
assert old==local/"Programs"/"BlockHarbor"/"BlockHarbor.exe"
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
    for suffix, value in fx["additions"]().items():
        rel=Path("instances")/next(iter(profiles))/suffix
        p=source/rel
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(value)
        files[rel]=digest(p)
    skin=fx["png"](64)
    skin_hash=hashlib.sha256(skin).hexdigest()
    original_png=source/"skins"/(skin_hash+".png")
    original_png.parent.mkdir(exist_ok=True)
    original_png.write_bytes(skin)
    c.execute("CREATE TABLE wardrobe(id TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL, model TEXT NOT NULL, created REAL NOT NULL)")
    c.execute("INSERT INTO wardrobe VALUES (?,?,?,?,?)",("a"*32,"Море",skin_hash,"slim",1234.0))
    c.executemany("INSERT INTO settings VALUES (?,?)",[("model","slim"),("skinDigest",skin_hash)])
    c.commit()
def staged_cache():
    """Exercise the stock installed binary with a cached, validated release.

    This is not a public download. Only the helper Python process reads the
    staged manifest in place of HTTP. The old launcher and its helper are
    unmodified; they consume a fresh ordinary release-index entry and cached
    installer without a pending operation, injected command or forced restart.
    """
    import shutil
    from unittest.mock import patch
    sys.path.insert(0, str(Path("legacy301").resolve()))
    from launcher import updates
    from launcher.update_cache import SharedUpdateCache, CHECK_TTL
    from launcher.version import VERSION
    assert VERSION == "3.0.1"
    assert hashlib.sha256(Path(updates.__file__).read_text(encoding="utf-8").rstrip().encode()).hexdigest() == "9eb3ca295e080aa4de9190ff7d01a8b4d388ea4b425f26c7aa14565f389ab9d8"
    metadata=json.loads(Path(".release/v4.2.0.json").read_bytes())
    folder=root/"dist420"
    manifest=folder/"BlockHarbor-update.json"
    assert digest(manifest)==metadata[manifest.name]["sha256"]
    assert manifest.stat().st_size==metadata[manifest.name]["size"]
    def offline_json(url, *, hosts, limit):
        assert url == updates.WEB + "/releases/latest/download/BlockHarbor-update.json"
        assert manifest.stat().st_size <= limit
        return json.loads(manifest.read_bytes())
    with patch.object(updates, "_read_json", offline_json):
        receipt=updates.public_release()
    assert receipt["version"]=="4.2.0" and receipt["compatible"] and not receipt["prerelease"]
    exe=folder/receipt["filename"]
    assert exe.name=="BlockHarbor-Setup-4.2.0.exe"
    assert receipt["sha256"]==digest(exe)==metadata[exe.name]["sha256"]
    assert receipt["size"]==exe.stat().st_size==metadata[exe.name]["size"]
    update_root=source/"updates"
    installers=update_root/"installers"
    installers.mkdir(parents=True,exist_ok=True)
    assert not (update_root/"state.json").exists()
    assert not (update_root/"release-index.json").exists()
    shutil.copyfile(exe,installers/exe.name)
    assert digest(installers/exe.name)==receipt["sha256"]
    cache=SharedUpdateCache(update_root,updates.REPOSITORY)
    with cache.lease() as data:
        now=time.time()
        data["checks"]["stable"]={"info":receipt,"source":"public","checkedAt":now,
            "nextAt":now+CHECK_TTL,"error":"","failures":0}
        cache.save(data)
    print("Preflight only. Staged metadata and SHA-256 verified. No update scheduled by test.",flush=True)


if offline:
    staged_cache()
else:
    assert not (root/"dist420").exists()
    assert not (source/"updates"/"release-index.json").exists()
    assert not (source/"updates"/"installers"/"BlockHarbor-Setup-4.2.0.exe").exists()


# Start the stock installation once. Neither invoke the helper nor start the replacement.
proc=subprocess.Popen([str(old)],cwd=old.parent,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
updates=source/"updates"
result=None
for i in range(420):
    for p in updates.rglob("result-*.json"):
        result=json.loads(p.read_bytes())
        assert result.get("ok") and result.get("version")=="4.2.0" and result.get("exitCode")==0, result.get("exitCode")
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
assert proc.wait(timeout=45)==0
print("PASS stock 3.0.1 unattended helper result", "cached preflight" if offline else "live discovery and download", flush=True)
assert saved==profiles and prefs["active"]==active
assert prefs["uiSeason"]=="winter" and "Fox_01" in prefs["bh4:player"] and "4096" in prefs["bh4:player"]
assert digest(source/"updates/rollback/BlockHarbor-3.0.1.exe")==initial
with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4") as k:
    assert winreg.QueryValueEx(k,"DisplayVersion")[0]=="4.2.0"
    assert winreg.QueryValueEx(k,"DisplayName")[0]=="BlockHarbor"
    folder=Path(winreg.QueryValueEx(k,"InstallLocation")[0])
assert folder==local/"Programs"/"DedTimon"/"BlockHarbor", folder
assert digest(folder/"BlockHarbor.exe")=="65a5e353c2f354531c8319f5193d232caa50288415585fd965e83cb4fc627d28"
for rel,expected in files.items():
    assert digest(source/rel)==digest(dest/rel)==expected,str(rel)
assert (local/"BlockHarbor-4-Backups").is_dir()
print("PASS Minecraft versions, loaders, names, active profile, season, nickname, RAM, backups and",len(files),"files across Fabric, Vanilla, Forge, NeoForge",flush=True)

# Observer only. Verify the automatically launched process, not just registry data.
desktop=runpy.run_path(".release/auto-4.2.0.py")["desktop"]
with desktop(folder/"BlockHarbor.exe","4.2.0"):
    assert digest(original_png)==skin_hash
    indices=list((dest/"skins").glob("*/index-v1.json"))
    assert len(indices)==1
    index=json.loads(indices[0].read_bytes())
    active_item=next(item for item in index["items"] if item["id"]==index["active"])
    assert active_item["model"]=="slim" and active_item["hash"]==skin_hash
    assert digest(indices[0].parent/(active_item["id"]+".png"))==skin_hash
    with contextlib.closing(sqlite3.connect((dest/db).as_uri()+"?mode=ro",uri=True)) as c:
        assert c.execute("PRAGMA quick_check").fetchone()==("ok",)
    time.sleep(2)
print("PASS migrated wardrobe, selected skin, visible 4.2.0 restart and clean shutdown")
