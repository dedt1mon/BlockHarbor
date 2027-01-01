"""Catalog status lifecycle on real DOM handlers with isolated, in-memory IPC."""
import os

from dev_inline import CATALOG
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, snapshot, sync_playwright


# Distinct digest and release per project. Block the response to the actual
# install plan until the test has attempted a second click on the same action.
PROBE = """enabled => {
    const state = window.d9 = {plans:[], commits:[], removed:[], resume:null};
    const extra = new Set(), pending = new Map();
    const file = type => "added"+(type==="mod"?".jar":".zip");
    for (const key of ["mods","visual","worlds"]) {
        const original = mock[key];
        mock[key] = async (id, op) => {
            const type = key==="mods"?"mod":key==="worlds"?"data":op.kind;
            const list = async world => {
                const value = await original(id, type==="data"
                  ? {action:"datapacks",world} : {action:"list",kind:type});
                const items = type==="data" ? value : value.items;
                const seed = {...items[0],name:"Workshop 0",project:"workshop0",size:20000,bytes:20000};
                const rows = [{...seed,enabled, file:"renamed"+(type==="mod"?".jar":".zip")+(enabled?"":".disabled"),
                    versionId:"release1", version:"2.0.27",sha512:"A".repeat(128)}];
                // Exercise an untracked, renamed manual archive by its exact
                // digest alone, in addition to a disabled catalog receipt.
                if (enabled) { delete rows[0].project; delete rows[0].versionId; }
                if (type==="data") delete rows[0].size;
                if (type==="data" && world!=="Island 0")
                    Object.assign(rows[0],{project:"workshop0",versionId:"another",sha512:"c".repeat(128)});
                else if (extra.has(type)) rows.push({...seed,enabled:true,file:file(type),versionId:"release0",
                    version:"2.0.28",sha512:"b".repeat(128)});
                return type==="data"?rows:{...value,items:rows};
            };
            if (op.action==="versions") {
                const reply=await original(id,op);
                if(op.project!=="workshop0") reply.versions.forEach(v=>{
                    v.id=op.project+v.id; v.sha512="f".repeat(128);
                });
                return reply;
            }
            if (op.action==="datapacks" || op.action==="list") return list(op.world);
            if (op.action==="plan" || op.action==="remote") {
                state.plans.push({type,id,...op});
                const token="install-"+type;
                pending.set(token,op);
                await new Promise(resolve=>state.resume=resolve);
                return {token,saveId:op.saveId,changes:[{file:file(type)}]};
            }
            if (op.action==="edit" || op.action==="editPacks") {
                state.removed.push({type,...op});
                if (op.action==="editPacks") { extra.delete(type); return true; }
                const token="remove-"+type;
                pending.set(token,op);
                return {token,changes:[{file:file(type)}]};
            }
            if (op.action==="confirm") {
                const plan=pending.get(op.token);
                if (!plan) throw Error("Unexpected confirmation "+op.token);
                pending.delete(op.token);
                if (plan.mode==="remove") extra.delete(type);
                else { extra.add(type); state.commits.push(op.token); }
                return type==="data"?true:list();
            }
            return original(id,op);
        };
    }
}"""

GEOMETRY = """row=>[".btn.main","[data-versions]"].map(sel=>{
    const e=row.querySelector(".mod-options "+sel);
    return [e.offsetWidth,e.offsetHeight,e.scrollWidth<=e.clientWidth+1,
            e.scrollHeight<=e.clientHeight+1];
})"""


