"""Run with python desktop/tests/ui.py after pip install playwright and playwright install chromium.

Set CHROMIUM to reuse an executable and TAURI_BUNDLE for the real Tauri JS bundle.
The IPC boundary is mocked. No network or user files are used by the app.
"""
from pathlib import Path
import json
import mimetypes
import os

from playwright.sync_api import sync_playwright, expect

HERE = Path(__file__).resolve().parent
UI = Path(os.getenv("BH_UI_DIR", HERE.parent / "ui"))
PROJECT = HERE.parent.parent
CSP = json.loads((HERE.parent / "tauri.conf.json").read_text(encoding="utf-8"))["app"]["security"]["csp"]


def check_dynamic_picker(field):
    """R63.1. Exercise a control after the actual screen creates it."""
    if not field.evaluate("e=>CSS.supports('appearance','base-select')"):
        return
    field.click()
    field.evaluate("""e=>{
        const rect=e.getBoundingClientRect(), popup=getComputedStyle(e,"::picker(select)");
        const x=parseFloat(popup.left), w=parseFloat(popup.width), h=parseFloat(popup.height);
        const step=e.options[0].getBoundingClientRect().height, n=(h-12)/step;
        if (!(e.matches(":open") && Math.abs(x-rect.left)<=1 && Math.abs(x+w-rect.right)<=1 &&
                n>=0.99 && n<=5.01 && Math.abs(n-Math.round(n))<0.01 &&
                Math.round(n)<=e.options.length && popup.overflowY==="auto"))
            throw Error("Dynamic picker "+JSON.stringify({id:e.id,x,w,h,rect,n}));
    }""")
    field.page.keyboard.press("Escape")
    assert not field.evaluate("e=>e.matches(':open')")


def open_create(page):
    if not page.locator("#newBuild").is_visible():
        page.locator("aside [data-view=builds]").click()
    page.locator("#newBuild").click()


def setup(browser, invoke=None, *, classic=False):
    catalog = json.loads((PROJECT / "core/src/mojang.json").read_text(encoding="utf-8"))["versions"]
    versions = [{key: item[key] for key in ("id", "type")} for item in catalog]
    page = browser.new_page(viewport={"width": 1280, "height": 780}, reduced_motion="reduce",
                            device_scale_factor=float(os.getenv("SCALE_FACTOR", "1")))
    page.set_default_timeout(13000)
    page.set_default_navigation_timeout(55000)
    if not classic:
        # Simulate updating over a WebView profile that used the old navigation.
        page.add_init_script("localStorage.setItem('bh16.layout', 'expanded')")
    errors = []

    def serve(route):
        name = route.request.url.removeprefix("http://tauri.localhost/")
        if "/" in name or not (UI / name).is_file():
            errors.append(route.request.url)
            return route.abort()
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        route.fulfill(path=UI / name, content_type=mime, headers={"Content-Security-Policy": CSP})

    page.route("**/*", serve)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    mock = (HERE / "mock.js").read_text(encoding="utf-8")
    if invoke:
        if pid := os.getenv("BH_TEST_GAME_PID"):
            from r16_game import progress_bridge
            invoke = progress_bridge(invoke, int(pid))
        page.expose_function("testInvoke", invoke)
        mock = """(() => {
            async function invoke(command, args) {
                if (command.startsWith("plugin:window|")) return false;
                const r = await window.testInvoke(command, args || {});
                if ("Err" in r) throw r.Err;
                return r.Ok;
            }
            window.__TAURI_INTERNALS__ = {invoke, metadata: {currentWindow: {label: "main"}}};
            window.__TAURI__ = {core: {invoke}};
        })();"""
    bundle = os.getenv("TAURI_BUNDLE")
    if bundle:
        mock += "\n" + Path(bundle).read_text(encoding="utf-8")
    page.add_init_script("window.testCatalog=" + json.dumps(versions) + ";\n" + mock)
    page.goto("http://tauri.localhost/index.html")
    return page, errors


def snapshot(page, name):
    if folder := os.getenv("SCREENSHOTS"):
        out = Path(folder)
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=out / f"{name}.png")


