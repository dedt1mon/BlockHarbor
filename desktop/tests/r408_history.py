"""Launcher update history, separate dismissals, persistence and localization."""
import os
from ui import expect, setup, sync_playwright


def exercise(browser):
    p, errors = setup(browser, classic=True)
    p.set_default_timeout(6500)
    q, ev = p.locator, p.evaluate
    p.wait_for_function("() => !!model")
    titles = q("#transferList strong")
    cards = q("#notices article")
    dot = q("#alerts span")

    def downloads(history):
        p.wait_for_function("() => !!model")
        ev("""versions => {
            window.state8 = {version:"4.2.0", previous:"4.0.8", automatic:true,
                              channel:"development", history:versions};
            mock.maintenance = () => structuredClone(window.state8);
        }""", history)
        q("aside [data-view=settings]").click()
        q("#settingsDownloadsTab").click()
        expect(q("#maintAutomatic")).to_be_checked()

    # Versions omitted by an update must not become downloads just because
    # their changelog is bundled. Ignore duplicates, paths and bad metadata.
    ev("""() => {
        localStorage.setItem("bh4:transfers:versions", "{bad");
        localStorage.setItem("bh4:releases:announced", "null");
    }""")
    p.reload()
    downloads(["4.0.6","4.2.0","4.0.4","4.0.4","3.0.1","4.0.5-alpha.1",None,"<img>"])
    names = ["BlockHarbor 4.2.0"] + [f"BlockHarbor 4.0.{i}" for i in [8,6,4]]
    expect(titles).to_have_text(names)
    expect(q("#transferList .pill")).to_have_text(["Установлено"] + ["Ранее получено"]*3)
    expect(dot).to_be_visible()
    q("#alerts").click()
    expect(q("#notices strong")).to_have_text(["BlockHarbor 4.2.0","BlockHarbor 4.1.0"] + [f"BlockHarbor 4.0.{i}" for i in range(8,-1,-1)])
    expect(cards.nth(1).locator("li")).to_have_count(3)
    expect(cards.nth(2).locator("li")).to_have_count(3)
    expect(cards.last).to_contain_text("Rust")
    expect(dot).to_be_hidden()
    for lang in ["en","ar","ru"]:
        ev("code => BlockHarborLanguage.set(code)", lang)
        expect(cards.nth(1).locator("li").first).to_contain_text("BlockHarbor")
        if lang != "ru":
            assert not ev("() => /[А-Яа-яЁё]/.test(document.querySelector('#notices').innerText)")
    q("#clearAlerts").click()
    expect(cards).to_have_count(0)
    p.keyboard.press("Escape")
    expect(titles).to_have_text(names)
    p.reload()
    downloads(["4.2.0"])
    expect(titles).to_have_text(names)
    expect(dot).to_be_hidden()
    # Clearing downloads must not dismiss a new notification or cancel a
    # signed update. Later versions are sorted by numbers, never as text.
    ev("""async () => {
        state8.pending = {version:"4.2.9",rollback:false};
        await ReleaseNews.refresh();
        await ReleaseNews.refresh();
    }""")
    expect(titles).to_have_text(["BlockHarbor 4.2.9", *names])
    expect(dot).to_be_visible()
    q("#clearTransfers").click()
    expect(titles).to_have_text(["BlockHarbor 4.2.9"])
    expect(q("#clearTransfers")).to_be_disabled()
    expect(dot).to_be_visible()
    q("#alerts").click()
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("4.2.9")
    p.keyboard.press("Escape")
    p.reload()
    downloads(["4.2.0","4.0.6","4.0.4"])
    expect(titles).to_have_text(["BlockHarbor 4.2.9"])
    ev("""async () => {
        Object.assign(state8, {version:"4.2.10", previous:"4.2.9", pending:null});
        await ReleaseNews.refresh();
    }""")
    expect(titles).to_have_text(["BlockHarbor 4.2.10", "BlockHarbor 4.2.9"])
    expect(q("#transferList .pill")).to_have_text(["Установлено", "Ранее получено"])
    assert not errors, errors
    p.close()
    print("PASS signed version history, offline notices, numeric order, independent clears and reload")


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        exercise(browser)
