"""Test real scrollports in Chromium with the scrollbar-hiding launch flag removed."""
import os
from r402_bulk import FIXTURE, SETTLE
from ui import expect, setup, sync_playwright


def run(browser, dpr):
    os.environ["SCALE_FACTOR"]=str(dpr)
    page, errors=setup(browser,classic=True)
    q,ev=page.locator,page.evaluate
    try:
        expect(q("#classicWelcome")).to_be_visible()
        ev(FIXTURE)
        q("aside [data-view=builds]").click()
        rows=q("#library > *:not([hidden])")
        expect(rows).to_have_count(40)
        for width,height in [(1024,680),(1664,960),(1280,780)]:
            page.set_viewport_size(dict(width=width,height=height))
            ev(SETTLE)
            def geometry():
                return ev("""()=>{
                    const first=document.querySelector('#library > *:not([hidden])').getBoundingClientRect();
                    const search=document.querySelector('#packFilter').getBoundingClientRect();
                    const list=document.querySelector('#buildListScroll');
                    return [first.width,search.right-first.right,list.offsetWidth-list.clientWidth,
                        getComputedStyle(list).scrollbarWidth,list.scrollHeight>list.clientHeight];
                }""")
            full=geometry()
            assert abs(full[1])<1 and full[2:]==[0,"none",True],full
            q("#query").fill("Сборка 19")
            expect(rows).to_have_count(1)
            ev(SETTLE)
            short=geometry()
            assert short[:-1]==full[:-1] and not short[-1],(full,short)
            q("#query").fill("")
            expect(rows).to_have_count(40)
        # Native scrolling on both axes with the same global rule. No
        # component-specific JS or overflow:hidden in the test fixture.
        ev("""()=>{
            const root=document.createElement("div");
            root.id="overflowFixture";
            root.tabIndex=0;
            Object.assign(root.style,{position:"fixed",inset:"20px auto auto 20px",width:"100px",
                height:"100px",overflow:"auto",zIndex:"9999"});
            const content=document.createElement("div");
            Object.assign(content.style,{width:"300px",height:"300px"});
            root.append(content);
            document.body.append(root);
            root.focus();
        }""")
        page.mouse.move(50,50)
        page.mouse.wheel(250,0)
        page.wait_for_function("()=>overflowFixture.scrollLeft===200")
        page.keyboard.press("End")
        page.wait_for_function("()=>overflowFixture.scrollTop===200")
        page.mouse.wheel(-250,-250)
        page.wait_for_function("()=>overflowFixture.scrollTop===0 && overflowFixture.scrollLeft===0")
        assert ev("overflowFixture.clientWidth===100 && overflowFixture.clientHeight===100")
        ev("overflowFixture.remove()")
        q("aside [data-view=settings]").click()
        q("#settingsGeneralTab").click()
        slider=q("#ram")
        expect(slider).to_be_visible()
        expect(slider).to_have_attribute("type","range")
        before=int(slider.input_value())
        step=int(slider.get_attribute("step"))
        direction=1 if before+step<=int(slider.get_attribute("max")) else -1
        slider.press("ArrowRight" if direction==1 else "ArrowLeft")
        expect(slider).to_have_value(str(before+direction*step))
        assert not errors,errors
        print("PASS",dpr,"search and list alignment, no width jump, wheel X/Y, keyboard End, range control",flush=True)
    finally:
        page.close()


if __name__=="__main__":
    with sync_playwright() as pw,pw.chromium.launch(executable_path=os.getenv("CHROMIUM"),
            ignore_default_args=["--hide-scrollbars"]) as browser:
        for scale in [1,1.25,1.5]:
            run(browser,scale)
