"""D8. Click installed catalog releases through the real UI with offline mock IPC.

The mock stops each install after recording its exact native request. Rust tests
exercise confirmation, collisions, the journal and the resulting inventory.
"""
import os

from dev_inline import CATALOG
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, sync_playwright


PROBE = """enabled => {
    window.d8Writes=[];
    for (const key of ["mods","visual","worlds"]) {
        const original=mock[key];
        mock[key]=async(id,op)=>{
            if (["plan","edit","editPacks","remote","enable","disable","local"].includes(op.action)) {
                window.d8Writes.push({key,id,...op});
                return null;
            }
            const result=await original(id,op);
            const items=op.action==="datapacks" ? result : op.action==="list" ? result.items : null;
            if (items?.length) {
                const extension=key==="mods"?".jar":".zip";
                Object.assign(items[0], {
                    enabled, file:"renamed"+extension+(enabled?"":".disabled"),
                    project:"workshop0", bytes:20000, size:20000, sha512:"a".repeat(128)
                });
            }
            return result;
        };
    }
}"""


def check_catalog(page, kind):
    prefix = {"resource": "visual", "shader": "visual"}.get(kind, kind)
    key = {"mod": "mods", "data": "worlds"}.get(prefix, prefix)
    q, ev = page.locator, page.evaluate
    q(f"#{prefix}Browse").click()
    row = q(f"#{prefix}Hits [data-project='workshop0']")
    button = row.locator(".mod-options .btn")
    expect(button).to_be_visible()
    for pin in (None, "release1", "release0"):
        before = ev("d8Writes.length")
        if pin:
            row.locator("[data-versions]").click()
            row.locator(f"#catalogChoices [data-version='{pin}']").click()
            expect(row).to_have_attribute("data-picked", pin)
            assert ev("d8Writes.length") == before
        expect(button).to_be_enabled()
        expect(button.locator("svg")).to_have_count(0 if pin == "release0" else 1)
        button.click()
        page.wait_for_function("before=>d8Writes.length>before", arg=before, timeout=3500)
        ev(SETTLE)
        writes = ev("before=>d8Writes.slice(before)", before)
        assert len(writes) == 1, writes
        op = writes[0]
        assert (op["key"], op["id"], op["action"], op["project"], op["version"]) == (
            key, "1", "remote" if kind == "data" else "plan", "workshop0", pin or "release1"
        ), op
        if prefix == "visual":
            assert op["kind"] == kind, op
        if kind == "data":
            assert (op["world"], op["saveId"]) == ("Island 0", "1-Island 0"), op
        assert "mode" not in op and "files" not in op, op
        expect(q("dialog[open]")).to_have_count(0)


def run(browser, enabled):
    page, errors = setup(browser, classic=True)
    q, ev = page.locator, page.evaluate
    try:
        expect(q("#classicWelcome")).to_be_visible()
        bootstrap = f"({CATALOG})(); ({PROBE})({str(enabled).lower()}); await update();"
        ev(FIXTURE.replace("await update();", bootstrap))
        q(".addition-grid [data-kind=mods]").click()
        check_catalog(page, "mod")
        q("#modManage").click()
        for kind in ("shader", "resource"):
            q(f"#addonTabs [data-kind={kind}packs]").click()
            check_catalog(page, kind)
            q("#visualMine").click()
        q("#addonTabs [data-open-page=worlds]").click()
        q("#dataWorld").select_option("Island 0")
        check_catalog(page, "data")
        assert ev("d8Writes.length") == 12
        assert not errors, errors
        print("PASS explicit repeated installs, enabled =", enabled, "12 writes")
    except Exception:
        print("IPC", ev("window.d8Writes"), "errors", errors)
        raise
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        for active in (False, True):
            run(browser, active)
