"""Windows-only 3.0.1 -> 4.1.0 smoke test, confined to a disposable GitHub-hosted runner."""
from pathlib import Path
import contextlib, hashlib, json, os, sqlite3, subprocess, sys, time, winreg
if (os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("BH_RUNNER") != "github-hosted"
        or sys.flags.optimize or os.name != "nt" or sys.maxsize <= 2**32):
    raise SystemExit("Requires an isolated x64 GitHub-hosted Windows runner and assertions enabled")
live = sys.argv[1:] == ["--live"]
root = Path(os.environ["RUNNER_TEMP"])
local = Path(os.environ["LOCALAPPDATA"])
source, dest = local/"BlockHarbor", local/"BlockHarbor-4"
assert not source.exists() and not dest.exists()
old = local/"Programs"/"BlockHarbor 3"/"BlockHarbor.exe"
old.parent.mkdir(parents=True,exist_ok=False)
setup = "BlockHarbor-Setup-4.1.0.exe"
meta = json.loads(Path(".release/v4.1.0.json").read_text())[setup]
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def get_old():
    subprocess.run(["curl.exe","--fail","--silent","--show-error","--location","--retry","4","--proto","=https","--proto-redir","=https","-o",str(old),
        "https://github.com/dedt1mon/BlockHarbor/releases/download/v3.0.1/BlockHarbor.exe"],check=True,timeout=185)
    assert digest(old)=="09ef471857b4dbb5faed29e0af995900e6600c381808d4c275568284820381a7"
get_old()
initial_exe = digest(old)
sys.path.insert(0,str(Path("legacy301").resolve()))
from launcher.update_helper import _installer_command
def automatic():
    from launcher.updates import UpdateService, public_release
    from launcher.transfers import TransferManager
    from launcher.version import VERSION
    assert VERSION=="3.0.1"
    for attempt in range(4):
        class Store(dict):
            root=Path(os.environ["RUNNER_TEMP"])/("cold-"+str(attempt))
        settings=Store()
        transfers=TransferManager(settings.root)
        # Keep the application "busy" to inspect the genuine queued handoff before running it below.
        svc=UpdateService(settings,transfers,current_version=VERSION,can_install=lambda:False,request_shutdown=lambda:None)
        try:
            assert svc.automatic_enabled()
            svc.start_auto()
            end=time.monotonic()+120
            while time.monotonic()<end:
                svc.tick_auto()
                if svc.pending: break
                if svc.error or (svc.release and svc.release.get("version")!="4.1.0"): break
                time.sleep(.3)
            print("Old stable client discovered", (svc.release or {}).get("version"),svc.check_status.get("source"),"queued",bool(svc.pending),flush=True)
            assert svc.pending and svc.pending["automatic"] and svc.pending["version"]=="4.1.0", svc.error or "not queued"
            for receipt in [svc.release, public_release(), public_release(tag="v4.1.0")]:
                assert receipt["filename"]==setup and receipt["compatible"] and receipt["sha256"]==meta["sha256"]
                assert receipt["size"]==meta["size"] and not receipt["prerelease"]
                svc._validate_receipt(receipt,require_file=True)
            assert digest(svc.cache/setup)==meta["sha256"]
            print("PASS 3.0.1 automatic discovery, download, hash, stable and tagged manifests and idle queue",flush=True)
            return svc.cache/setup
        except Exception as e:
            if attempt==3: raise
            print("Waiting for public CDN:",type(e).__name__,str(e)[:165],flush=True)
            time.sleep(8*(attempt+1))
        finally:
            svc.close()
            transfers.close()
exe=automatic() if live else root/"dist410"/setup
assert exe.stat().st_size==meta["size"] and digest(exe)==meta["sha256"]
print("Verified installer",digest(exe),flush=True)
ids=["d0123456789abcdef0123456789abcde","c0123456789abcdef0123456789abcde"]
source.mkdir()
db="settings.sqlite3"
# Use the same SQLite test fixture as the commit, with two distinct instances.
fixture=Path("core/src/manager/migration/tests.rs").read_text(encoding="utf-8").split("fn old_store(")[1]
schema=fixture.split('db.execute_batch("')[1].split('").unwrap()')[0]
with contextlib.closing(sqlite3.connect(source/db)) as c:
    c.executescript(schema)
    c.execute("UPDATE settings SET value='1' WHERE key='autoUpdate'")
    c.execute("INSERT INTO settings VALUES ('active',?)",[ids[0]])
    for i,ident in enumerate(ids):
        c.execute("INSERT INTO profiles VALUES (?,?,?,?)",(ident,"Сборка "+str(i+1),["1.20.1","1.21.1"][i],["fabric","vanilla"][i]))
    c.commit()
