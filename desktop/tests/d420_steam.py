"""Steam roles in Chromium. Synthetic IPC only, no Steam or game login."""
import os
from r402_bulk import FIXTURE, SETTLE, expect, setup, sync_playwright
from ui import snapshot

STATE = """() => {
  mock.maintenance=async()=>({});
  mock.skins=async()=>({items:[]});
  const id='76561198000001001';
  mock.session = {connected:true,role:'guest',phase:'ready',name:'Host',lobby:'109775245000000011',
    selfId:'76561198000000002',profile:'1',token:'session',stats:{pingMs:20},port:28001,
    contacts:[{id,name:'Third',status:'online',member:false}],
    friends:[{id,name:'Third',online:true}],guests:[],rooms:[],full:false,canInvite:true,
    invitationsOpen:false,skins:{peers:[],error:null,supported:false}};
  mock.coop=async(profile,op)=>{
    if (['history','visits','recentPlayers','pins','serverHistory'].includes(op.action)) return [];
    if(op.action==='setInvitations') Object.assign(mock.session,{invitationsOpen:op.open,canInvite:op.open});
    return structuredClone(mock.session);
  };
}"""

def check(browser):
    p, errors = setup(browser, classic=True)
    q, ev = p.locator, p.evaluate
    p.set_default_timeout(6500)
    try:
        expect(q("#classicWelcome")).to_be_visible()
        assert ev("""async()=> {
            const langs = Object.keys(localeNames);
            const loaded = await Promise.all(langs.map(code=>BlockHarborLocales.load(code)));
            return loaded.every(Boolean) && langs.every(code=>coopText[code].closeInvites && coopText[code].openInvites);
        }""")
        ev(STATE)
        ev(FIXTURE)
        q("aside [data-view=coop]").click()
        friend = q("#coopInvite76561198000001001")
        expect(friend).to_be_enabled()
        expect(q("#coopAdmissions,#coopGuests")).to_have_count(0)
        # A click in chat or Ctrl+Shift+I opens the same targeted picker.
        # Neither a foreign room nor a launcher event can send the invite.
        q("#coopFriendsToggle").click()
        expect(friend).to_be_hidden()
        q("aside [data-view=home]").click()
        ev("""()=>window.dispatchEvent(new CustomEvent("bh-invite-friends",
                    {detail:"109775245000000012"}))""")
        ev(SETTLE)
        assert ev("page==='home'")
        ev("""()=>window.dispatchEvent(new CustomEvent("bh-invite-friends",
                    {detail:mock.session.lobby}))""")
        expect(friend).to_be_visible(timeout=3500)
        assert not ev("""()=>mock.calls.some(([name,a])=>name==='coop' && a.op.action==='invite')""")
        ev(SETTLE)
        snapshot(p,"guest-ready")
        friend.click()
        expect(friend).to_be_disabled()
        assert ev("""()=> mock.calls.filter(([name,a])=>name==='coop' && a.op.action==='invite'
               && a.id==='1' && a.op.lobby===mock.session.lobby && a.op.peer===mock.session.friends[0].id).length===1""")
        ev("mock.session.canInvite=false")
        expect(q("#coopFriends")).to_have_count(0)
        ev("Object.assign(mock.session,{canInvite:true,phase:'waiting'})")
        p.wait_for_function("() => document.querySelector('#coopGuest').textContent.includes('Ожид') || !document.querySelector('#coopPlay')")
        expect(q("#coopFriends")).to_have_count(0)
        ev("""Object.assign(mock.session,{role:'host',phase:'hosting',invitationsOpen:true,
            selfId:'76561198000000001',friends:[{id:'76561198000000004',name:'Friend',online:true}],
            contacts:[{id:'76561198000000004',name:'Friend',status:'online',member:false}],
            guests:[{id:'76561198000000002',name:'Guest',phase:'ready',stats:{pingMs:33}},
                    {id:'76561198000001001',name:'Third',phase:'ready',stats:{pingMs:47}}]})""")
        toggle=q("#coopAdmissions")
        expect(toggle).to_have_text("Закрыть приглашения")
        expect(q("#coopGuests")).to_be_visible()
        expect(q("#coopFriends")).to_be_visible()
        for width in [1280, 980]:
            p.set_viewport_size(dict(width=width,height=760))
            ev(SETTLE)
            assert toggle.evaluate("b=>b.scrollWidth<=b.clientWidth+1 && b.getBoundingClientRect().right<=innerWidth")
            snapshot(p,"host-"+str(width))
        toggle.click()
        expect(toggle).to_have_text("Открыть приглашения")
        expect(q("#coopFriends")).to_have_count(0)
        expect(q("#coopGuests")).to_be_visible()
        expect(q("#coopLeave")).to_be_enabled()
        snapshot(p,"host-closed")
        toggle.click()
        expect(q("#coopFriends")).to_be_visible()
        assert ev("""()=>mock.calls.filter(([name,a])=>name==='coop' && a.op.action==='setInvitations'
                    && a.op.lobby===mock.session.lobby).map(([,a])=>a.op.open)""") == [False, True]
        assert not errors, errors
    except Exception:
        print(errors, q("#coop").inner_text()[:750])
        snapshot(p,"failure")
        raise
    finally:
        p.close()

if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM","/usr/bin/chromium"))
        check(browser)
        browser.close()
        print("PASS Steam guest invite and host admissions, simulated IPC")