def exercise(page, kind, enabled):
    q, ev = page.locator, page.evaluate
    prefix = "visual" if kind in ("shader", "resource") else kind
    leave = {"mod": "#modManage", "visual": "#visualMine", "data": "#dataManage"}[prefix]
    browse = q(f"#{prefix}Browse")
    row = q(f"#{prefix}Hits [data-project='workshop0']")
    button = row.locator(".mod-options .btn.main")
    arrow = row.locator("[data-versions]")
    added = "added.jar" if kind == "mod" else "added.zip"
    before = ev("d9.plans.length")

    position=[]
    def selected(present):
        expect(button).to_be_visible()
        expect(button).to_contain_text("Установлено" if present else "Установить")
        if present:
            expect(button).to_be_disabled()
            expect(button.locator("svg")).to_have_count(1)
        else:
            expect(button).to_be_enabled()
        expect(arrow).to_be_enabled()
        ev(SETTLE)
        size = row.evaluate(GEOMETRY)
        offsets=row.evaluate("""r=>[...r.querySelectorAll('.mod-options button')].map(e=>{
          const b=e.getBoundingClientRect(),a=r.getBoundingClientRect();
          return [Math.round(a.right-b.right),Math.round(b.top-a.top)]
        })""")
        if not position: position.extend(offsets)
        assert position==offsets,(position,offsets)
        assert all(width > 0 and height > 0 and fits and inside
                   for width, height, fits, inside in size), (kind, size)
        assert size[0][1] == size[1][1], (kind, size)
        return size

    def pick(version):
        arrow.click()
        menu = row.locator("#catalogChoices")
        expect(menu).to_be_visible()
        assert menu.evaluate("e=>e.clientHeight/e.firstElementChild.offsetHeight") == 3
        menu.locator(f"[data-version='{version}']").click()
        expect(row).to_have_attribute("data-picked", version)

    if kind == "data":
        expect(browse).to_be_disabled()
        q("#dataWorld").select_option("Island 0")
    browse.click()
    expected = selected(True)
    button.evaluate("b=>b.click()")
    pick("release0")
    assert selected(False) == expected
    # Compare the two actual outlines and the arrow hover at rest.
    page.mouse.move(3, 3)
    colors = """e=>{const s=getComputedStyle(e);return [
        s.borderTopColor,s.borderTopWidth,s.borderTopStyle,s.backgroundColor,s.color]}"""
    rest = button.evaluate(colors)
    assert rest[:3] == arrow.evaluate(colors)[:3] and rest[1] != "0px", (rest, arrow.evaluate(colors))

    def pointer(control):
        control.hover()
        hover = control.evaluate(colors)
        page.mouse.down()
        pressed = control.evaluate(colors)
        page.mouse.move(3, 3)
        page.mouse.up()
        return hover, pressed

    action = pointer(button)
    selector = pointer(arrow)
    print("COLOR", kind, "rest", rest, "hover/press", action, "arrow", selector)
    assert action == selector and action[0] != rest
    page.emulate_media(reduced_motion="no-preference")
    assert arrow.evaluate("e=>parseFloat(getComputedStyle(e).transitionDuration)>0")
    page.emulate_media(reduced_motion="reduce")
    assert row.evaluate(GEOMETRY) == expected
    pick("release1")
    assert selected(True) == expected
    pick("release0")
    assert selected(False) == expected
    assert ev("d9.plans.length") == before
    # A genuine click followed by a repeated activation before plan completion.
    button.click()
    page.wait_for_function("()=>!!d9.resume")
    expect(button).to_be_disabled()
    button.evaluate("b=>{b.click();b.click()}")
    ev(SETTLE)
    requests = ev("n=>d9.plans.slice(n)", before)
    assert len(requests) == 1, requests
    op = requests[0]
    assert (op["type"], op["id"], op["project"], op["version"]) == (
        kind, "1", "workshop0", "release0"), op
    assert op["action"] == ("remote" if kind == "data" else "plan")
    if kind == "data":
        assert (op["world"], op["saveId"]) == ("Island 0", "1-Island 0")
    ev("()=>{d9.resume();d9.resume=null}")
    page.wait_for_function("n=>d9.commits.length===n+1", arg=before)
    assert selected(True) == expected
    expect(row).to_have_attribute("data-picked", "release0")
    if not enabled:
        snapshot(page, "d9-" + kind + "-installed")
    q(leave).click()
    remove = q(f'#{prefix}Rows [aria-label="Удалить {added}"]')
    remove.click()
    expect(remove).to_have_count(0)
    deletion = ev("d9.removed.at(-1)")
    assert deletion["mode"] == "remove" and len(deletion["files"]) == 1, deletion
    item = deletion["files"][0]
    assert (item if isinstance(item, str) else item["file"]) == added, deletion
    browse.click()
    assert selected(True) == expected
    pick("release0")
    assert selected(False) == expected
    pick("release1")
    assert selected(True) == expected
    q(leave).click()
    if kind == "data":
        q("#dataWorld").select_option("")
        expect(browse).to_be_disabled()
        q("#dataWorld").select_option("Island 1")
        browse.click()
        assert selected(False) == expected
        pick("release1")
        assert selected(False) == expected
        q(leave).click()
        q("#dataWorld").select_option("Island 0")
        browse.click()
        assert selected(True) == expected
    assert ev("d9.plans.length") == before + 1
    expect(q("dialog[open]")).to_have_count(0)
    print("PASS", kind, "enabled =", enabled, "controls", expected)


def run(browser, enabled):
    page, errors = setup(browser, classic=True)
    q, ev = page.locator, page.evaluate
    try:
        page.set_viewport_size(dict(width=1000 if enabled else 1362, height=710 if enabled else 842))
        expect(q("#classicWelcome")).to_be_visible()
        bootstrap = f"({CATALOG})(); ({PROBE})({str(enabled).lower()}); await update();"
        ev(FIXTURE.replace("await update();", bootstrap))
        q(".addition-grid [data-kind=mods]").click()
        exercise(page, "mod", enabled)
        for kind in ("shader", "resource"):
            q(f"#addonTabs [data-kind={kind}packs]").click()
            exercise(page, kind, enabled)
        q("#addonTabs [data-open-page=worlds]").click()
        exercise(page, "data", enabled)
        assert ev("d9.commits.length===4 && d9.removed.length===4")
        assert not errors, errors
    except Exception:
        print("IPC", ev("window.d9"), "errors", errors)
        snapshot(page, "d9-status-failure")
        raise
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(executable_path=os.getenv("CHROMIUM")) as browser:
        for active in (False, True):
            run(browser, active)
