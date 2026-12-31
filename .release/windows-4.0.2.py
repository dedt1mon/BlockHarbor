"""Windows-only 3.0.1 -> 4.0.2 smoke test, confined to a disposable GitHub-hosted runner."""
from pathlib import Path
import contextlib, hashlib, json, os, sqlite3, subprocess, sys, time, winreg
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("BH_RUNNER")=="github-hosted"
assert sys.flags.optimize==0
live = sys.argv[1:] == ["--live"]
root = Path(os.environ["RUNNER_TEMP"])
local = Path(os.environ["LOCALAPPDATA"])
source, dest = local/"BlockHarbor", local/"BlockHarbor-4"
assert not source.exists() and not dest.exists()
old = local/"Programs"/"BlockHarbor 3"/"BlockHarbor.exe"
old.parent.mkdir(parents=True,exist_ok=False)
setup = "BlockHarbor-Setup-4.0.2.exe"
meta = json.loads(Path(".release/v4.0.2.json").read_text())[setup]
def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
def get_old():
    subprocess.run(["curl.exe","--fail","--silent","--show-error","--location","--retry","4","--proto","=https","-o",str(old),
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
                if svc.error or (svc.release and svc.release.get("version")!="4.0.2"): break
                time.sleep(.3)
            print("Old stable client discovered", (svc.release or {}).get("version"),svc.check_status.get("source"),"queued",bool(svc.pending),flush=True)
            assert svc.pending and svc.pending["automatic"] and svc.pending["version"]=="4.0.2", svc.error or "not queued"
            for receipt in [svc.release, public_release(), public_release(tag="v4.0.2")]:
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
exe=automatic() if live else root/"dist402"/setup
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
print("Installer exit",proc.returncode,"backup",backup.exists(),"installed",(local/"Programs/BlockHarbor 4/BlockHarbor.exe").exists(),flush=True)
assert proc.returncode==0
assert digest(backup)==initial_exe and digest(old)!=initial_exe
with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4") as k:
    assert winreg.QueryValueEx(k,"DisplayVersion")[0]=="4.0.2"
    folder=Path(winreg.QueryValueEx(k,"InstallLocation")[0])
assert (folder/"Uninstall.exe").exists()
assert digest(folder/"BlockHarbor.exe")=="860f3923c4cf00aea963e3cf126f2613f708e0fbaf20579f4eefd4534687533e"
print("PASS Windows setup, registration, old EXE backup and 4.0.2 binary",flush=True)

# Only in the isolated hosted runner. The product and the user's WebView
# settings never get these flags. Fixtures contain metadata only, no code.
app_env = os.environ.copy()
if not live:
    import socket, zipfile
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    # Keep the test instance independent of the runner's default Edge profile
    # and GPU. Only the launcher child receives these WebView2 overrides.
    web_data = root / "bh402-webview"
    web_data.mkdir()
    app_env["WEBVIEW2_USER_DATA_FOLDER"] = str(web_data)
    app_env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"--remote-debugging-port={port} --remote-debugging-address=127.0.0.1 "
        "--disable-gpu --disable-backgrounding-occluded-windows"
    )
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
    # Drive the installed launcher and its real Rust backend on the test fixture.
    sys.path.insert(0,str(Path("desktop/tests").resolve()))
    from r402_bulk import MEASURE, SETTLE
    from playwright.sync_api import sync_playwright,expect
    with sync_playwright() as pw:
        # Wait for the loopback endpoint before handing it to Playwright.
        # Distinguish a missing WebView from an actual CDP protocol error.
        from http.client import HTTPConnection, HTTPException
        from urllib.parse import urlsplit
        deadline = time.monotonic() + 40
        while True:
            conn = HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                conn.request("GET", "/json/version")
                reply = conn.getresponse()
                if reply.status != 200:
                    raise HTTPException(f"WebView2 returned {reply.status}")
                info = json.loads(reply.read())
                break
            except (OSError, HTTPException) as e:
                if time.monotonic() >= deadline:
                    print("WebView profile initialized:", any(web_data.iterdir()), flush=True)
                    subprocess.run(["powershell.exe","-NoProfile","-Command",
                        "Get-Process BlockHarbor,msedgewebview2 -ErrorAction SilentlyContinue | "
                        "Select-Object Id,ProcessName,MainWindowTitle,Responding,SessionId | Format-Table -AutoSize"])
                    # A native error dialog can block creation of the first webview.
                    import ctypes
                    from ctypes import wintypes
                    user = ctypes.WinDLL("user32")
                    user.FindWindowW.restype = user.FindWindowExW.restype = wintypes.HWND
                    dialog = user.FindWindowW("#32770", "BlockHarbor 4")
                    if dialog:
                        label = None
                        while True:
                            label = user.FindWindowExW(wintypes.HWND(dialog), wintypes.HWND(label), "Static", None)
                            if not label:
                                break
                            message = ctypes.create_unicode_buffer(512)
                            user.GetWindowTextW(wintypes.HWND(label), message, len(message))
                            if message.value:
                                print("Launcher dialog:", message.value, flush=True)
                    raise RuntimeError("No WebView2 endpoint on the disposable runner") from e
                time.sleep(.4)
            finally:
                conn.close()
        ws = urlsplit(info["webSocketDebuggerUrl"])
        assert ws.scheme == "ws" and ws.path.startswith("/devtools/browser/")
        print("Connecting to installed WebView2:", info["Browser"], flush=True)
        browser = pw.chromium.connect_over_cdp(f"ws://127.0.0.1:{port}{ws.path}", timeout=15000)
        context = browser.contexts[0]
        page = next((p for p in context.pages if p.url.startswith("http://tauri.localhost/")), None)
        if page is None:
            page = context.pages[0] if context.pages else context.wait_for_event("page", timeout=20000)
            page.wait_for_url("http://tauri.localhost/**", timeout=20000)
        page.set_default_timeout(18000)
        q = page.locator
        q('aside [data-view="builds"]').click()
        q(f'#library [data-profile="{ids[0]}"] .settings').click()
        page.wait_for_function("() => document.querySelectorAll('#modRows > *').length >= 40")
        all_items=q("#modAll")
        all_items.click()
        expect(q("#modDisable")).to_be_enabled()
        page.evaluate(SETTLE)
        initial=all_items.evaluate(MEASURE)
        assert len(initial["rects"])>=3 and not initial["covered"], initial
        box=q("#modRows").bounding_box()
        assert box and box["height"]>40
        page.mouse.move(box["x"]+box["width"]*.5,box["y"]+box["height"]*.5)
        for delta in [320,40000,-40000]:
            page.mouse.wheel(0,delta)
            page.wait_for_function("""delta => {
                const list=document.querySelector('#modRows');
                return delta<0 ? list.scrollTop<1 : delta===320 ? list.scrollTop>30 :
                   list.scrollTop>0 && list.scrollTop + list.clientHeight >= list.scrollHeight - 1
            }""",arg=delta)
            page.evaluate(SETTLE)
            assert all_items.evaluate(MEASURE)==initial, "Toolbar moved or became obscured"
        expect(all_items).to_have_attribute("aria-pressed","true")
        print("PASS Installed 4.0.2 in WebView2, 40 mod fixtures, selection and button positions invariant at middle, end and top",flush=True)
