"""Build-independent regression checks for the resizable navigation pane."""
import os
from ui import setup, expect, sync_playwright


def check_sidebar(browser):
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate
    split = q("#sidebarResize")
    mouse = p.mouse

    def drag(dx, cancel=False):
        rect = split.bounding_box()
        x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
        mouse.move(x, y)
        mouse.down()
        mouse.move(x + dx, y, steps=6)
        if cancel:
            p.keyboard.press("Escape")
        mouse.up()
        mouse.move(500, 500)

    def verify(width, compact=False):
        result = ev("""() => {
            const rail=document.querySelector('aside');
            const aside=rail.getBoundingClientRect(), main=document.querySelector('main').getBoundingClientRect();
            const grip=document.querySelector('#sidebarResize').getBoundingClientRect();
            const half=parseFloat(getComputedStyle(rail).borderInlineEndWidth)/2;
            const divider=document.dir==='rtl' ? aside.left+half : aside.right-half;
            return {width:aside.width, noOverflow:rail.scrollWidth<=rail.clientWidth,
                gripOffset:grip.width ? (grip.left+grip.right)/2-divider : 0,
                labels:[...rail.querySelectorAll('.tab-label')].filter(n=>n.offsetWidth).length,
                icons:[...rail.querySelectorAll('.nav')].filter(n=>n.getAttribute('aria-label') && n.querySelector('i svg')?.getBoundingClientRect().width).length,
                aligned:document.dir==='rtl' ? main.right===aside.left : main.left===aside.right,
                artwork:!!rail.querySelector('.season-shore')?.offsetWidth,
                version:!!rail.querySelector('.appversion')?.offsetWidth};
        }""")
        assert result["width"] == width and result["noOverflow"] and result["aligned"], result
        assert abs(result["gripOffset"]) < 0.02, result
        assert result["labels"] == (0 if compact else 5) and result["icons"] == 5, result
        if compact:
            assert not (result["artwork"] or result["version"]), result

    def no_hints():
        for node in [*q('aside .nav').all(), split]:
            node.hover()
            assert node.get_attribute('aria-label')
            assert ev("""() => !document.querySelector(
                '#sidebarHint, aside [title], aside svg title, #sidebarResize[title], [role=tooltip]:not([hidden])'
            )""")

    def grip_only(width, compact=False):
        box = split.bounding_box()
        assert (box['width'], box['height']) == (5, 28), box
        assert split.evaluate("""handle =>
            getComputedStyle(handle).backgroundColor !== 'rgba(0, 0, 0, 0)' &&
            ['::before','::after'].every(p => getComputedStyle(handle,p).content === 'none')
        """)
        x, y = box['x'] + box['width']/2, box['y'] + box['height']/2
        for dx, dy in [(0, -16), (0, 16), (-5, 0), (5, 0), (0, -85)]:
            mouse.move(x + dx, y + dy)
            verify(width, compact)
            mouse.click(x + dx, y + dy)
            verify(width, compact)
        # Start in empty space next to the grip, then cross it while dragging.
        mouse.move(x, y - 22)
        mouse.down()
        mouse.move(x, y)
        mouse.move(x + (130 if compact else -130), y, steps=6)
        mouse.up()
        verify(width, compact)
        # Pointer capture should not turn a release just outside into a click.
        mouse.move(x + 1, y)
        mouse.down()
        mouse.move(x + 4, y)
        mouse.up()
        verify(width, compact)

    try:
        expect(q('#classicWelcome')).to_be_visible()
        verify(226)
        no_hints()
        grip_only(226)
        p.set_viewport_size(dict(width=900, height=700))
        drag(100)
        verify(226)
        p.set_viewport_size(dict(width=1280, height=780))
        drag(-50)
        verify(176)
        no_hints()
        drag(-125, cancel=True)
        verify(176)
        drag(-125)
        verify(65, True)
        no_hints()
        grip_only(65, True)
        q('aside [data-view=builds]').click()
        expect(q('#buildHeading')).to_be_visible()
        p.reload()
        expect(q('#classicWelcome')).to_be_visible()
        verify(65, True)
        split.click()
        verify(176)
        split.press("Home")
        verify(65, True)
        split.press("Enter")
        verify(176)
        split.press("ArrowLeft")
        verify(164)
        split.press("End")
        verify(226)
        split.click()
        verify(65, True)
        q("aside [data-view=settings]").click()
        q("#typeScale").select_option("150%")
        for lang in ["en","de","fr","es","pt-BR","pl","ja","zh-Hans","ar"]:
            print("Checking", lang, flush=True)
            assert ev("lang=>BlockHarborLanguage.set(lang)", lang)
            expect(q("html")).to_have_attribute("lang", lang)
            verify(65, True)
            no_hints()
            assert split.get_attribute("aria-label") != "Боковое меню"
        drag(-130)
        verify(195)
        no_hints()
        split.press("ArrowRight")
        verify(183)
        p.set_viewport_size(dict(width=680, height=440))
        expect(split).to_be_hidden()
        verify(65, True)
        p.set_viewport_size(dict(width=1280, height=780))
        verify(183)
        assert not errors, errors
        print("PASS grip-only resize, no hints, cancel, compact navigation, persistence, keyboard, 10 languages, RTL, 150% text")
    finally:
        p.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
            check_sidebar(browser)
