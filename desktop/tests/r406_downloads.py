"""Downloads, local history and native update events. No network or real installer."""
import os
from ui import expect, setup, sync_playwright


def open_downloads(p):
    p.wait_for_function("() => !!model")
    p.evaluate("""() => {
        window.journal = {version:"4.0.8", previous:"4.0.7", automatic:true, online:true,
                          channel:"stable", notice:"Обновление применено."};
        mock.maintenance = op => {
            if (op.action === "settings") journal.automatic = op.automatic;
            else if (op.action !== "status") throw Error("Unexpected maintenance action");
            return structuredClone(journal);
        };
        window.updaterEvent = (name, version) =>
            window.dispatchEvent(new CustomEvent("bh-update-" + name, {detail:{version}}));
    }""")
    p.locator("aside [data-view=settings]").click()
    p.locator("#settingsDownloadsTab").click()
    expect(p.locator("#maintAutomatic")).to_be_checked()
    expect(p.locator("#maintNotice")).to_have_count(0)
    expect(p.locator("#maintEmbedded")).not_to_contain_text("Обновление применено")
    expect(p.locator("#maintContent button")).to_have_count(0)


def exercise(browser):
    p, errors = setup(browser, classic=True)
    p.set_default_timeout(6000)
    q, ev = p.locator, p.evaluate
    ev("""() => {
        mock.transfers = ["queued","downloading","verifying","done","failed","cancelled"]
            .map(state => ({state, title:state + ".jar"}));
    }""")
    open_downloads(p)
    clear, entries = q("#clearTransfers"), q("#transferList")
    expect(clear).to_have_text("Очистить")
    expect(clear).to_be_enabled()
    expect(entries.locator("strong")).to_have_text(["BlockHarbor 4.0.8", "BlockHarbor 4.0.7"])
    expect(entries.locator("bdi")).to_have_count(6)
    expect(q("[data-pref-panel=downloads] > #maintEmbedded + #starterPanel + .install-dir + #transferPanel")).to_have_count(1)
    for width in [1280, 840, 560]:
        p.set_viewport_size(dict(width=width, height=670))
        assert ev("""() => {
            const rect = selector => document.querySelector(selector).getBoundingClientRect();
            const directory = rect(".install-dir"), history = rect("#transferPanel");
            return directory.top > Math.max(rect("#maintEmbedded").bottom, rect("#starterPanel").bottom) &&
                   history.top > directory.bottom && Math.abs(history.width - directory.width) < 1;
        }"""), width
        assert clear.evaluate("""b => {
            const rect = n => n.getBoundingClientRect();
            const button = rect(b), heading = rect(b.parentElement), title = rect(b.previousElementSibling);
            return button.left > title.right && Math.abs(button.right - heading.right) < 1 &&
                   Math.abs(button.top + button.bottom - title.top - title.bottom) < 2;
        }"""), width
    entries.scroll_into_view_if_needed()
    assert entries.evaluate("""list => {
        list.scrollTop = list.scrollHeight;
        return list.scrollTop > 0;
    }""")
    expect(entries.locator(".transfer-row").last).to_be_in_viewport()
    p.set_viewport_size(dict(width=1280, height=780))

    # An old local snapshot resolving after clear must not restore the completed items.
    ev("""() => {
        const old = window.__TAURI_INTERNALS__.invoke;
        window.__TAURI_INTERNALS__.invoke = async (cmd, args) => {
            if (cmd === "hub" && args.op.kind === "transfers" && !window.releaseRead) {
                const result = await old(cmd, args);
                await new Promise(r => window.releaseRead = r);
                return result;
            }
            return old(cmd, args);
        };
        window.dispatchEvent(new Event("bh-tray-state"));
    }""")
    p.wait_for_function("() => !!window.releaseRead")
    clear.click()
    ev("releaseRead()")
    expect(entries.locator("strong")).to_have_count(0)
    expect(entries.locator("bdi")).to_have_text(["queued.jar", "downloading.jar", "verifying.jar"])
    assert ev("journal.previous === '4.0.7' && journal.automatic && mock.transfers.length === 3")
    expect(clear).to_be_disabled()
    expect(q("#alerts span")).to_be_visible()
    ev("mock.transfers.forEach(t => t.state = 'done')")
    expect(clear).to_be_enabled()
    clear.click()
    expect(entries.locator(".empty")).to_have_text("История загрузок пуста.")
    p.reload()
    open_downloads(p)
    expect(entries.locator(".empty")).to_be_visible()
    expect(clear).to_be_disabled()

    # The active launcher update is not part of the clearable session list.
    switch, toast = q("#maintAutomatic"), q("#updateStart")
    switch.focus()
    ev("""() => {
        mock.transfers = [{state:"done", title:"BlockHarbor.bhupdate"}];
        window.dispatchEvent(new Event("bh-tray-state"));
        updaterEvent("start", "4.0.9");
    }""")
    expect(switch).to_be_focused()
    expect(toast).to_be_visible()
    expect(toast).to_contain_text("BlockHarbor 4.0.9")
    assert toast.evaluate("n => getComputedStyle(n).pointerEvents === 'none'")
    expect(entries.locator("bdi")).to_have_text("BlockHarbor.bhupdate")
    clear.click()
    expect(entries.locator("strong")).to_have_text("BlockHarbor 4.0.9")
    expect(entries.locator(".pill")).to_have_text("Загрузка…")
    expect(clear).to_be_disabled()
    ev('updaterEvent("start", "")')
    expect(toast).to_be_hidden()
    expect(entries.locator(".empty")).to_be_visible()

    ev("""() => {
        updaterEvent("start", "4.0.9");
        journal.pending = {version:"4.0.9", rollback:false};
        journal.notice = "Автообновление подготовлено.";
        updaterEvent("ready", "4.0.9");
    }""")
    expect(switch).to_be_disabled()
    expect(entries.locator(".pill")).to_have_text("Установится после перезапуска")
    count = ev("mock.calls.filter(([cmd]) => cmd === 'maintenance').length")
    ev('updaterEvent("ready", "4.0.9")')
    assert ev("mock.calls.filter(([cmd]) => cmd === 'maintenance').length") == count
    expect(entries.locator("strong")).to_have_count(1)
    expect(q("#maintEmbedded")).not_to_contain_text("Автообновление подготовлено.")
    expect(clear).to_be_disabled()
    expect(toast).to_be_hidden(timeout=5500)

    # A different installed version is visible even after dismissing its predecessor.
    ev("""async () => {
        Object.assign(journal, {version:"4.0.9", previous:"4.0.8", pending:null, online:false});
        await ReleaseNews.refresh();
    }""")
    expect(entries.locator("strong")).to_have_text("BlockHarbor 4.0.9")
    expect(clear).to_be_enabled()
    ev("BlockHarborLanguage.set('en')")
    expect(clear).to_have_text("Clear")
    expect(q("#updateExplanation")).to_contain_text("restarts automatically")
    expect(q("#updateStart span")).to_have_text("Downloading update")
    clear.click()
    expect(entries.locator(".empty")).to_have_text("Your download history is empty.")
    assert not errors, errors
    p.close()
    print("PASS Downloads: clear completed only, stale reads, version history, live update toast and pending state")


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        exercise(browser)
