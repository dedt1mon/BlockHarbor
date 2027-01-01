"""4.1.0. Release feed, seen/dismissed states and fixed header actions, offline."""
import os
from ui import expect, setup, sync_playwright, snapshot


def background_update(browser):
    p, errors = setup(browser, classic=True)
    p.set_default_timeout(13000)
    q, ev = p.locator, p.evaluate
    p.wait_for_function("() => !!model")
    ev("""() => {
        window.journal = {version:"4.1.0", channel:"development", online:true, automatic:true};
        mock.maintenance = op => {
            if (op.action === 'settings') journal.automatic = op.automatic;
            else if (op.action !== 'status') throw Error('Unexpected maintenance action');
            return structuredClone(journal);
        };
    }""")
    q('aside [data-view=settings]').click()
    q('#settingsDownloadsTab').click()
    switch = q('#maintAutomatic')
    expect(switch).to_be_checked()
    switch.click()
    expect(switch).not_to_be_checked()
    switch.click()
    expect(switch).to_be_checked()
    expect(switch).to_be_enabled()
    q('#alerts').click()
    p.keyboard.press('Escape')
    expect(q('#alerts span')).to_be_hidden()
    # Run a single real journal refresh with synthetic IPC after a background download.
    ev("""async () => {
        journal.pending = {version:"4.1.9", rollback:false};
        journal.notice = 'Автообновление подготовлено. Новая версия откроется при следующем запуске.';
        await ReleaseNews.refresh();
    }""")
    expect(switch).to_be_disabled()
    expect(q('#maintNotice')).to_have_count(0)
    expect(q('#maintContent')).not_to_contain_text('Автообновление подготовлено.')
    expect(q('#transferList .transfer-row')).to_have_count(2)
    expect(q('#transferList strong')).to_have_text(['BlockHarbor 4.1.9','BlockHarbor 4.1.0'])
    expect(q('#transferList .pill')).to_have_text(['Установится после перезапуска','Установлено'])
    expect(q('#alerts span')).to_be_visible()
    q('#alerts').click()
    expect(q('#notices article')).to_have_count(11)
    q('#clearAlerts').click()
    p.keyboard.press('Escape')
    ev('ReleaseNews.refresh()')
    expect(q('#alerts span')).to_be_hidden()
    q('#alerts').click()
    expect(q('#notices article')).to_have_count(0)
    assert not errors, errors
    p.close()
    print("PASS automatic updates toggle, live pending state, restart notice and persistent dismissal")


