"""Open the real Chromium pickers with scrollbar painting enabled."""
import os
from r402_bulk import FIXTURE, SETTLE
from ui import expect, open_create, setup, snapshot, sync_playwright


MEASURE = """field=>{
    const list=field.querySelector(":scope > .picker-list");
    const popup=getComputedStyle(field,"::picker(select)");
    const part=suffix=>getComputedStyle(list,"::-webkit-scrollbar"+suffix);
    const thumb=part("-thumb"), rect=list.getBoundingClientRect();
    const row=field.options[0].getBoundingClientRect().height;
    return {
        icon:getComputedStyle(field,"::picker-icon").transform,
        rotation:getComputedStyle(field,"::picker-icon").rotate,
        open:field.matches(":open"),
        sameWidth:Math.abs(parseFloat(popup.width)-field.getBoundingClientRect().width)<1,
        singleScroll:Math.abs(parseFloat(popup.height)-rect.height-12)<1,
        rows:rect.height/row, count:field.options.length,
        gutter:list.offsetWidth-list.clientWidth,
        arrows:part("-button").display, track:["","-track","-track-piece"].map(
            name=>part(name).backgroundColor),
        thumb:[part("").width,thumb.borderLeftWidth,thumb.backgroundClip],
        color:thumb.backgroundColor, reference:getComputedStyle(
            document.querySelector("main"),"::-webkit-scrollbar-thumb").backgroundColor
    };
}"""


def check(browser):
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate

    def show(name):
        field = q("#" + name)
        value = field.input_value()
        field.click()
        p.mouse.move(10, 10)
        ev(SETTLE)
        style = field.evaluate(MEASURE)
        assert style["icon"]=="matrix(-1, 0, 0, -1, 0, 0)" and style["rotation"]=="none", (name,style)
        assert style["open"] and style["sameWidth"] and style["singleScroll"], (name, style)
        assert abs(style["rows"] - min(style["count"], 5)) < 0.01, (name, style)
        assert style["gutter"] == (9 if style["count"] > 5 else 0), (name, style)
        assert style["arrows"] == "none" and set(style["track"]) == {"rgba(0, 0, 0, 0)"}, style
        assert style["thumb"] == ["9px", "2px", "padding-box"], style
        assert style["color"] == style["reference"] != "rgba(0, 0, 0, 0)", style
        assert field.input_value() == value
        snapshot(p, "picker-" + name)
        return field

    def dismiss(name):
        field = show(name)
        p.keyboard.press("Escape")
        assert not field.evaluate("s=>s.matches(':open')")

    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev("""() => {
            const invoke=window.__TAURI_INTERNALS__.invoke;
            window.__TAURI_INTERNALS__.invoke=async(cmd,args,...rest)=>cmd==="loaders" &&
                args.loader==="fabric" ? Array.from({length:60},(_,i)=>"0.17."+i)
                : invoke(cmd,args,...rest);
        }""")
        open_create(p)
        # Creation now has its own inline panel. Keep checking native
        # scrollbars on all ordinary filters and settings below.
        for name in ("game", "loader", "loaderVersion"):
            if name == "loaderVersion":
                q("#loader").select_option("fabric")
                expect(q("#loaderVersion option")).to_have_count(60)
            field=q("#" + name)
            field.click()
            box=q("#editorChoices")
            expect(box).to_be_focused()
            if name=="game":
                assert field.evaluate("s=>s.length===testCatalog.length && s.length>100")
                p.keyboard.press("End")
                assert box.evaluate("s=>s.scrollTop>0")
                p.keyboard.press("Home")
                assert box.evaluate("s=>s.scrollTop<6")
            if name=="loaderVersion":
                p.keyboard.press("End")
                p.keyboard.press("Enter")
                expect(field).to_have_value("0.17.59")
            else:
                p.keyboard.press("Escape")
            expect(box).to_have_count(0)
        p.keyboard.press("Escape")
        expect(q("#editor")).to_be_hidden()

        ev(FIXTURE)
        q("aside [data-view=settings]").click()
        for name in ("uiLanguage", "windowResolution", "typeScale"):
            dismiss(name)
            assert q("#" + name).evaluate("s=>s.firstElementChild.matches('button') && "
                                          "s.querySelector('selectedcontent').textContent===s.selectedOptions[0].label")
        q("aside [data-view=home]").click()
        dismiss("homeBuild")
        q(".addition-grid [data-kind=mods]").click()
        q("#modBrowse").click()
        category = show("modCategory")
        area = category.locator(".picker-list")
        area.hover()
        p.mouse.wheel(0, 200)
        p.wait_for_function("()=>document.querySelector('#modCategory .picker-list').scrollTop>0")
        p.keyboard.press("Escape")
        dismiss("modOrder")
        q("#modManage").click()
        for kind in ("shaderpacks", "resourcepacks"):
            q(f"#addonTabs [data-kind={kind}]").click()
            q("#visualBrowse").click()
            dismiss("visualCategory")
            dismiss("visualOrder")
            q("#visualMine").click()
        q("#addonTabs [data-open-page=worlds]").click()
        q("#dataWorld").select_option("Island 0")
        dismiss("dataWorld")
        q("#dataBrowse").click()
        dismiss("dataCategory")
        dismiss("dataOrder")
        assert not errors, errors
        print("PASS native picker scrollbars, keyboard, wheel, editor, filters and settings")
    finally:
        p.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
                                ignore_default_args=["--hide-scrollbars"]) as browser:
            check(browser)