def launches(p):
    q = p.locator
    expect(q("#play")).to_have_text("Играть")
    q("#play").click()
    expect(q("#identity")).to_be_visible()
    expect(q("#player,#memoryMb,#memoryField,dialog[open]")).to_have_count(0)
    expect(q("#profileLogin")).to_have_count(0)
    expect(q("#nick")).to_have_value("")
    expect(q("#nick")).to_be_focused()
    assert not p.evaluate("mock.calls.some(([k])=>['preferences', 'launch'].includes(k))")
    snapshot(p, "first-play")
    expect(q("#profileSaveRetry,#retryProfile,#cancelProfile")).to_have_count(0)
    for bad in ("ab", "тест", "two words", "a@b", "<me>", "12345678901234567", " foo "):
        q("#nick").fill(bad)
        expect(q("#importIssue")).to_have_text("Ник должен содержать от 3 до 16 латинских букв, цифр или знаков подчёркивания.")
        q("#nick").press("Enter")
        expect(q("#importIssue")).to_be_visible()
        expect(q("#nick")).to_have_attribute("aria-invalid","true")
    assert not p.evaluate("mock.calls.some(([k])=>['preferences', 'launch'].includes(k))")
    p.evaluate("mock.failWrite=true")
    q("#nick").fill("Test_Player")
    q("#nick").press("Enter")
    expect(q("#importIssue")).to_contain_text("Не удалось")
    assert not p.evaluate("mock.calls.some(([k])=>k==='launch')")
    p.evaluate("mock.failWrite=false")
    q("#nick").press("Enter")
    expect(q("#topUser")).to_have_text("Test_Player")
    expect(q("#profileLogin")).to_have_count(0)
    home(p)
    q("#play").click()
    expect(q("#stage")).to_have_text("Проверка Java")
    expect(q("#topUser")).to_have_text("Test_Player")
    assert p.evaluate("mock.state.memoryMb") == 4096
    expect(q("#play")).to_be_disabled()
    expect(q("#checkBuild")).to_have_count(0)
    snapshot(p, "launch")
    q("#cancel").click()
    expect(q("#message")).to_have_text("Запуск отменён")
    q("#play").click()
    p.evaluate("mock.play()")
    expect(q("#metric")).to_have_text("PID 12345")
    expect(q("#cancel")).not_to_be_visible()
    expect(q("#downloadToggle")).to_have_attribute("aria-expanded","false")
    expect(q("#playingHint")).to_be_hidden()
    q("#downloadToggle").click()
    expect(q("#playingHint")).to_be_visible()
    expect(q("#homeBuild")).to_be_enabled()
    build_tools(p)
    expect(q("#contentPlayer")).to_have_count(0)
    expect(q("#contentLogs")).to_have_count(0)
    snapshot(p, "playing")
    p.evaluate("Object.assign(mock.progress, {success:false, stage:'Оставь окно открытым.'})")
    expect(q("#playingHint")).to_have_text("Оставь окно открытым.")
    p.evaluate("mock.progress.success=true")
    expect(q("#playingHint")).to_contain_text("Тихая гавань")
    expect(q("#play")).to_have_text("Запустить ещё")
    expect(q("#play")).to_be_enabled()
    q('[data-view="builds"]').click()
    running=p.evaluate("gameSession().id")
    expect(q(f'#library [data-profile="{running}"] .trash')).to_be_disabled()
    expect(q(f'#library [data-profile]:not([data-profile="{running}"]) .trash').first).to_be_enabled()
    q('[data-view="settings"]').click()
    expect(q("#ram")).to_be_enabled()
    expect(q('[data-season-choice="autumn"]')).to_be_enabled()
    q('[data-view="home"]').click()
    p.evaluate("mock.exit(0)")
    p.wait_for_function("() => !job")
    expect(q("#message")).not_to_have_text("Игра закрыта")
    expect(q("#play")).to_be_enabled()
    q("[data-view=skins]").click()
    expect(q("#nick")).to_have_value("Test_Player")
    q("#nick").fill("Test_Gamer")
    q("#nick").press("Enter")
    expect(q("#topUser")).to_have_text("Test_Gamer")
    assert p.evaluate("mock.state.memoryMb") == 4096
    q('[data-view="home"]').click()
    p.evaluate("mock.rejectLaunch=true")
    q("#play").click()
    p.wait_for_function("() => !job")
    expect(q("#crash")).to_have_count(0)
    p.evaluate("mock.rejectLaunch=false")
    q("#play").click()
    p.evaluate("mock.play(); mock.snapshot()")
    p.reload()
    expect(q("#metric")).to_have_text("PID 12345")
    expect(q("#play")).to_have_text("Запустить ещё")
    expect(q("#play")).to_be_enabled()
    q('[data-native-window="close"]').click()
    assert p.evaluate("mock.progress.playing && !mock.calls.some(([k])=>k==='cancel')")
    p.evaluate("mock.exit(1,'Недостаточно памяти. Выдели больше памяти для игры.'); mock.snapshot()")
    p.wait_for_function("() => !job")
    expect(q("body")).not_to_contain_text("Недостаточно памяти")
    q("#alerts").click()
    expect(q("#notices")).not_to_contain_text("Недостаточно памяти")
    p.keyboard.press("Escape")
    p.reload()
    expect(q("#play")).to_be_enabled()
    for view in ("coop", "home"):
        q(f"[data-view={view}]").click()
        expect(q("#crash")).to_have_count(0)
        expect(q("#goToDiagnostics")).to_be_hidden()
        expect(q("body")).not_to_contain_text("Недостаточно памяти")
    snapshot(p, "crash-quiet")