original=digest(source/db)
files={}
for i,ident in enumerate(ids):
    for suffix in ["saves/Остров/level.dat","saves/Остров/region/r.-1.0.mca","options.txt","config/a.toml","screenshots/test.png","resourcepacks/example.zip"]+([] if i else ["mods/m.jar"]):
        rel=Path("instances")/ident/suffix
        p=source/rel
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(("fixture "+str(i)+" "+suffix).encode())
        files[rel]=digest(p)
cmd=_installer_command(exe,old,True)
print("Testing silent installer using v3.0.1 helper arguments",flush=True)
proc=subprocess.run(cmd,timeout=135)
backup=source/"updates/rollback/BlockHarbor-3.0.1.exe"
print("Installer exit",proc.returncode,"backup",backup.exists(),"installed",(local/"Programs/BlockHarbor/BlockHarbor.exe").exists(),flush=True)
assert proc.returncode==0
assert digest(backup)==initial_exe and digest(old)!=initial_exe
with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4") as k:
    assert winreg.QueryValueEx(k,"DisplayVersion")[0]=="4.1.0"
    assert winreg.QueryValueEx(k,"DisplayName")[0]=="BlockHarbor"
    folder=Path(winreg.QueryValueEx(k,"InstallLocation")[0])
assert folder!=old.parent and folder.name=="BlockHarbor", folder
assert folder==local/"Programs"/"BlockHarbor", folder
assert (folder/"Uninstall.exe").exists()
assert digest(folder/"BlockHarbor.exe")=="97b274db1554ecfc1949c4b483fc2ff5661a5c7b56eea61c5d53137f6ed97447"
print("PASS Windows setup, registration, old EXE backup and 4.1.0 binary",flush=True)

# Only in the isolated hosted runner. The product and the user's WebView
# settings never get these flags. Fixtures contain metadata only, no code.
app_env = os.environ.copy()
if not live:
    import zipfile
    app_env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--force-renderer-accessibility"
    mods=source/"instances"/ids[0]/"mods"
    for i in range(40):
        with zipfile.ZipFile(mods/f"sample{i}.jar","w") as archive:
            archive.writestr("fabric.mod.json",json.dumps(dict(schemaVersion=1,id=f"sample{i}",version="1.0.0",name=f"Sample {i}")))
subprocess.run([str(old)],cwd=old.parent,check=True,timeout=25,env=app_env)

for _ in range(180):
    if (dest/db).exists():
        try:
            with contextlib.closing(sqlite3.connect((dest/db).as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
                prefs=dict(c.execute("select key,value from settings"))
                profiles={row[0] for row in c.execute("select id from profiles")}
            if "bh4:stable3x:imported:v1" in prefs: break
        except sqlite3.Error:
            pass
    time.sleep(.5)
else:
    raise RuntimeError("No migration marker, data roots: "+str((dest.exists(),(dest/db).exists(),(local/"BlockHarbor-4-Backups").exists())))
assert profiles==set(ids),profiles
assert prefs["uiSeason"]=="winter" and "Fox_01" in prefs["bh4:player"] and "4096" in prefs["bh4:player"]
assert digest(source/db)==original
for rel,expected in files.items():
    assert digest(source/rel)==digest(dest/rel)==expected,str(rel)
assert (local/"BlockHarbor-4-Backups").is_dir()
print("PASS old launch path, both profiles, two worlds, regions, options, mods, configs, resource packs, screenshots, player, RAM, season and source integrity",flush=True)

if not live:
    # Use the real Windows accessibility tree, wheel and on-screen hit testing.
    subprocess.run(["pwsh", "-NoProfile", "-File", ".release/scroll-4.1.0.ps1"],
                   env={**os.environ, "BH_TEST_EXE": str(folder / "BlockHarbor.exe")}, check=True, timeout=150)
