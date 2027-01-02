"""Exercise actual Chromium scrollbars and local inventory colors."""
import os
from r402_bulk import CASES, FIXTURE, SETTLE, expect, setup, sync_playwright


MEASURE = """node => {
    const root = node.closest(".inventory-scroll") || node;
    const css = getComputedStyle(root);
    const part = suffix => getComputedStyle(root, "::-webkit-scrollbar" + suffix);
    const button = part("-button");
    const color = suffix => part(suffix).backgroundColor;
    return {
        scrolls: root.scrollHeight > root.clientHeight,
        defaults: [css.scrollbarWidth, css.scrollbarGutter],
        gap: root.offsetWidth-root.clientWidth-parseFloat(css.borderLeftWidth)-parseFloat(css.borderRightWidth),
        arrows: [button.display, button.width, button.height],
        transparent: ["", "-track", "-track-piece", "-corner"].map(color),
        thumb: color("-thumb"), width: part("").width,
        surface: [css.backgroundColor, css.color, css.borderColor, css.borderRadius],
        rows: [...node.children].map(row => getComputedStyle(row).backgroundColor),
    };
}"""


def check(browser):
    page, errors = setup(browser, classic=True)
    q, ev = page.locator, page.evaluate

    def scroll_style(node, section):
        style = node.evaluate(MEASURE)
        assert style["defaults"] == ["none", "auto"], (section, style)
        assert style["arrows"] == ["none", "0px", "0px"], (section, style)
        assert style["width"] == "0px" and abs(style["gap"])<=1, (section, style)
        assert set(style["transparent"]) == {"rgba(0, 0, 0, 0)"}, (section, style)
        assert style["thumb"] == "rgba(0, 0, 0, 0)"
        return style

    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(FIXTURE)
        scroll_style(q("main"), "main")
        scroll_style(q("aside"), "sidebar")
        surfaces = {}
        for section, _, _, root in CASES:
            if section == "builds":
                q("aside [data-view=builds]").click()
            elif section == "mods":
                q("aside [data-view=home]").click()
                q(".addition-grid [data-kind=mods]").click()
            elif section == "media":
                ev("MediaGallery.open(active().id)")
            elif section in ("shaderpacks", "resourcepacks"):
                q("#addonTabs [data-kind=" + section + "]").click()
            else:
                q("#addonTabs [data-open-page=" + section + "]").click()
            if section == "worlds":
                q("#dataWorld").select_option(value="Island 0")
            page.mouse.move(10, 15)
            node = q(root)
            expect(node.locator(":scope > *").first).to_be_visible()
            ev(SETTLE)
            style = scroll_style(node, section)
            assert style["scrolls"], section
            if section == "builds":
                assert abs(ev("""document.querySelector("#packFilter").getBoundingClientRect().right -
                               document.querySelector("#library > *").getBoundingClientRect().right""")) <= 1
            if section in ("builds", "media"):
                continue
            for theme in ("winter", "spring", "summer", "autumn", "custom"):
                ev("""key => AppearanceColors.apply(key === "custom"
                    ? {surfaceColor:"#e4e7ed",detailColors:{scrollbar:"#545454",divider:"#334455"}}
                    : harborPresets[key].input)""", theme)
                style = scroll_style(node, section)
                surface = style["surface"]
                assert surface[0] != "rgba(0, 0, 0, 0)" and set(style["rows"]) == {surface[0]}, section
                assert surfaces.setdefault(theme, surface) == surface, (theme, section, surface)
                line = node.evaluate("n => getComputedStyle(n.children[1]).borderTopColor")
                if theme == "custom":
                    assert line == "rgb(51, 68, 85)", (section,style["thumb"],line)
                else:
                    assert line.startswith("rgba(255, 255, 255,"), line
            ev("AppearanceColors.apply(harborPresets.winter.input)")
        assert not errors, errors
        print("PASS hidden scrollbars, no gutter, shared palettes and custom divider")
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
                                ignore_default_args=["--hide-scrollbars"]) as browser:
            check(browser)