def home(p):
    p.locator('[data-view="home"]').click()
    expect(p.locator("#home")).to_be_visible()


def build_tools(p):
    """Use the same add-ons route as a player, including after WebView reload."""
    q = p.locator
    if not q("#contents").is_visible():
        home(p)
        p.evaluate("""() => {
            mock.mods ??= async (_id, op) => {
                if (op.action !== "list") throw Error("Unexpected mod request");
                return {items: [], canUndo: false};
            };
        }""")
        if p.evaluate("active().loader==='vanilla'"):
            expect(q('#additionPanel [data-kind="mods"]')).to_be_hidden()
            q('#additionPanel [data-home-page="diagnostics"]').click()
        else:
            q('#additionPanel [data-kind="mods"]').click()
    expect(q("#instanceFolder")).to_be_visible()
    expect(q("#checkBuild,#contentExtra,#contentOpen")).to_have_count(0)


def other_loaders(p):
    """After the full Fabric flow, verify dispatch for each remaining profile type."""
    q = p.locator
    p.set_viewport_size({"width": 960, "height": 640})
    q('[data-view="home"]').click()
    for label in ("Vanilla", "Forge", "NeoForge", "Fabric"):
        q("#newBuild").click()
        q("#name").fill(label)
        q("#game").select_option("1.21.1")
        q("#loader").select_option(label.lower())
        q("#save").click()
        expect(q("#editor")).to_be_hidden()
        home(p)
        q("#homeBuild").select_option(p.evaluate("mock.state.profiles.at(-1).id"))
        p.wait_for_function("()=>!pendingSelections")
        expect(q("#home .tags")).to_contain_text(label)
        build_tools(p)
        expect(q("#contentLoader,#contentGame")).to_have_count(0)
        expect(q("#backFromView")).to_have_text("К списку сборок")
        assert p.evaluate("active().loader") == label.lower()
        assert p.evaluate("!active().installed")
        p.evaluate("start('install')")
        expect(q("#task")).to_be_visible()
        p.evaluate("mock.finish(true)")
        p.wait_for_function("() => active().installed && !busy()")
        home(p)
        q("#play").click()
        expect(q("#stage")).to_have_text("Проверка Java")
        assert p.evaluate("mock.progress.kind === 'launch' && mock.progress.id === mock.state.active")
        p.evaluate("mock.exit(0)")
        p.wait_for_function("() => !busy()")
        expect(q("#message")).not_to_have_text("Игра закрыта")
        expect(q("#play")).to_be_enabled()