def exercise(browser):
    p, errors = setup(browser, classic=True)
    p.set_default_timeout(13000)
    q, ev = p.locator, p.evaluate
    bell, dot, entries = q("#alerts"), q("#alerts span"), q("#notices article")
    p.wait_for_function("() => !!model")
    expect(dot).to_be_visible()
    bell.click()
    expect(entries).to_have_count(10)
    expect(entries.first.locator("strong")).to_have_text("BlockHarbor 4.1.0")
    notes = entries.first.locator("li")
    expect(notes).to_have_count(3)
    expect(notes.nth(0)).to_have_text("BlockHarbor показывает, какие версии дополнений уже установлены, даже если они выключены.")
    expect(notes.nth(1)).to_have_text("Другую версию можно выбрать прямо в карточке. Датапаки устанавливаются только в выбранный мир.")
    expect(notes.nth(2)).to_have_text("Резервные копии можно создавать и восстанавливать в списке карт. Перед восстановлением сохраняется текущий мир.")
    assert ev("localStorage.getItem('bh4:releases:read:4.1.0')") == "1"
    expect(dot).to_be_hidden()
    snapshot(p, "v404-release")
    # Verify that the rendered feed follows the live locale, including
    # the new per-version entries in all ten languages.
    steam_keys = ["steamMissing", "steamLogin", "steamStopped", "steamUnavailable",
                  "steamWaiting", "steamTimeout"]
    seen = [set() for _ in range(5 + len(steam_keys))]
    for lang in ev("Object.keys(Coop.locales)"):
        ev("lang => BlockHarborLanguage.set(lang)", lang)
        body = tuple(notes.all_text_contents())
        assert len(body) == 3 and all(len(v) > 10 for v in body), (lang, body)
        assert len(set(body)) == 3, (lang, body)
        descriptions = ev("""() => ['Введи название сборки.', 'Порт не найден.']
          .map(s => BlockHarborLanguage.text(s))""")
        assert all(descriptions), (lang, descriptions)
        # Check the locale itself, without a fallback to Russian. These action
        # prompts must never become entries in the release feed.
        prompts = ev("([code,keys]) => keys.map(k => coopText[code][k])", [lang, steam_keys])
        assert all(text and "Steam" in text for text in prompts), (lang, prompts)
        assert len(set(prompts)) == len(steam_keys), (lang, prompts)
        assert not set(prompts).intersection(body)
        if lang == "ru":
            assert prompts[0] == "Установи Steam, чтобы играть по сети."
        expect(q("#notices a")).to_have_count(0)
        for translations, line in zip(seen, [*body, *descriptions, *prompts]):
            translations.add(line)
    assert all(len(translations) == 10 for translations in seen)
    ev("BlockHarborLanguage.set('ru')")
    p.keyboard.press("Escape")
    p.reload()
    p.wait_for_function("() => !!model")
    expect(dot).to_be_hidden()
    ev("""() => {
        for (let i=0; i<60; i++) notify("Личное действие " + i);
        report("Ошибка сети");
        ReleaseNews.sync({version:"4.1.0", previous:"3.0.0",
            pending:{version:"3.0.0",rollback:true}, notice:"Служебное сообщение"});
    }""")
    expect(dot).to_be_hidden()
    expect(q("#operationError")).to_contain_text("Ошибка сети")
    q("#dismissIssue").click()
    bell.click()
    expect(q("#inbox #noticeActions")).to_have_count(0)
    expect(entries).to_have_count(10)
    for value in ["Личное действие", "Ошибка сети", "Служебное сообщение", "3.0.0"]:
        expect(q("#notices")).not_to_contain_text(value)
    p.keyboard.press("Escape")
    ev("""() => {
        window.offer={version:"4.1.0", available:{version:"4.1.9",notes:
            "<a href='https://invalid.test'>link</a>\\n" + "x".repeat(720)}};
        ReleaseNews.sync(window.offer);
    }""")
    expect(dot).to_be_visible()
    bell.click()
    expect(entries).to_have_count(11)
    expect(entries.first).to_contain_text("<a href=")
    expect(q("#notices a")).to_have_count(0)
    expect(dot).to_be_hidden()
    ev("ReleaseNews.sync({...window.offer, pending:{version:'4.1.9',rollback:false}})")
    expect(entries.first).to_contain_text("Установится после перезапуска")
    expect(entries).to_have_count(11)
    for width in (1320, 870, 480):
        p.set_viewport_size(dict(width=width, height=690))
        button = q("#clearAlerts")
        expect(button).to_have_text("")
        expect(button).to_have_accessible_name("Очистить историю")
        expect(button.locator("svg")).to_have_count(1)
        assert button.evaluate("""b=>{
          const close=b.nextElementSibling, list=document.getElementById('notices');
          const rect=n=>n.getBoundingClientRect(), btn=rect(b), cross=rect(close);
          if(!(close.hasAttribute('data-close-box')&&btn.right<=cross.left &&
               Math.abs(btn.top-cross.top)<1 && btn.height===cross.height &&
               btn.width<=36 && btn.bottom<=rect(list).top+1)) return false;
          list.scrollTop=list.scrollHeight;
          return list.scrollTop>0 && Math.abs(rect(b).top-btn.top)<1 &&
                 document.getElementById("inbox").scrollTop===0;
        }""")
        assert q("#inbox").evaluate("n=>n.scrollWidth<=n.clientWidth+1")
    button.click()
    expect(button).to_be_hidden()
    expect(entries).to_have_count(0)
    expect(dot).to_be_hidden()
    expect(q("#inbox #openReleases,#inbox #releaseError,#inbox a")).to_have_count(0)
    expect(q("#inbox [data-close-box]")).to_be_focused()
    p.keyboard.press("Escape")
    p.reload()
    p.wait_for_function("() => !!model")
    ev("ReleaseNews.sync({version:'4.1.0', pending:{version:'4.1.9'}})")
    expect(dot).to_be_hidden()
    bell.click()
    expect(entries).to_have_count(0)
    expect(q("#inbox")).not_to_contain_text("GitHub")
    p.keyboard.press("Escape")
    ev("""async () => {
       mock.maintenance = () => new Promise(r=>window.finishRead=r);
       window.oldRead = ReleaseNews.refresh();
    }""")
    p.wait_for_function("() => !!window.finishRead")
    ev("""async () => {
        ReleaseNews.sync({version:"4.1.0",available:{version:"4.1.10"}});
        finishRead({version:"4.1.0", available:null});
        await window.oldRead;
    }""")
    expect(dot).to_be_visible()
    bell.click()
    expect(entries).to_have_count(1)
    expect(entries.first).to_contain_text("4.1.10")
    expect(dot).to_be_hidden()
    assert not errors, errors
    p.close()
    print("PASS release-only bell, persistence, verified metadata, stale reads, no external links, compact and desktop widths")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"), headless=True)
        exercise(browser)
        background_update(browser)
        browser.close()