def local_profile(p):
    """No sign-in RPC or account switches, including with stale state."""
    q = p.locator
    p.set_viewport_size({"width": 1180, "height": 720})
    # A network failure has inline recovery without posting to the release feed.
    # Stub only its status read, keeping this test's builds and account intact.
    p.evaluate("""() => {
        mock.maintenance = async op => {
            if (op.action !== "status") throw Error("Unexpected maintenance request");
            return {version: "3.1.0", channel: "development", automatic: false, online: false};
        };
    }""")
    build_tools(p)
    p.evaluate("start('install')")
    p.evaluate("mock.finish(false, 'Прокси не установил соединение с piston-meta.mojang.com.')")
    expect(q("#message")).to_contain_text("piston-meta")
    expect(q("#operationError")).to_contain_text("piston-meta")
    expect(q("#networkMode,#goToNetwork,#notice")).to_have_count(0)
    q("#alerts").click()
    expect(q("#notices")).not_to_contain_text("piston-meta")
    expect(q("#alerts span")).to_be_hidden()
    p.keyboard.press("Escape")
    assert p.evaluate("mock.state.networkMode") == "auto"
    q("[data-view=settings]").click()
    q("#settingsGeneralTab").click()
    expect(q("#mode,#advancedAuth,#clientId,#savePlayer,#signOut,#deviceCode,#forgetAccount,#prism")).to_have_count(0)
    assert not p.evaluate("mock.calls.some(([cmd])=>['account','sign_in','sign_out','prism'].includes(cmd))")
    # Simulate a 64 GiB computer while this browser runs in a smaller VM.
    p.evaluate("""() => { mock.state.maxMemoryMb=model.maxMemoryMb=65536;
        mock.state.accountMode=model.accountMode='microsoft';
        mock.state.microsoftName=model.microsoftName='Obsolete';
        Preferences19.render(); }""")
    expect(q("#ram")).to_have_attribute("max","65536")
    q("#ram").fill("64512")
    q("#ram").press("ArrowRight")
    p.wait_for_function("() => model.memoryMb===65536")
    expect(q("#ram")).to_have_value("65536")
    expect(q("[data-memory-step]")).to_have_count(0)
    q("[data-view=home]").click()
    expect(q("#topUser")).not_to_have_text("Obsolete")
    q("[data-view=skins]").click()
    expect(q("#microsoftNickHint,#profileJavaName,#realName")).to_have_count(0)
    expect(q("#nick")).to_have_value(p.evaluate("model.nickname"))


def flows(p):
    q = p.locator
    expect(q("#classicWelcome")).to_be_visible()
    snapshot(p, "welcome")
    assert q("#windowBar[data-tauri-drag-region]").count() == 1
    for cmd in ("minimize", "maximize", "close"):
        q(f'[data-native-window="{cmd}"]').click()
    assert p.evaluate("mock.calls.filter(([k])=>k.startsWith('plugin:') && !k.includes('is_maximized')).map(([k])=>k)") == [
        "plugin:window|minimize", "plugin:window|toggle_maximize", "plugin:window|close"]
    # Legacy fallback when both the embedded preview and first IPC are missing.
    p.evaluate("bundledEditorPreview=()=>null;games=undefined;mock.failCatalog=true")
    open_create(p)
    expect(q("#importIssue")).to_have_text("Не удалось открыть список версий.")
    expect(q("#save")).to_be_disabled()
    p.evaluate("mock.failCatalog=false")
    q("#retryCatalog").click()
    expect(q("#game option").first).to_have_count(1)
    snapshot(p, "editor")
    q("#save").click()
    expect(q("#name")).to_have_attribute("aria-invalid", "true")
    expect(q("#importIssue")).to_be_hidden()
    q("#name").fill("Тихая гавань")
    for kind in ("snapshot", "old_alpha", "old_beta", "release"):
        expected = p.evaluate("(kind) => testCatalog.filter(v => v.type === kind).length", kind)
        expect(q(f'#game option[data-type="{kind}"]')).to_have_count(expected)
    q("#game").select_option("1.20.1")
    q("#loader").select_option("fabric")
    expect(q("#buildOptions,#buildRefresh,#manual")).to_have_count(0)
    expect(q("#manual")).to_be_hidden()
    # Default choice follows the latest valid loader response.
    expect(q("#loaderVersion option")).to_have_text(["★ 0.18.6", "0.17.3"])
    expect(q("#loaderVersion")).to_have_value("0.18.6")
    q("#save").click()
    expect(q("#editor")).to_be_hidden()
    home(p)
    expect(q("#heroTitle")).to_have_text("Тихая гавань")
    expect(q("#play")).to_be_visible()
    expect(q("#play")).to_have_text("Играть")
    assert p.evaluate("mock.calls.some(([k]) => k === 'loaders')")
    assert p.evaluate("mock.state.profiles[0].loaderVersion") == "0.18.6"
    snapshot(p, "home")
    q("#newBuild").click()
    q("#name").fill("Дальний остров")
    q("#game").select_option("1.20.1")
    expect(q("#loader option[value=quilt]")).to_have_count(0)
    q("#loader").select_option("neoforge")
    expect(q("#loaderHint")).to_contain_text("нет версий NeoForge")
    q("#loader").select_option("forge")
    q("#loader").select_option("fabric")
    q("#loaderVersion").select_option("0.17.3")
    p.wait_for_timeout(330)  # Delayed Forge result must not overwrite Fabric selection.
    expect(q("#loaderVersion")).to_have_value("0.17.3")
    snapshot(p, "loader")
    p.evaluate("mock.failWrite=true")
    q("#save").click()
    expect(q("#importIssue")).to_have_text("Не удалось изменить сборку.")
    p.evaluate("mock.failWrite=false")
    q("#save").click()
    expect(q("#editor")).to_be_hidden()
    home(p)
    expect(q("#heroTitle")).to_have_text("Тихая гавань")
    q("#homeBuild").select_option("2")
    p.wait_for_function("()=>!pendingSelections")
    expect(q("#heroTitle")).to_have_text("Дальний остров")
    assert p.evaluate("active().loaderVersion") == "0.17.3"
    q("#newBuild").click()
    q("#name").fill("Моя сборка")
    expect(q("#loader")).to_have_value("forge")
    q("#loader").select_option("vanilla")
    expect(q("#manual")).not_to_be_visible()
    q("#save").click()
    expect(q("#editor")).to_be_hidden()
    home(p)
    expect(q("#heroTitle")).to_have_text("Дальний остров")
    q("#homeBuild").select_option("3")
    p.wait_for_function("()=>!pendingSelections")
    expect(q("#heroTitle")).to_have_text("Моя сборка")
    assert p.evaluate("mock.state.profiles.at(-1).loaderVersion") is None
    q('[data-view="builds"]').click()
    q('[data-profile="1"] strong').dblclick()
    expect(q("#library .build-title-input")).to_have_value("Тихая гавань")
    assert p.evaluate("mock.state.active") == "3"
    name = '<img src="x"> & «Дом»'
    q("#library .build-title-input").fill(name)
    p.keyboard.press("Enter")
    expect(q('[data-profile="1"] strong')).to_have_text(name)
    # The screenshot viewer has a permanent, empty image preview.
    assert q("#library img, img[src=x]").count() == 0
    q('[data-profile="1"] .star').press("F2")
    q("#library .build-title-input").fill("Лесная тропа")
    p.keyboard.press("Enter")
    expect(q('[data-profile="1"] strong')).to_have_text("Лесная тропа")
    q('[data-profile="2"] .star').click()
    assert q("#library .build-row").first.get_attribute("data-profile") == "2"
    q("#query").fill("Fabric")
    expect(q("#library .build-row:visible")).to_have_count(2)
    q("#query").fill("")
    q('[data-profile="2"] strong').click()
    expect(q('#library button.build-pick, #library .active')).to_have_count(0)
    snapshot(p, "library")
    q('[data-profile="2"] .trash').click()
    expect(q("#deletedCount")).to_contain_text("1")
    q("#deletedBuilds summary").click()
    expect(q("#deleted .build-row")).to_have_count(1)
    q("#deleted button:not(.media-purge)").click()
    expect(q("#buildArchive")).to_be_hidden()
    q("#alerts").click()
    expect(q("#notices")).not_to_contain_text("восстановлена")
    q("#inbox [data-close-box]").click()
    q('[data-view="settings"]').click()
    for season in ("spring", "summer", "autumn", "auto", "winter"):
        q(f'[data-season-choice="{season}"]').click()
        expect(q(f'[data-season-choice="{season}"]')).to_have_attribute("aria-pressed", "true")
        if season != "auto":
            expect(q("html")).to_have_attribute("data-season", season)
    snapshot(p, "settings")
    q('[data-view="home"]').click()
    q("#homeBuild").select_option("1")
    expect(q("#heroTitle")).to_have_text("Лесная тропа")
    build_tools(p)
    q("#contentTitle").press("F2")
    expect(q("#contentTitle input")).to_be_focused()
    q("#contentTitle input").fill("Тихая гавань")
    p.keyboard.press("Enter")
    expect(q("#contentTitle")).to_have_text("Тихая гавань")
    p.evaluate("mock.rejectInstallation=true")
    p.evaluate("start('install')")
    expect(q("#message")).to_have_text("Папка игры недоступна.")
    p.wait_for_function("() => !busy()")
    p.evaluate("mock.rejectInstallation=false")
    p.evaluate("start('install')")
    expect(q("#task")).to_be_visible()
    expect(q("#newBuild")).to_be_enabled()
    expect(q("#homeBuild")).to_be_enabled()
    q("#contentTitle").dblclick()
    expect(q("#contentTitle input")).to_have_count(1)
    q("#contentTitle input").press("Escape")
    expect(q("#metric")).to_have_text("3 / 25")
    snapshot(p, "progress")
    q('[data-view="builds"]').click()
    expect(q('[data-profile="1"] .trash')).to_be_disabled()
    q("#cancel").click()
    expect(q("#task")).not_to_be_visible()
    expect(q("#message")).to_have_text("Установка отменена")
    expect(q("#newBuild")).to_be_enabled()
    build_tools(p)
    p.evaluate("start('install')")
    p.evaluate("mock.finish(false, 'Ошибка сети')")
    expect(q("#message")).to_have_text("Ошибка сети")
    p.evaluate("start('install')")
    p.evaluate("mock.finish(true)")
    p.wait_for_function("() => active().installed && !busy()")
    assert p.evaluate("[active().javaMajor, active().installedVersion]") == [17, "0.18.6"]
    snapshot(p, "installed")
    p.evaluate("start('install')")
    expect(q("#task")).to_be_visible()
    p.evaluate("mock.finish(true)")
    expect(q("#task")).not_to_be_visible()
    home(p)
    launches(p)
    for width, height in ((1360, 840), (960, 640), (690, 460), (500, 370), (480, 360)):
        p.set_viewport_size({"width": width, "height": height})
        for tab in ("home", "builds", "settings"):
            q(f'[data-view="{tab}"]').click()
            assert p.evaluate("""() => [document.documentElement, document.querySelector("main"),
                document.querySelector("aside")].every(e=>e.scrollWidth<=e.clientWidth+1)"""), (tab, width)
            snapshot(p, f"{tab}-{width}")
    q('[data-view="home"]').click()
    q("#newBuild").click()
    expect(q("#name")).to_have_attribute("maxlength","24")
    q("#name").fill("С" * 48)
    expect(q("#name")).to_have_value("С" * 24)
    q("#save").click()
    expect(q("#editor")).to_be_hidden()
    home(p)
    expect(q("#heroTitle")).to_have_text("Тихая гавань")
    q("#homeBuild").select_option(p.evaluate("mock.state.profiles.at(-1).id"))
    p.wait_for_function("()=>!pendingSelections")
    expect(q("#heroTitle")).to_have_text("С" * 24)
    for tab in ("home", "builds"):
        q(f'[data-view="{tab}"]').click()
        assert p.evaluate("""() => [...document.querySelectorAll("main, .hero, .build-row")]
                .every(e=>e.scrollWidth<=e.clientWidth+1)"""), tab


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), headless=True)
        page, errors = setup(browser, classic=True)
        try:
            flows(page)
            other_loaders(page)
            local_profile(page)
            assert not errors, errors
            print("Passed: window, profiles, versions, trash, seasons, install, cancel, retry, play for all four loaders, prefs, recovery, responsive UI, network settings, local-only launch, 64 GiB selector.")
        finally:
            if errors:
                print(errors)
            browser.close()
